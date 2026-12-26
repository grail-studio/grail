package app.grail.android.core

import android.content.Context
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.put
import java.io.File

/**
 * What /api/lyrics/<id> returns (lyrics/service.payload), as in
 * ios/Grail/Core/Lyrics.swift. Line times are already right for our file;
 * only the listener's shared nudge (user_offset_ms) is applied here.
 */
data class Lyrics(
    /** ready | instrumental | none | searching */
    val status: String,
    val synced: Boolean,
    val lines: List<Line>,
    val userOffsetMs: Int,
    val source: String?,
    val refreshing: Boolean,
    val raw: JsonObject,
) {
    data class Line(val t: Double?, val text: String)

    /** The server is done looking (for now). */
    val isFinal: Boolean get() = status != "searching" && !refreshing
    val hasText: Boolean get() = lines.any { it.text.isNotEmpty() }

    /** Index of the line being sung at [position] (seconds into our file). */
    fun currentLine(position: Double): Int? {
        if (!synced) return null
        val t = position - userOffsetMs / 1000.0 + LEAD
        var found: Int? = null
        for ((i, line) in lines.withIndex()) {
            val lt = line.t ?: continue
            if (lt <= t) found = i else break
        }
        return found
    }

    companion object {
        /** Lines light up this much early: the eye needs a moment to land on them. */
        const val LEAD = 0.25

        fun parse(el: JsonElement): Lyrics? {
            val o = el as? JsonObject ?: return null
            fun p(k: String) = o[k] as? JsonPrimitive
            val lines = (o["lines"] as? JsonArray).orEmpty().mapNotNull { l ->
                val lo = l as? JsonObject ?: return@mapNotNull null
                Line((lo["t"] as? JsonPrimitive)?.doubleOrNull, (lo["text"] as? JsonPrimitive)?.takeIf { it.isString }?.content ?: "")
            }
            return Lyrics(
                status = p("status")?.takeIf { it.isString }?.content ?: "none",
                synced = p("synced")?.booleanOrNull ?: false,
                lines = lines,
                userOffsetMs = p("user_offset_ms")?.intOrNull ?: 0,
                source = p("source")?.takeIf { it.isString }?.content,
                refreshing = p("refreshing")?.booleanOrNull ?: false,
                raw = o,
            )
        }
    }
}

/** Lyrics kept on the phone (so they show offline) and fetched from the server. */
class LyricsStore(context: Context, private val api: Api, private val connectivity: Connectivity, private val scope: CoroutineScope) {
    private val dir = File(context.filesDir, "lyrics").apply { mkdirs() }
    private val _entries = MutableStateFlow<Map<Int, Lyrics>>(emptyMap())
    val entries: StateFlow<Map<Int, Lyrics>> = _entries.asStateFlow()
    private val loading = mutableSetOf<Int>()
    private val fetched = mutableSetOf<Int>()

    /** What's on the phone right away; then the server, asked again while it searches. */
    fun load(id: Int) {
        if (!loading.add(id)) return
        scope.launch {
            try {
                if (_entries.value[id] == null) readDisk(id)?.let { _entries.value += (id to it) }
                if (!connectivity.isOnline || id in fetched) return@launch
                repeat(20) {
                    val fresh = runCatching { Lyrics.parse(api.json("/api/lyrics/$id", timeoutSec = 15)) }.getOrNull() ?: return@launch
                    // "searching" with nothing to show must not hide what we had.
                    if (fresh.hasText || fresh.isFinal) store(id, fresh)
                    if (fresh.isFinal) { fetched += id; return@launch }
                    delay(2000)
                }
            } finally {
                loading.remove(id)
            }
        }
    }

    /** "Search again": the server looks everywhere again, Soulseek included. */
    fun refresh(id: Int) {
        scope.launch {
            runCatching { api.raw("/api/lyrics/$id/refresh", "POST") }
            fetched.remove(id)
            load(id)
        }
    }

    /** Words come early or late: nudge them (shared with everyone on this server). */
    fun nudge(id: Int, deltaMs: Int) {
        val l = _entries.value[id] ?: return
        val ms = l.userOffsetMs + deltaMs
        _entries.value += (id to l.copy(userOffsetMs = ms))
        scope.launch {
            runCatching { api.raw("/api/lyrics/$id/offset", "POST", buildJsonObject { put("offset_ms", ms) }) }
        }
    }

    private suspend fun store(id: Int, l: Lyrics) {
        _entries.value += (id to l)
        withContext(Dispatchers.IO) { runCatching { File(dir, "$id.json").writeText(l.raw.toString()) } }
    }

    private suspend fun readDisk(id: Int): Lyrics? = withContext(Dispatchers.IO) {
        runCatching { Lyrics.parse(GrailJson.parseToJsonElement(File(dir, "$id.json").readText())) }.getOrNull()
    }
}
