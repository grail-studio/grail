package app.grail.android.core

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.io.File
import java.util.UUID

/**
 * Every track played on the phone, online or not: a listen (30 s, or half
 * of a short one) or a skip (a few seconds), for the statistics. Sent to /api/sync (protocol v2, V8) whenever the
 * server is reachable: it scrobbles them at the time they happened and the
 * radio learns what was heard. Each entry's id makes a resend harmless.
 */
class PlayJournal(context: Context, private val api: Api) {
    @Serializable
    data class Entry(
        val id: String, val trackId: Int, val playedAt: Double, val seconds: Double,
        // From 0.1.21: how long the track is, heard to the end, how it came to
        // play ("picked", "queued", "auto", "radio"), and offline or not.
        val length: Double? = null, val finished: Boolean? = null,
        val source: String? = null, val offline: Boolean? = null,
    )

    private val file = File(context.filesDir, "plays.json")
    private val lock = Mutex()
    private val syncLock = Mutex()
    private var entries: MutableList<Entry> = runCatching {
        GrailJson.decodeFromString(ListSerializer(Entry.serializer()), file.readText()).toMutableList()
    }.getOrElse { mutableListOf() }

    val unsentCount: Int get() = entries.size

    suspend fun record(trackId: Int, seconds: Double, length: Double, finished: Boolean, source: String, offline: Boolean) = lock.withLock {
        entries.add(Entry(UUID.randomUUID().toString(), trackId, System.currentTimeMillis() / 1000.0, Math.round(seconds).toDouble(),
            length.takeIf { it > 0 }?.let { Math.round(it).toDouble() }, finished, source, offline))
        if (entries.size > KEEP) entries = entries.takeLast(KEEP).toMutableList()
        persist()
    }

    /** Hand the listens to the server and forget the ones it confirmed. */
    suspend fun sync() {
        if (!syncLock.tryLock()) return
        try {
            while (true) {
                val batch = lock.withLock { entries.take(500) }
                if (batch.isEmpty()) return
                val body = batch.map {
                    buildJsonObject {
                        put("id", it.id); put("track_id", it.trackId)
                        put("played_at", it.playedAt); put("seconds", it.seconds)
                        it.length?.let { v -> put("track_seconds", v) }
                        it.finished?.let { v -> put("finished", v) }
                        it.source?.let { v -> put("source", v) }
                        it.offline?.let { v -> put("offline", v) }
                    }
                }
                val accepted = runCatching { api.syncPlays(body) }.getOrNull()?.toSet()
                if (accepted.isNullOrEmpty()) return
                lock.withLock {
                    entries.removeAll { it.id in accepted }
                    persist()
                }
            }
        } finally {
            syncLock.unlock()
        }
    }

    private suspend fun persist() = withContext(Dispatchers.IO) {
        val tmp = File(file.parentFile, "plays.json.tmp")
        tmp.writeText(GrailJson.encodeToString(ListSerializer(Entry.serializer()), entries.toList()))
        tmp.renameTo(file)
    }

    private companion object {
        const val KEEP = 5000
    }
}
