package app.grail.android.player

import android.app.PendingIntent
import android.content.Intent
import android.net.Uri
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.cache.CacheWriter
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.exoplayer.upstream.DefaultLoadErrorHandlingPolicy
import androidx.media3.session.CacheBitmapLoader
import androidx.media3.datasource.DataSourceBitmapLoader
import androidx.media3.session.MediaSession
import androidx.media3.session.MediaSessionService
import app.grail.android.GrailApp
import app.grail.android.MainActivity
import app.grail.android.core.MediaStorage
import app.grail.android.logErrors
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture
import com.google.common.util.concurrent.MoreExecutors
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import java.util.concurrent.Executors

/**
 * The phone's own player: ExoPlayer in a MediaSessionService, which gives the
 * notification, the lock screen, headset buttons and Bluetooth controls.
 *
 * Audio comes from the saved copy when there is one, then from the stream
 * cache, then from the server. While a track plays the next few are copied
 * into the stream cache, so a dropped connection (leaving the Wi-Fi, the VPN
 * going away) doesn't stop the music at the end of the track.
 */
@UnstableApi
class PlaybackService : MediaSessionService() {
    private val graph get() = GrailApp.graph
    private lateinit var player: ExoPlayer
    private var session: MediaSession? = null
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main + logErrors("PlaybackService"))
    private lateinit var saved: SavedQueue

    private var prefetch: Job? = null
    private var consecutiveErrors = 0

    // Listening, for the play journal.
    private var listenedId: Int? = null
    private var listenedSec = 0.0

    override fun onCreate() {
        super.onCreate()
        saved = SavedQueue(this)
        val storage = graph.storage
        player = ExoPlayer.Builder(this)
            .setMediaSourceFactory(
                DefaultMediaSourceFactory(storage.playbackFactory)
                    // A flaky connection: try a stream harder before giving up on it.
                    .setLoadErrorHandlingPolicy(DefaultLoadErrorHandlingPolicy(8)),
            )
            .setAudioAttributes(
                AudioAttributes.Builder().setUsage(C.USAGE_MEDIA).setContentType(C.AUDIO_CONTENT_TYPE_MUSIC).build(),
                true,
            )
            .setHandleAudioBecomingNoisy(true)
            .setWakeMode(C.WAKE_MODE_NETWORK)
            .build()
        player.repeatMode = graph.settings.repeatMode
        player.addListener(listener)

        val openApp = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        // Covers need the sign-in cookie, like everything else from the server.
        val coverThread = MoreExecutors.listeningDecorator(Executors.newSingleThreadExecutor())
        val bitmaps = CacheBitmapLoader(
            SmallBitmapLoader(
                DataSourceBitmapLoader(coverThread, OkHttpDataSource.Factory(graph.api.http)),
                graph.api.http,
                coverThread,
            ),
        )
        session = MediaSession.Builder(this, player)
            .setCallback(callback)
            .setSessionActivity(openApp)
            .setBitmapLoader(bitmaps)
            .build()

        restore()
        startTicker()
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo): MediaSession? = session

    override fun onTaskRemoved(rootIntent: Intent?) {
        persist()
        if (!player.playWhenReady || player.mediaItemCount == 0) stopSelf()
    }

    override fun onDestroy() {
        persist()
        recordListen()
        scope.cancel()
        session?.run {
            player.release()
            release()
        }
        session = null
        super.onDestroy()
    }

    // ── Session ────────────────────────────────────────────────────────────

    private val callback = object : MediaSession.Callback {
        override fun onAddMediaItems(
            mediaSession: MediaSession,
            controller: MediaSession.ControllerInfo,
            mediaItems: MutableList<MediaItem>,
        ): ListenableFuture<MutableList<MediaItem>> =
            Futures.immediateFuture(mediaItems.map { Items.resolved(it, graph.api) }.toMutableList())

        /** "Play" from the system after the app was gone (headset, media resumption). */
        override fun onPlaybackResumption(
            mediaSession: MediaSession,
            controller: MediaSession.ControllerInfo,
        ): ListenableFuture<MediaSession.MediaItemsWithStartPosition> {
            val s = saved.read()
            val items = s?.tracks?.map { Items.of(it, graph.api) } ?: emptyList()
            return Futures.immediateFuture(
                MediaSession.MediaItemsWithStartPosition(items, (s?.index ?: 0).coerceAtLeast(0), s?.positionMs ?: 0),
            )
        }
    }

    // ── Player events ──────────────────────────────────────────────────────

    private val listener = object : Player.Listener {
        override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
            recordListen()
            consecutiveErrors = 0
            listenedId = mediaItem?.mediaId?.toIntOrNull()
            listenedSec = 0.0
            persist()
            schedulePrefetch()
        }

        override fun onTimelineChanged(timeline: androidx.media3.common.Timeline, reason: Int) {
            if (reason == Player.TIMELINE_CHANGE_REASON_PLAYLIST_CHANGED) {
                persist()
                schedulePrefetch()
            }
        }

        override fun onIsPlayingChanged(isPlaying: Boolean) {
            if (!isPlaying) persist()
        }

        override fun onRepeatModeChanged(repeatMode: Int) {
            graph.settings.repeatMode = repeatMode
        }

        override fun onPlaybackStateChanged(playbackState: Int) {
            if (playbackState == Player.STATE_ENDED) recordListen()
        }

        /**
         * A track that can't play (gone offline and not here, a broken file):
         * go on to the next one rather than stop, but not round and round.
         */
        override fun onPlayerError(error: PlaybackException) {
            consecutiveErrors++
            val n = player.mediaItemCount
            if (consecutiveErrors < n && player.hasNextMediaItem()) {
                player.seekToNextMediaItem()
                player.prepare()
                player.play()
            } else {
                consecutiveErrors = 0
                player.pause()
                player.prepare()
            }
        }
    }

    // ── Smart cache ────────────────────────────────────────────────────────

    /** Copy the next few tracks into the stream cache while there is a connection. */
    private fun schedulePrefetch() {
        prefetch?.cancel()
        if (!graph.connectivity.isOnline || player.mediaItemCount == 0) return
        val storage = graph.storage
        val start = player.currentMediaItemIndex
        val wanted = (1..AHEAD).mapNotNull { k ->
            val i = if (player.shuffleModeEnabled) null else start + k
            i?.takeIf { it < player.mediaItemCount }?.let { player.getMediaItemAt(it) }
        }.mapNotNull { it.mediaId.toIntOrNull() }
            .filter { it > 0 && !graph.saves.isSaved(it) && !storage.isComplete(storage.streamCache, it) }
        if (wanted.isEmpty()) return
        prefetch = scope.launch(Dispatchers.IO) {
            delay(3000)           // let the current track get its start first
            for (id in wanted) {
                ensureActive()
                val url = runCatching { graph.api.streamUrl(id) }.getOrNull() ?: return@launch
                val spec = DataSpec.Builder().setUri(Uri.parse(url)).setKey(MediaStorage.key(id)).build()
                val writer = CacheWriter(storage.streamFactory.createDataSource(), spec, null, null)
                val job = coroutineContext[Job]
                val handle = job?.invokeOnCompletion { writer.cancel() }
                try {
                    runInterruptible { writer.cache() }
                } catch (e: Exception) {
                    if (!isActive) return@launch
                    // Unreachable or a broken file: leave the rest for later.
                    return@launch
                } finally {
                    handle?.dispose()
                }
            }
        }
    }

    // ── Listening & keeping the place ──────────────────────────────────────

    private fun startTicker() {
        scope.launch {
            var ticks = 0
            while (isActive) {
                delay(1000)
                if (player.isPlaying) {
                    listenedSec += player.playbackParameters.speed.toDouble()
                    if (++ticks % 10 == 0) persist()
                }
            }
        }
    }

    private fun recordListen() {
        val id = listenedId?.takeIf { it > 0 } ?: return       // still downloading: not in the library yet
        val secs = listenedSec
        listenedSec = 0.0
        val dur = (graph.library.track(id)?.duration ?: 0.0).let { if (it > 0) it else player.duration / 1000.0 }
        // A skip too (a few seconds at least), for the statistics.
        if (secs < 3) return
        val source = graph.player.howCame(id)
        graph.player.heard(id)
        val finished = dur > 0 && secs >= dur - minOf(15.0, dur * 0.1)
        val journal = graph.journal
        val online = graph.connectivity.isOnline
        graph.scope.launch {
            journal.record(id, secs, dur, finished, source, !online)
            if (online) journal.sync()
        }
    }

    private fun persist() {
        if (!::player.isInitialized) return
        val tracks = (0 until player.mediaItemCount).mapNotNull { Items.track(player.getMediaItemAt(it), graph.library::track) }
        val state = SavedQueue.State(tracks, player.currentMediaItemIndex, player.currentPosition.coerceAtLeast(0))
        graph.scope.launch(Dispatchers.IO) { saved.write(state) }
    }

    /** The last queue and place, paused (never sound without a tap). */
    private fun restore() {
        if (player.mediaItemCount > 0) return
        val s = saved.read() ?: return
        if (s.tracks.isEmpty()) return
        player.setMediaItems(s.tracks.map { Items.of(it, graph.api) }, s.index.coerceIn(0, s.tracks.size - 1), s.positionMs)
        player.playWhenReady = false
        player.prepare()
    }

    private companion object {
        const val AHEAD = 3
    }
}
