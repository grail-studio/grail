package app.grail.android.core

import android.app.Notification
import android.content.Context
import android.net.Uri
import androidx.media3.common.util.UnstableApi
import androidx.media3.database.StandaloneDatabaseProvider
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.datasource.cache.CacheDataSource
import androidx.media3.datasource.cache.LeastRecentlyUsedCacheEvictor
import androidx.media3.datasource.cache.NoOpCacheEvictor
import androidx.media3.datasource.cache.SimpleCache
import androidx.media3.exoplayer.offline.Download
import androidx.media3.exoplayer.offline.DownloadManager
import androidx.media3.exoplayer.offline.DownloadNotificationHelper
import androidx.media3.exoplayer.offline.DownloadRequest
import androidx.media3.exoplayer.offline.DownloadService
import androidx.media3.exoplayer.scheduler.PlatformScheduler
import androidx.media3.exoplayer.scheduler.Requirements
import androidx.media3.exoplayer.scheduler.Scheduler
import app.grail.android.GrailApp
import app.grail.android.R
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.io.File
import java.util.concurrent.Executors

/**
 * Where the audio lives on the phone. Two Media3 caches keyed by track id
 * ("t<id>"), so neither depends on the server's address:
 *  - saved: what the person saved for offline, never evicted;
 *  - stream: the smart cache of tracks around the one playing, evicted
 *    oldest first.
 * The player reads saved → stream → server, in that order.
 */
@UnstableApi
class MediaStorage(context: Context, api: Api) {
    private val db = StandaloneDatabaseProvider(context)
    val savedCache = SimpleCache(File(context.filesDir, "saved"), NoOpCacheEvictor(), db)
    val streamCache = SimpleCache(File(context.cacheDir, "stream"), LeastRecentlyUsedCacheEvictor(STREAM_CACHE_BYTES), db)

    val upstream: OkHttpDataSource.Factory = OkHttpDataSource.Factory(api.http)

    /** Reads and fills the stream cache. */
    val streamFactory: CacheDataSource.Factory = CacheDataSource.Factory()
        .setCache(streamCache)
        .setUpstreamDataSourceFactory(upstream)
        .setFlags(CacheDataSource.FLAG_IGNORE_CACHE_ON_ERROR)

    /** What the player uses: saved copy first, never written to from playback. */
    val playbackFactory: CacheDataSource.Factory = CacheDataSource.Factory()
        .setCache(savedCache)
        .setUpstreamDataSourceFactory(streamFactory)
        .setCacheWriteDataSinkFactory(null)

    val databaseProvider get() = db

    /** All of a track's bytes are in [cache]. */
    fun isComplete(cache: SimpleCache, id: Int): Boolean {
        val key = key(id)
        val len = androidx.media3.datasource.cache.ContentMetadata.getContentLength(cache.getContentMetadata(key))
        return len > 0 && cache.isCached(key, 0, len)
    }

    companion object {
        const val STREAM_CACHE_BYTES = 768L * 1024 * 1024
        fun key(id: Int) = "t$id"
        fun idOf(key: String): Int? = key.removePrefix("t").toIntOrNull()
    }
}

/**
 * Tracks saved on the phone. Media3's DownloadManager does the work in a
 * foreground service, so saving carries on with the app closed and picks up
 * partial files where they stopped. A download that broke because the
 * server was unreachable is started again as soon as it is back.
 */
