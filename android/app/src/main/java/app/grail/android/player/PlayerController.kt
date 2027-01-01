package app.grail.android.player

import android.content.ComponentName
import android.content.Context
import androidx.core.content.ContextCompat
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.session.MediaController
import androidx.media3.session.SessionToken
import app.grail.android.core.Api
import app.grail.android.core.Connectivity
import app.grail.android.core.LibraryStore
import app.grail.android.core.MediaStorage
import app.grail.android.core.SaveStore
import app.grail.android.core.Speaker
import app.grail.android.core.Track
import com.google.common.util.concurrent.ListenableFuture
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import app.grail.android.core.PlayerSnapshot
import app.grail.android.core.GrailJson
import kotlinx.coroutines.withContext
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonPrimitive
import app.grail.android.core.tr

/**
 * What the screens talk to. Locally it drives the [PlaybackService] through a
 * MediaController; while a speaker plays this person's music it is the
 * remote for it instead ([RemoteSession]), with the same queue / play /
 * pause / next on screen.
 */
@UnstableApi
class PlayerController(
    private val context: Context,
    private val api: Api,
    private val library: LibraryStore,
    private val saves: SaveStore,
    private val storage: MediaStorage,
    private val connectivity: Connectivity,
    private val scope: CoroutineScope,
) {
    data class State(
        val queue: List<Track> = emptyList(),
        val index: Int = -1,
        val isPlaying: Boolean = false,
        val buffering: Boolean = false,
        val shuffle: Boolean = false,
        /** Player.REPEAT_MODE_* */
        val repeat: Int = Player.REPEAT_MODE_OFF,
        /** The speaker being remote-controlled, if any. */
        val remote: String? = null,
        val remoteId: String? = null,
        /** "u:<host>" while in someone's jam. */
        val jamRoom: String? = null,
        /** The radio fills the queue from this when it runs low; null when off. */
        val radio: RadioSource? = null,
        val volume: Double = 1.0,
    ) {
        val current: Track? get() = queue.getOrNull(index)
        val upNext: List<Track> get() = if (index + 1 < queue.size) queue.subList(index + 1, queue.size) else emptyList()
    }

    data class Clock(val position: Double = 0.0, val duration: Double = 0.0)

    private val _state = MutableStateFlow(State())
    val state: StateFlow<State> = _state.asStateFlow()

    private val _clock = MutableStateFlow(Clock())
    val clock: StateFlow<Clock> = _clock.asStateFlow()

    /** The track whose Track info is open (any screen can open it; MainActivity shows it). */
    val showInfo = MutableStateFlow<Track?>(null)

    private val _message = MutableStateFlow<String?>(null)
    val message: StateFlow<String?> = _message.asStateFlow()

    private var future: ListenableFuture<MediaController>? = null
    private var controller: MediaController? = null
    private val pending = mutableListOf<(MediaController) -> Unit>()
    private var remote: RemoteSession? = null
    private var remoteWatch: Job? = null
    private val radioPicker = RadioPicker(context)
    private var radio: RadioSource? = null

    // ── This phone as a device (iOS startPresence) ─────────────────────────
    /** Set by MainActivity: is the app on screen? */
    @Volatile var foreground = false
    private var presence: Job? = null
    /** The server has the music on this phone: tell it of each track, pause and play. */
    private var hosting = false
    private var wasActive: Boolean? = null
    private var mirrored: Pair<Int?, Boolean>? = null
    // While the music is here: the server's player version as last seen, and
    // the queue last sent (a jam guest's change shows as a newer version).
    private var serverRev: Long? = null
    // Tracks put in Up next by hand (Play next, Add to queue): starting a
    // playlist or album keeps the ones not heard yet, right after it.
    private val userQueued = mutableSetOf<Int>()
    /** What the radio lined up, and the track someone started by hand: for
     *  the statistics, how each track came to play ([howCame]). */
    private val radioQueued = mutableSetOf<Int>()
    private var pickedId: Int? = null

    /** "picked" (started by hand), "queued" (put in the queue by hand),
     *  "radio", or "auto" (the album or playlist went on to it). */
    fun howCame(id: Int): String = when {
        id == pickedId -> "picked"
        id in userQueued -> "queued"
        id in radioQueued -> "radio"
        else -> "auto"
    }

    /** The picked track has had its play: what comes next is not picked. */
    fun heard(id: Int) { if (id == pickedId) pickedId = null }
    private var sentIds: List<Int> = emptyList()

    /**
     * Says "this phone is here" every few seconds while the app is open (and
     * while it plays in the background), so the web lists it among the
     * person's devices and can move the music to it. Moved here, the phone
     * takes the server's queue and place and plays them itself, and keeps the
     * server told until another device takes the music.
     */
    fun startPresence() {
        if (presence != null) return
        presence = scope.launch {
            while (true) {
                if (foreground || _state.value.isPlaying) {
                    try { beat() } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (_: Exception) {}
                }
                delay(if (foreground) 4_000L else 10_000L)
            }
        }
    }

    private suspend fun beat() {
        if (!connectivity.isOnline || jamHostId != null) return
        val host = hosting && remote == null
        val answer = api.heartbeat(if (host) _clock.value.position else null, if (host) serverRev else null)
        val active = answer.active
        val was = wasActive
        wasActive = active
        if (remote != null) { hosting = false; listenAsHost(false); return }
        // Friends in your jam while you play on this phone: the phone becomes
        // the jam's player, so they see and hear what plays and can add to it.
        val st = _state.value
        if (!hosting && answer.jamGuests && st.isPlaying && st.current != null) { hostJam(); return }
        listenAsHost(active && hosting && answer.jamGuests)
        if (active && hosting) {
            answer.rev?.let { serverRev = it }
            if (answer.changed) follow() else if (st.queue.map { it.id } != sentIds) sendQueue()
            return
        }
        if (active && !hosting) {
            // Only a move made while the app is open: the server still naming
            // this phone from before never makes a sound; it lets go instead.
            if (was == false) takeOver()
            else if (was == null && !_state.value.isPlaying)
                runCatching { api.playerCommand("release", mapOf("position" to JsonPrimitive(_clock.value.position))) }
        } else if (!active && hosting) {
            hosting = false
            // The jam lost its player while this phone slept: nobody took the
            // music, so it is still ours: take it back rather than stop.
            if (answer.free && answer.jamGuests) {
                if (_state.value.isPlaying) hostJam()
                return
            }
            if (_state.value.isPlaying) {
                withController { it.pause() }
                _message.value = tr("Playing on another device now")
            }
        }
    }

    // While friends are in your jam and it plays here, the room's changes
    // (a guest skipped, paused, queued) come down a stream at once: waiting
    // for the next heartbeat kept a skip silent for up to ten seconds.
    private var hostStream: Job? = null
    @Volatile private var ownCommands = 0

    private fun listenAsHost(on: Boolean) {
        if (!on) { hostStream?.cancel(); hostStream = null; return }
        if (hostStream?.isActive == true) return
        hostStream = scope.launch(Dispatchers.IO) {
            while (isActive) {
                try {
                    val req = okhttp3.Request.Builder()
                        .url(api.url("/api/player/stream?room=me"))
                        .header("Accept", "text/event-stream")
                        .build()
                    api.streamHttp.newCall(req).execute().use { resp ->
                        if (resp.code != 200) throw java.io.IOException("stream ${resp.code}")
                        val source = resp.body!!.source()
                        while (isActive) {
                            val line = source.readUtf8Line() ?: break
                            if (!line.startsWith("data:")) continue
                            val snap = runCatching {
                                PlayerSnapshot.parse(GrailJson.parseToJsonElement(line.removePrefix("data:").trim()), api::decodeTrack)
                            }.getOrNull() ?: continue
                            if (snap.activeDeviceId != api.deviceId || ownCommands > 0) continue
                            if ((serverRev ?: -1) >= snap.rev) continue
                            val same = snap.current?.id == mirrored?.first && snap.isPlaying == mirrored?.second &&
                                snap.queue.map { it.id } == sentIds
                            if (same) { serverRev = snap.rev; continue }
                            withContext(Dispatchers.Main) { follow() }
                        }
                    }
                } catch (e: Exception) {
                    if (e is kotlinx.coroutines.CancellationException) throw e
                }
                delay(2000)
            }
        }
    }

    /** A command of this phone's own: its echo on the stream is not someone else's change. */
    private suspend fun <T> own(block: suspend () -> T): T {
        ownCommands++
        try { return block() } finally { ownCommands-- }
    }

    /** Put this phone's queue and place on the server and play it from here. */
    private suspend fun hostJam() {
        val st = _state.value
        val ids = st.queue.map { it.id }
        runCatching {
            api.playerCommand("load", mapOf(
                "track_ids" to JsonArray(ids.map { JsonPrimitive(it) }),
                "index" to JsonPrimitive(st.index.coerceAtLeast(0)),
                "position" to JsonPrimitive(_clock.value.position),
                "play" to JsonPrimitive(st.isPlaying),
            ))
            api.playerCommand("claim", mapOf("position" to JsonPrimitive(_clock.value.position)))
        }.onSuccess { snap ->
            hosting = true
            mirrored = st.current?.id to st.isPlaying
            sentIds = ids
            serverRev = snap.rev
        }
    }

    /** A change made here (Play next, a drag, a removal) goes to the server. */
    private fun sendQueue() {
        val st = _state.value
        val ids = st.queue.map { it.id }
        sentIds = ids
        scope.launch {
            runCatching {
                own { api.playerCommand("load", mapOf(
                    "track_ids" to JsonArray(ids.map { JsonPrimitive(it) }),
                    "index" to JsonPrimitive(st.index.coerceAtLeast(0)),
                    "position" to JsonPrimitive(_clock.value.position),
                    "play" to JsonPrimitive(st.isPlaying),
                )) }
            }.onSuccess { serverRev = it.rev }
        }
    }

    /** Someone else changed the player (a jam guest queued, skipped, paused): follow it. */
    private suspend fun follow() {
        val snap = runCatching { api.playerState() }.getOrNull() ?: return
        if (snap.activeDeviceId != api.deviceId || snap.currentIdx !in snap.queue.indices) return
        val tracks = snap.queue.map { library.track(it.id) ?: it }
        val playing = snap.isPlaying
        val st = _state.value
        mirrored = tracks[snap.currentIdx].id to playing
        sentIds = tracks.map { it.id }
        serverRev = snap.rev
        withController { c ->
            if (tracks[snap.currentIdx].id == st.current?.id && c.currentMediaItemIndex == st.index) {
                // Same track: swap what's around it without a gap in the sound.
                val cur = c.currentMediaItemIndex
                if (cur + 1 < c.mediaItemCount) c.removeMediaItems(cur + 1, c.mediaItemCount)
                if (cur > 0) c.removeMediaItems(0, cur)
                c.addMediaItems(0, tracks.take(snap.currentIdx).map { Items.of(it, api) })
                c.addMediaItems(tracks.drop(snap.currentIdx + 1).map { Items.of(it, api) })
                if (playing != c.isPlaying) { if (playing) c.play() else c.pause() }
            } else {
                c.setMediaItems(tracks.map { Items.of(it, api) }, snap.currentIdx, (snap.position * 1000).toLong())
                c.prepare()
                c.playWhenReady = playing
            }
        }
    }

    /** The music moved here: the server's queue and place, playing if it was. */
    private suspend fun takeOver() {
        val snap = runCatching { api.playerState() }.getOrNull() ?: return
        if (snap.activeDeviceId != api.deviceId || snap.currentIdx !in snap.queue.indices) return
        val tracks = snap.queue.map { library.track(it.id) ?: it }
        val playing = snap.isPlaying
        hosting = true
        mirrored = tracks[snap.currentIdx].id to playing
        if (!canPlay(tracks[snap.currentIdx])) {
            _message.value = tr("Can't play it here: not saved on this phone")
            return
        }
        withController { c ->
            c.setMediaItems(tracks.map { Items.of(it, api) }, snap.currentIdx, (snap.position * 1000).toLong())
            c.prepare()
            c.playWhenReady = playing
        }
        _message.value = tr("Playing on this phone")
    }

    /** While the music is here: a new track, a pause or a play goes to the server too. */
    private fun mirrorToServer(st: State) {
        if (!hosting || remote != null || !connectivity.isOnline) return
        val now = st.current?.id to st.isPlaying
        val before = mirrored
        if (now == before) return
        mirrored = now
        scope.launch {
            runCatching { own {
                if (now.first != before?.first) {
                    sentIds = st.queue.map { it.id }
                    api.playerCommand("load", mapOf(
                        "track_ids" to JsonArray(st.queue.map { JsonPrimitive(it.id) }),
                        "index" to JsonPrimitive(st.index.coerceAtLeast(0)),
                        "position" to JsonPrimitive(_clock.value.position),
                        "play" to JsonPrimitive(now.second),
                    ))
                } else api.playerCommand(if (now.second) "resume" else "pause", mapOf("via" to JsonPrimitive("phone")))
            } }.onSuccess { serverRev = it.rev }
        }
    }
    private var lastHeard = -1

    init {
        scope.launch {
            while (isActive) {
                tick()
                delay(500)
            }
        }
    }

    // ── Connection to the service ──────────────────────────────────────────

    fun connect() {
        if (future != null) return
        val token = SessionToken(context, ComponentName(context, PlaybackService::class.java))
        val f = MediaController.Builder(context, token).buildAsync()
        future = f
        f.addListener({
            val c = runCatching { f.get() }.getOrNull()
            if (c == null) {
                future = null
                return@addListener
            }
            controller = c
            c.addListener(listener)
            publish()
            pending.toList().forEach { it(c) }
            pending.clear()
        }, ContextCompat.getMainExecutor(context))
    }

    private fun withController(block: (MediaController) -> Unit) {
        val c = controller
        if (c != null) block(c) else {
            pending += block
            connect()
        }
    }

    private val listener = object : Player.Listener {
        override fun onEvents(player: Player, events: Player.Events) = publish()
    }

    private fun publish() {
        if (remote != null) return
        val c = controller ?: return
        val queue = (0 until c.mediaItemCount).mapNotNull { Items.track(c.getMediaItemAt(it), library::track) }
        _state.value = State(
            queue = queue,
            index = if (queue.isEmpty()) -1 else c.currentMediaItemIndex,
            isPlaying = c.isPlaying || (c.playWhenReady && c.playbackState == Player.STATE_BUFFERING),
            buffering = c.playbackState == Player.STATE_BUFFERING,
            shuffle = c.shuffleModeEnabled,
            repeat = c.repeatMode,
            radio = radio,
        )
        tick()
        radioFill(c)
        mirrorToServer(_state.value)
        applyLevel(c)
    }

    /** Loudness levelling: each track at its own level (Settings → Even out loudness). */
    fun applyLevel(c: MediaController? = controller) {
        c ?: return
        val on = context.getSharedPreferences("grail", Context.MODE_PRIVATE).getBoolean("level_loudness", true)
        val level = if (on) _state.value.current?.levelVolume ?: 1f else 1f
        if (c.volume != level) c.volume = level
    }

    // ── Radio ──────────────────────────────────────────────────────────────

    /** Radio on (from [source]) or off. On a speaker the server's radio does it. */
    fun setRadio(source: RadioSource?) {
        remote?.let { r ->
            r.send("radio_mode", if (source == null) mapOf("enabled" to JsonPrimitive(false))
                else mapOf("enabled" to JsonPrimitive(true), "source" to JsonPrimitive(source.serverSource)))
            return
        }
        radio = source
        _message.value = source?.let { tr("Radio: {0}", it.title) } ?: tr("Radio off")
        val c = controller
        if (c == null) { if (source != null) radioStart() } else if (c.mediaItemCount == 0 && source != null) radioStart() else publish()
    }

    /** Nothing playing: the radio starts from its own picks. */
    private fun radioStart() {
        val src = radio ?: return
        val picks = radioPicker.pick(RadioPicker.LOOKAHEAD, radioPool(src), src, emptyList())
        if (picks.isEmpty()) { _message.value = tr("Nothing here can play"); return }
        play(picks)
        pickedId = null
        radioQueued += picks.map { it.id }
    }

    private fun radioPool(src: RadioSource): List<Track> {
        val snap = library.snapshot.value
        val all = snap.tracks.filter(::canPlay)
        return when (src) {
            RadioSource.LIBRARY -> all
            RadioSource.LIKED -> all.filter { it.id in snap.liked }
            RadioSource.SAVED -> all.filter { saves.isSaved(it.id) }
        }
    }

    /** Line up more when fewer than two are left ahead. */
    private fun radioFill(c: MediaController) {
        val st = _state.value
        st.current?.let { if (it.id != lastHeard) { lastHeard = it.id; radioPicker.noteHeard(it.id) } }
        val src = radio ?: return
        if (st.queue.isEmpty() || st.upNext.size >= 2) return
        val picks = radioPicker.pick(RadioPicker.LOOKAHEAD, radioPool(src), src, st.queue)
        if (picks.isNotEmpty()) {
            radioQueued += picks.map { it.id }
            c.addMediaItems(picks.map { Items.of(it, api) })
        }
    }

    private fun tick() {
        val r = remote
        if (r != null) {
            _clock.value = Clock(r.position(), r.snapshot.value.current?.duration ?: 0.0)
            return
        }
        val c = controller ?: return
        val dur = c.duration.takeIf { it > 0 }?.div(1000.0) ?: (_state.value.current?.duration ?: 0.0)
        _clock.value = Clock(c.currentPosition.coerceAtLeast(0) / 1000.0, dur)
    }

    // ── What can play ──────────────────────────────────────────────────────

    /** Saved, already in the stream cache, or the server is there to stream it. */
    fun canPlay(t: Track): Boolean {
        if (t.blocked) return false
        if (remote != null) return connectivity.isOnline
        return saves.isSaved(t.id) || (connectivity.isOnline && t.isPlayableOnDevice) ||
            storage.isComplete(storage.streamCache, t.id)
    }

    // ── Commands ───────────────────────────────────────────────────────────

    /** Play [tracks] from [startAt]. What can't play right now is left out. */
    fun play(tracks: List<Track>, startAt: Int = 0, shuffle: Boolean = false) {
        val playable = tracks.withIndex().filter { canPlay(it.value) }
        if (playable.isEmpty()) {
            _message.value = if (connectivity.isOnline) tr("Nothing here can play") else tr("Not saved on this phone, and the server isn't reachable")
            return
        }
        val first = if (shuffle) playable.indices.random() else playable.indexOfFirst { it.index >= startAt }.coerceAtLeast(0)
        var list = playable.map { it.value }
        remote?.let { r ->
            r.send("load", mapOf(
                "track_ids" to JsonArray(list.map { JsonPrimitive(it.id) }),
                "index" to JsonPrimitive(first),
                "position" to JsonPrimitive(0),
                "play" to JsonPrimitive(true),
                "keep_queued" to JsonPrimitive(true),
            ))
            if (shuffle) r.send("shuffle", mapOf("on" to JsonPrimitive(true)))
            return
        }
        val st = _state.value
        val kept = if (st.index >= 0) st.queue.drop(st.index + 1).filter { it.id in userQueued && it.id != list[first].id } else emptyList()
        userQueued.clear(); userQueued.addAll(kept.map { it.id })
        radioQueued.removeAll(list.map { it.id }.toSet())
        pickedId = list[first].id
        if (kept.isNotEmpty()) list = list.take(first + 1) + kept + list.drop(first + 1)
        withController { c ->
            c.shuffleModeEnabled = shuffle
            c.setMediaItems(list.map { Items.of(it, api) }, first, 0L)
            c.prepare()
            c.play()
        }
    }

    fun toggle() {
        remote?.let { it.send("toggle"); return }
        withController { c ->
            if (c.isPlaying) c.pause() else {
                if (c.playbackState == Player.STATE_IDLE || c.playbackState == Player.STATE_ENDED) c.prepare()
                if (c.playbackState == Player.STATE_ENDED) c.seekToDefaultPosition()
                c.play()
            }
        }
    }

    fun next() {
        remote?.let { r -> r.send("next", r.snapshot.value.current?.let { mapOf("track_id" to JsonPrimitive(it.id)) } ?: emptyMap()); return }
        withController { if (it.hasNextMediaItem()) it.seekToNextMediaItem() }
    }

    fun previous() {
        remote?.let { it.send("prev"); return }
        withController { it.seekToPrevious() }
    }

    fun seek(seconds: Double) {
        remote?.let { it.send("seek", mapOf("position" to JsonPrimitive(seconds))); return }
        withController { it.seekTo((seconds * 1000).toLong()) }
        _clock.value = _clock.value.copy(position = seconds)
    }

    fun jump(index: Int) {
        remote?.let { it.send("jump", mapOf("idx" to JsonPrimitive(index))); return }
        withController { c ->
            if (index in 0 until c.mediaItemCount) {
                pickedId = c.getMediaItemAt(index).mediaId.toIntOrNull()
                c.seekToDefaultPosition(index)
                c.prepare()
                c.play()
            }
        }
    }

    fun playNext(t: Track) {
        if (!canPlay(t)) { _message.value = tr("Can't play that offline"); return }
        remote?.let { it.send("play_next", mapOf("track_id" to JsonPrimitive(t.id))); return }
        userQueued += t.id
        radioQueued -= t.id
        withController { c ->
            if (c.mediaItemCount == 0) play(listOf(t)) else c.addMediaItem(c.currentMediaItemIndex + 1, Items.of(t, api))
        }
        _message.value = tr("Plays next: {0}", t.displayTitle)
    }

    fun enqueue(tracks: List<Track>) {
        val list = tracks.filter(::canPlay)
        if (list.isEmpty()) return
        remote?.let { it.send("enqueue", mapOf("track_ids" to JsonArray(list.map { t -> JsonPrimitive(t.id) }))); return }
        userQueued += list.map { it.id }
        radioQueued.removeAll(list.map { it.id }.toSet())
        withController { c ->
            if (c.mediaItemCount == 0) play(list) else c.addMediaItems(list.map { Items.of(it, api) })
        }
        _message.value = if (list.size == 1) tr("Added to the queue") else tr("Added {0} tracks to the queue", list.size)
    }

    /** Lined up by the radio, not by the person (here, or on the speaker controlled). */
    fun isRadioPick(id: Int): Boolean =
        remote?.let { id in it.snapshot.value.radioIds } ?: (id in radioQueued)

    /** Everything after the current track goes; with the radio on, what it
     *  lined up stays and it goes on. */
    fun clearUpNext() {
        remote?.let { it.send("clear"); return }
        userQueued.clear()
        val keepRadio = _state.value.radio != null
        withController { c ->
            val from = c.currentMediaItemIndex + 1
            for (i in c.mediaItemCount - 1 downTo from) {
                val id = c.getMediaItemAt(i).mediaId.toIntOrNull()
                if (!(keepRadio && id != null && id in radioQueued)) c.removeMediaItem(i)
            }
        }
        if (!keepRadio) radioQueued.clear()
    }

    /** Move a queued track from [from] to [to] (both queue indices). */
    fun move(from: Int, to: Int) {
        remote?.let {
            // With the id: in a jam someone may have moved the queue since.
            val id = _state.value.queue.getOrNull(from)?.id
            it.send("reorder", buildMap {
                put("from_idx", JsonPrimitive(from)); put("to_idx", JsonPrimitive(to))
                if (id != null) put("track_id", JsonPrimitive(id))
            })
            return
        }
        withController { c -> if (from in 0 until c.mediaItemCount && to in 0 until c.mediaItemCount) c.moveMediaItem(from, to) }
    }

    /**
     * Back online (or the app opened) with the phone idle while a speaker plays
     * this person's music: become its remote again, as before (iOS
     * reattachToPlayingSpeaker).
     */
    suspend fun reattachToPlayingSpeaker() {
        if (!connectivity.isOnline || remote != null || _state.value.isPlaying) return
        val snap = runCatching { api.playerState() }.getOrNull() ?: return
        val dev = snap.activeDeviceId
        if (snap.status != "playing" || dev == null) return
        val device = runCatching { api.devices() }.getOrNull()?.firstOrNull { it.deviceId == dev }
        // Only a speaker: another phone or a browser playing is not ours to follow.
        if (device == null || (!device.isCastClient && device.sharedId == null)) return
        if (remote != null || _state.value.isPlaying) return
        val name = device.name.ifEmpty { tr("Speaker") }
        val target = Speaker(id = device.sharedId ?: "device:$dev", name = name, online = true)
        val session = RemoteSession(target, snap, api, scope) { reason -> endRemote(reason) }
        remote = session
        session.start()
        watchRemote(session)
        _message.value = tr("Back on {0}", name)
    }

    /** Tracks deleted from the server leave the queue too. */
    fun dropTracks(gone: Set<Int>) {
        if (gone.isEmpty() || remote != null) return
        withController { c ->
            for (i in c.mediaItemCount - 1 downTo 0) if (c.getMediaItemAt(i).mediaId.toIntOrNull() in gone) c.removeMediaItem(i)
        }
    }

    fun removeAt(index: Int) {
        remote?.let { it.send("remove", mapOf("idx" to JsonPrimitive(index))); return }
        withController { if (index in 0 until it.mediaItemCount) it.removeMediaItem(index) }
    }

    fun toggleShuffle() {
        remote?.let { r -> r.send("shuffle", mapOf("on" to JsonPrimitive(!r.snapshot.value.shuffle))); return }
        withController { it.shuffleModeEnabled = !it.shuffleModeEnabled }
    }

    fun cycleRepeat() {
        if (remote != null) return          // the server's player has no repeat
        withController {
            it.repeatMode = when (it.repeatMode) {
                Player.REPEAT_MODE_OFF -> Player.REPEAT_MODE_ALL
                Player.REPEAT_MODE_ALL -> Player.REPEAT_MODE_ONE
                else -> Player.REPEAT_MODE_OFF
            }
        }
    }

    fun clearMessage() {
        _message.value = null
    }

    fun say(text: String) {
        _message.value = text
    }

    // ── Speakers (remote mode) ─────────────────────────────────────────────

    /**
     * "Play on <speaker>": the phone's queue and place go to the server, the
     * speaker starts playing them, the phone goes quiet and becomes the
     * remote. [take]: even if someone else is listening on it.
     */
    suspend fun playOn(speaker: Speaker, take: Boolean = false) {
        if (!connectivity.isOnline) { _message.value = tr("Speakers need the server"); return }
        if (jamHostId != null) { playJamOn(speaker, take); return }
        try {
            val st = _state.value
            val c = controller
            if (remote == null && st.current != null) {
                // At most 500 around the current one: the whole library as a
                // queue comes back in every snapshot and swamps the phone.
                val at = st.index.coerceAtLeast(0)
                val from = (at - 100).coerceAtLeast(0)
                val ids = st.queue.drop(from).take(500).map { JsonPrimitive(it.id) }
                api.playerCommand("load", mapOf(
                    "track_ids" to JsonArray(ids),
                    "index" to JsonPrimitive(at - from),
                    "position" to JsonPrimitive(_clock.value.position),
                ))
            }
            val snap = api.speakerPlayHere(speaker.id, take)
            c?.pause()
            remote?.stop()
            val session = RemoteSession(speaker, snap, api, scope) { reason -> endRemote(reason) }
            remote = session
            session.start()
            watchRemote(session)
            _message.value = tr("Playing on {0}", speaker.name)
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e
        } catch (e: Exception) {
            _message.value = e.message ?: tr("Couldn't reach the speaker")
        }
    }

    /** "This phone": take the music back from the speaker and play it here. */
    // ── Jam (as a guest: the phone is a remote for the host's player) ───────

    /** The host whose jam this phone is in, if any. */
    val jamHostId: Int? get() = remote?.room?.takeIf { it.startsWith("u:") }?.removePrefix("u:")?.toIntOrNull()

    suspend fun joinJam(hostId: Int, hostName: String) {
        if (!connectivity.isOnline || jamHostId == hostId) return
        val room = "u:$hostId"
        try {
            val snap = api.playerState(room)
            remote?.stop() ?: controller?.pause()
            val target = Speaker(id = "jam:$hostId", name = tr("{0}'s jam", hostName), online = true)
            val session = RemoteSession(target, snap, api, scope, room) { reason -> endRemote(reason) }
            remote = session
            session.start()
            watchRemote(session)
            _message.value = tr("In {0}'s jam", hostName)
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e
        } catch (e: Exception) {
            _message.value = e.message ?: tr("Couldn't ask the server")
        }
    }

    fun leaveJam(reason: String?) {
        if (jamHostId != null) endRemote(reason)
    }

    /** As a guest: the jam goes on, on this speaker (the host's or your own). */
    suspend fun playJamOn(speaker: Speaker, take: Boolean = false) {
        val r = remote ?: return
        if (jamHostId == null) return
        try {
            r.accept(api.speakerPlayHere(speaker.id, take, r.room))
            _message.value = tr("The jam plays on {0}", speaker.name)
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e
        } catch (e: Exception) {
            _message.value = e.message ?: tr("Couldn't reach the speaker")
        }
    }

    suspend fun playHere() {
        val r = remote ?: return
        // A guest can't take the host's music: leaving the jam is the way back.
        if (r.room != "me") { leaveJam(null); return }
        val snap = r.snapshot.value
        val position = r.position()
        r.sendNow("pause")
        r.sendNow("set_active", mapOf("target_device_id" to JsonNull))
        endRemote(null)
        val tracks = snap.queue.map { library.track(it.id) ?: it }
        if (tracks.isEmpty()) return
        withController { c ->
            c.setMediaItems(tracks.map { Items.of(it, api) }, snap.currentIdx.coerceIn(0, tracks.size - 1), (position * 1000).toLong())
            c.prepare()
            c.play()
        }
    }

    fun endRemote(reason: String?) {
        remote?.stop()
        remote = null
        remoteWatch?.cancel()
        remoteWatch = null
        publish()
        if (reason != null) _message.value = reason
    }

    val isRemote: Boolean get() = remote != null

    fun setRemoteVolume(level: Double) {
        remote?.send("volume", mapOf("level" to JsonPrimitive(level)))
    }

    private fun watchRemote(session: RemoteSession) {
        remoteWatch?.cancel()
        remoteWatch = scope.launch {
            session.snapshot.collectLatest { snap ->
                val queue = snap.queue.map { library.track(it.id) ?: it }
                _state.value = State(
                    queue = queue,
                    index = if (queue.isEmpty()) -1 else snap.currentIdx.coerceIn(0, queue.size - 1),
                    isPlaying = snap.isPlaying,
                    shuffle = snap.shuffle,
                    radio = if (snap.radioMode) (if (snap.radioSource == "liked") RadioSource.LIKED else RadioSource.LIBRARY) else null,
                    remote = session.name,
                    remoteId = session.speakerId,
                    jamRoom = session.room.takeIf { it != "me" },
                    volume = snap.volume,
                )
            }
        }
    }

    /** Server gone: a remote has nothing to control. */
    fun onOffline() {
        if (remote != null) endRemote(tr("The server isn't reachable: back to this phone"))
    }
}
