package app.grail.android.player

import android.content.Context
import app.grail.android.core.Track
import app.grail.android.core.tr
import org.json.JSONObject
import kotlin.random.Random

/** What the radio plays from (iOS RadioSource). */
enum class RadioSource(val id: String) {
    LIBRARY("library"), LIKED("liked"), SAVED("saved");

    val title: String get() = when (this) {
        LIBRARY -> tr("Whole library")
        LIKED -> tr("Liked")
        SAVED -> tr("On this phone")
    }

    /** The server's name for it. "On this phone" means nothing to a speaker: the whole library. */
    val serverSource: String get() = if (this == LIKED) "liked" else "library"

    companion object {
        fun of(id: String?): RadioSource? = entries.firstOrNull { it.id == id }
    }
}

/**
 * The phone's own radio, as on iOS (Radio.swift) and the server: a shuffle
 * bag over "when was it last heard". Every track plays once per round before
 * any comes back; never-heard tracks come first; the same artist isn't played
 * twice in a row. Works offline, from what's saved.
 */
class RadioPicker(context: Context) {
    private val prefs = context.getSharedPreferences("radio", Context.MODE_PRIVATE)
    private val heard = mutableMapOf<Int, Long>()
    private val rounds = mutableMapOf<String, Long>()

    init {
        runCatching {
            JSONObject(prefs.getString("heard", "{}") ?: "{}").let { o -> o.keys().forEach { k -> k.toIntOrNull()?.let { heard[it] = o.getLong(k) } } }
            JSONObject(prefs.getString("rounds", "{}") ?: "{}").let { o -> o.keys().forEach { k -> rounds[k] = o.getLong(k) } }
        }
    }

    fun noteHeard(id: Int, at: Long = System.currentTimeMillis()) {
        if (at > (heard[id] ?: 0L)) { heard[id] = at; save() }
    }

    /** Up to [count] tracks to line up after [recent], drawn from [pool]. */
    fun pick(count: Int, pool: List<Track>, source: RadioSource, recent: List<Track>): List<Track> {
        if (pool.isEmpty() || count <= 0) return emptyList()
        var roundStart = rounds[source.id] ?: 0L
        val taken = recent.takeLast(50).map { it.id }.toMutableSet()
        val recentArtists = recent.takeLast(ARTIST_WINDOW).map { it.artist.lowercase() }.toMutableList()
        val picked = mutableListOf<Track>()
        var newRound = false
        while (picked.size < count) {
            var left = pool.filter { (heard[it.id] ?: 0L) <= roundStart && it.id !in taken }
            if (left.isEmpty()) {
                if (newRound) break
                newRound = true
                roundStart = System.currentTimeMillis()
                rounds[source.id] = roundStart
                val byHeard = pool.filter { it.id !in taken }.sortedBy { heard[it.id] ?: 0L }
                val holdBack = minOf(byHeard.size / 3, ARTIST_WINDOW)
                left = byHeard.dropLast(holdBack)
                if (left.isEmpty()) break
            }
            val fresh = left.filter { it.artist.lowercase() !in recentArtists }
            val choice = weighted(fresh.ifEmpty { left }) ?: break
            picked += choice
            taken += choice.id
            recentArtists += choice.artist.lowercase()
            if (recentArtists.size > ARTIST_WINDOW) recentArtists.removeAt(0)
        }
        save()
        return picked
    }

    /** Never-heard tracks are likelier; among the rest, the longer ago the likelier. */
    private fun weighted(tracks: List<Track>): Track? {
        if (tracks.isEmpty()) return null
        val now = System.currentTimeMillis()
        val w = tracks.map { t -> heard[t.id]?.let { 1 + minOf((now - it) / 86_400_000.0, 60.0) / 20 } ?: 4.0 }
        var r = Random.nextDouble(w.sum())
        for ((i, t) in tracks.withIndex()) { r -= w[i]; if (r < 0) return t }
        return tracks.last()
    }

    private fun save() {
        val h = JSONObject(); heard.forEach { (k, v) -> h.put(k.toString(), v) }
        val r = JSONObject(); rounds.forEach { (k, v) -> r.put(k, v) }
        prefs.edit().putString("heard", h.toString()).putString("rounds", r.toString()).apply()
    }

    companion object {
        const val LOOKAHEAD = 5
        private const val ARTIST_WINDOW = 12
    }
}