@UnstableApi
class SaveStore(
    private val context: Context,
    private val api: Api,
    private val storage: MediaStorage,
    private val scope: CoroutineScope,
) {
    val manager = DownloadManager(
        context, storage.databaseProvider, storage.savedCache, storage.upstream, Executors.newFixedThreadPool(2),
    ).apply {
        maxParallelDownloads = 2
        requirements = Requirements(Requirements.NETWORK)
    }

    private val _saved = MutableStateFlow<Map<Int, Long>>(emptyMap())
    /** Saved track id → bytes on the phone. */
    val saved: StateFlow<Map<Int, Long>> = _saved.asStateFlow()

    private val _progress = MutableStateFlow<Map<Int, Float>>(emptyMap())
    /** In flight: track id → 0…1. */
    val progress: StateFlow<Map<Int, Float>> = _progress.asStateFlow()

    private val _failed = MutableStateFlow<Set<Int>>(emptySet())
    val failed: StateFlow<Set<Int>> = _failed.asStateFlow()

    private var ticker: Job? = null

    init {
        manager.addListener(object : DownloadManager.Listener {
            override fun onInitialized(downloadManager: DownloadManager) = reloadAll()
            override fun onDownloadChanged(downloadManager: DownloadManager, download: Download, finalException: Exception?) =
                apply(download)
            override fun onDownloadRemoved(downloadManager: DownloadManager, download: Download) {
                val id = MediaStorage.idOf(download.request.id) ?: return
                _saved.value -= id
                _progress.value -= id
                _failed.value -= id
            }
        })
        manager.resumeDownloads()
    }

    fun isSaved(id: Int): Boolean = id in _saved.value
    val totalBytes: Long get() = _saved.value.values.sum()

    /** Save tracks for offline. Unplayable or already saved ones are skipped. */
    fun save(tracks: List<Track>) {
        for (t in tracks) {
            if (t.blocked || isSaved(t.id) || t.id in _progress.value) continue
            val request = runCatching {
                DownloadRequest.Builder(MediaStorage.key(t.id), Uri.parse(api.streamUrl(t.id)))
                    .setCustomCacheKey(MediaStorage.key(t.id))
                    .build()
            }.getOrNull() ?: return
            _progress.value += (t.id to 0f)
            _failed.value -= t.id
            add(request)
        }
    }

    fun remove(ids: Collection<Int>) {
        for (id in ids) {
            val key = MediaStorage.key(id)
            try {
                DownloadService.sendRemoveDownload(context, SaveService::class.java, key, false)
            } catch (e: Exception) {
                manager.removeDownload(key)
            }
        }
    }

    fun removeAll() = remove(_saved.value.keys + _progress.value.keys + _failed.value)

    /** Back online: start again what broke while the server was away. */
    fun retryFailed() {
        scope.launch(Dispatchers.IO) {
            val failed = mutableListOf<DownloadRequest>()
            manager.downloadIndex.getDownloads(Download.STATE_FAILED).use { c ->
                while (c.moveToNext()) failed += c.download.request
            }
            if (failed.isEmpty()) return@launch
            launch(Dispatchers.Main) { failed.forEach(::add) }
        }
    }

    private fun add(request: DownloadRequest) {
        try {
            DownloadService.sendAddDownload(context, SaveService::class.java, request, false)
        } catch (e: Exception) {
            // The app is in the background and may not start a service now:
            // the manager still runs while the process lives.
            manager.addDownload(request)
        }
        startTicker()
    }

    private fun reloadAll() {
        scope.launch(Dispatchers.IO) {
            val saved = mutableMapOf<Int, Long>()
            val progress = mutableMapOf<Int, Float>()
            val failed = mutableSetOf<Int>()
            manager.downloadIndex.getDownloads().use { c ->
                while (c.moveToNext()) {
                    val d = c.download
                    val id = MediaStorage.idOf(d.request.id) ?: continue
                    when (d.state) {
                        Download.STATE_COMPLETED -> saved[id] = d.bytesDownloaded
                        Download.STATE_FAILED -> failed += id
                        Download.STATE_REMOVING -> Unit
                        else -> progress[id] = (d.percentDownloaded.coerceAtLeast(0f)) / 100f
                    }
                }
            }
            _saved.value = saved
            _progress.value = progress
            _failed.value = failed
            if (progress.isNotEmpty()) launch(Dispatchers.Main) { startTicker() }
        }
    }

    private fun apply(d: Download) {
        val id = MediaStorage.idOf(d.request.id) ?: return
        when (d.state) {
            Download.STATE_COMPLETED -> {
                _saved.value += (id to d.bytesDownloaded)
                _progress.value -= id
                _failed.value -= id
            }
            Download.STATE_FAILED -> {
                _progress.value -= id
                _failed.value += id
            }
            Download.STATE_REMOVING -> {
                _progress.value -= id
            }
            else -> {
                _progress.value += (id to d.percentDownloaded.coerceAtLeast(0f) / 100f)
                startTicker()
            }
        }
    }

    /** The manager reports states, not progress: read it while something downloads. */
    private fun startTicker() {
        if (ticker?.isActive == true) return
        ticker = scope.launch(Dispatchers.Main) {
            while (isActive) {
                val current = manager.currentDownloads
                if (current.isEmpty() && _progress.value.isEmpty()) break
                val map = _progress.value.toMutableMap()
                for (d in current) {
                    val id = MediaStorage.idOf(d.request.id) ?: continue
                    if (d.state == Download.STATE_DOWNLOADING || d.state == Download.STATE_QUEUED || d.state == Download.STATE_RESTARTING)
                        map[id] = d.percentDownloaded.coerceAtLeast(0f) / 100f
                }
                _progress.value = map
                delay(1000)
            }
        }
    }
}

/** Runs the saving in the foreground, with its progress in a notification. */
@UnstableApi
class SaveService : DownloadService(
    NOTIFICATION_ID,
    DEFAULT_FOREGROUND_NOTIFICATION_UPDATE_INTERVAL,
    CHANNEL_ID,
    R.string.downloads_channel,
    R.string.downloads_channel_description,
) {
    // Android 15 allows a data-sync service 6 hours a day; past that it must
    // stop here or the system crashes the app. Saving picks up on next start.
    override fun onTimeout(startId: Int, fgsType: Int) {
        stopSelf()
    }

    private val helper by lazy { DownloadNotificationHelper(this, CHANNEL_ID) }

    override fun getDownloadManager(): DownloadManager = GrailApp.graph.saves.manager

    override fun getScheduler(): Scheduler = PlatformScheduler(this, JOB_ID)

    override fun getForegroundNotification(downloads: MutableList<Download>, notMetRequirements: Int): Notification =
        helper.buildProgressNotification(this, R.drawable.ic_stat_grail, null, null, downloads, notMetRequirements)

    private companion object {
        const val NOTIFICATION_ID = 2
        const val JOB_ID = 7
        const val CHANNEL_ID = "saving"
    }
}
