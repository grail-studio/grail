package app.grail.android.player

import app.grail.android.core.Api
import app.grail.android.core.GrailJson
import app.grail.android.core.PlayerSnapshot
import app.grail.android.core.Speaker
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonElement
import okhttp3.Request
import app.grail.android.core.tr

/**
 * The phone as a remote for a speaker that plays this person's player
 * (docs/player-protocol.md, section 9). Live state comes over the server's
 * SSE stream; a snapshot older than one already seen is dropped (rev, V1).
 * Nothing here guesses who is playing: the session ends as soon as a
 * snapshot names another device.
 */
class RemoteSession(
    val speaker: Speaker,
    first: PlayerSnapshot,
    private val api: Api,
    private val scope: CoroutineScope,
    /** "me", or "u:<host id>" for someone else's jam. */
    val room: String = "me",
    private val onEnded: (String) -> Unit,
) {
    private val _snapshot = MutableStateFlow(first)
    val snapshot: StateFlow<PlayerSnapshot> = _snapshot.asStateFlow()
    /** When the last snapshot arrived, to move the position between snapshots. */
    @Volatile var snapshotAt: Long = System.currentTimeMillis()
        private set

    private val speakerDeviceId: String? = first.activeDeviceId
    private var lastRev = first.rev
    private var stream: Job? = null
    @Volatile private var call: okhttp3.Call? = null

    val name: String get() = speaker.name
    val speakerId: String get() = speaker.id

    /** Position now, counted from the last snapshot while it plays. */
    fun position(): Double {
        val s = _snapshot.value
        if (!s.isPlaying) return s.position
        val pos = s.position + (System.currentTimeMillis() - snapshotAt) / 1000.0
        val dur = s.current?.duration ?: 0.0
        return if (dur > 0) minOf(pos, dur) else pos
    }

    fun start() {
        stream?.cancel()
        stream = scope.launch(Dispatchers.IO) { streamLoop() }
    }

    fun stop() {
        stream?.cancel()
        stream = null
        call?.cancel()
    }

    fun refresh() {
        scope.launch { runCatching { api.playerState(room) }.onSuccess(::accept) }
    }

    fun send(cmd: String, args: Map<String, JsonElement> = emptyMap()) {
        scope.launch { sendNow(cmd, args) }
    }

    suspend fun sendNow(cmd: String, args: Map<String, JsonElement> = emptyMap()) {
        try { accept(api.playerCommand(cmd, args, room)) }
        catch (e: kotlinx.coroutines.CancellationException) { throw e }
        catch (_: Exception) {}
    }

    fun accept(snap: PlayerSnapshot) {
        if (snap.rev <= lastRev && snap.rev != 0L) return
        lastRev = snap.rev
        // A jam's music may move to another speaker of the host's: not an end.
        if (room == "me" && speakerDeviceId != null && snap.activeDeviceId != speakerDeviceId) {
            stop()
            onEnded(tr("{0} stopped playing for you", speaker.name))
            return
        }
        snapshotAt = System.currentTimeMillis()
        _snapshot.value = snap
    }

    private suspend fun streamLoop() {
        while (currentCoroutineContext().isActive) {
            try {
                val req = Request.Builder()
                    .url(api.url("/api/player/stream?room=$room"))
                    .header("Accept", "text/event-stream")
                    .build()
                val c = api.streamHttp.newCall(req).also { call = it }
                c.execute().use { resp ->
                    if (resp.code != 200) throw java.io.IOException("stream ${resp.code}")
                    val source = resp.body!!.source()
                    while (true) {
                        val line = source.readUtf8Line() ?: break
                        if (!line.startsWith("data:")) continue
                        val json = line.removePrefix("data:").trim()
                        val snap = runCatching {
                            PlayerSnapshot.parse(GrailJson.parseToJsonElement(json), api::decodeTrack)
                        }.getOrNull() ?: continue
                        withContext(Dispatchers.Main) { accept(snap) }
                    }
                }
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                // Dropped or refused: try again shortly.
            }
            delay(2000)
        }
    }
}
