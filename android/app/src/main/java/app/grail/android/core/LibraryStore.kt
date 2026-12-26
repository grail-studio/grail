package app.grail.android.core

import android.content.Context
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import java.io.File

/**
 * The whole library, kept on the phone: browsing and search work offline,
 * and the app shows it at once on launch. Synced from the server whenever
 * it is reachable.
 */
class LibraryStore(context: Context, private val api: Api, private val scope: CoroutineScope) {

    /** An immutable view of the library with the indexes the screens need. */
    class Snapshot(val tracks: List<Track>, val liked: Set<Int>) {
        val byId: Map<Int, Track> = tracks.associateBy { it.id }
        val sorted: List<Track> by lazy { tracks.sortedWith(Track.libraryOrder) }
        val albums: List<Album> by lazy {
            tracks.groupBy { it.albumKey }.map { (key, list) ->
                val ordered = list.sortedWith(Track.albumOrder())
                val first = ordered.first()
                Album(key, first.album.ifEmpty { tr("Unknown album") }, first.displayAlbumArtist, ordered.mapNotNull { it.realYear }.maxOrNull(), ordered)
            }.sortedWith(compareBy({ it.artist.lowercase() }, { it.year ?: 0 }, { it.title.lowercase() }))
        }
        val artists: List<Artist> by lazy {
            tracks.groupBy { it.displayAlbumArtist.lowercase() }.map { (_, list) ->
                Artist(list.first().displayAlbumArtist.ifEmpty { tr("Unknown artist") }, list.sortedWith(Track.libraryOrder))
            }.sortedBy { it.name.lowercase() }
        }
        private val folded: Map<Int, String> by lazy {
            tracks.associate { it.id to foldName("${it.title} ${it.artist} ${it.albumArtist} ${it.album}") }
        }

        fun search(q: String): List<Track> {
            val words = foldName(q).split(' ').filter { it.isNotBlank() }
            if (words.isEmpty()) return sorted
            return sorted.filter { t -> val f = folded[t.id] ?: ""; words.all { f.contains(it) } }
        }

        fun searchAlbums(q: String): List<Album> {
            val words = foldName(q).split(' ').filter { it.isNotBlank() }
            if (words.isEmpty()) return albums
            return albums.filter { a -> val f = foldName("${a.title} ${a.artist}"); words.all { f.contains(it) } }
        }

        fun searchArtists(q: String): List<Artist> {
            val words = foldName(q).split(' ').filter { it.isNotBlank() }
            if (words.isEmpty()) return artists
            return artists.filter { a -> val f = foldName(a.name); words.all { f.contains(it) } }
        }

        fun album(key: String): Album? = albums.firstOrNull { it.id == key }
        fun artist(name: String): Artist? = artists.firstOrNull { it.name.equals(name, ignoreCase = true) }
    }

    @Serializable
    private data class Cache(val tracks: List<Track>, val liked: List<Int>, val syncedAt: Long)

    private val file = File(context.filesDir, "library.json")
    private val _snapshot = MutableStateFlow(Snapshot(emptyList(), emptySet()))
    val snapshot: StateFlow<Snapshot> = _snapshot.asStateFlow()

    private val _syncing = MutableStateFlow(false)
    val syncing: StateFlow<Boolean> = _syncing.asStateFlow()

    private val _loaded = MutableStateFlow(false)
    /** The copy on the phone has been read (it may be empty). */
    val loaded: StateFlow<Boolean> = _loaded.asStateFlow()

    var syncedAt: Long = 0
        private set

    init {
        scope.launch(Dispatchers.IO) {
            runCatching { GrailJson.decodeFromString(Cache.serializer(), file.readText()) }.getOrNull()?.let {
                syncedAt = it.syncedAt
                // A sync may have finished first: it wins.
                if (_snapshot.value.tracks.isEmpty()) _snapshot.value = Snapshot(it.tracks, it.liked.toSet())
            }
            _loaded.value = true
        }
    }

    fun track(id: Int): Track? = _snapshot.value.byId[id]
    fun isLiked(id: Int): Boolean = id in _snapshot.value.liked

    /** Fetch the library from the server. Throws when it can't (the caller decides what to say). */
    suspend fun sync() {
        if (_syncing.value) return
        _syncing.value = true
        try {
            val tracks = api.allSongs()
            val liked = runCatching { api.likedIds() }.getOrElse { _snapshot.value.liked.toList() }
            _snapshot.value = Snapshot(tracks, liked.toSet())
            syncedAt = System.currentTimeMillis()
            persist()
        } finally {
            _syncing.value = false
        }
    }

    /** Admin: delete tracks from the server for good, then drop them here, from the phone and from the queue. Returns a line to show. */
    suspend fun deleteFromServer(doomed: List<Track>): String = try {
        val g = app.grail.android.GrailApp.graph
        val (deleted, errors) = g.api.deleteTracks(doomed.map { it.id })
        g.saves.remove(deleted)
        g.player.dropTracks(deleted.toSet())
        sync()
        val what = tr("{0} tracks", deleted.size)
        if (errors.isEmpty()) tr("Deleted {0}", what) else tr("Deleted {0}; failed: {1}", what, errors.joinToString(", "))
    } catch (e: kotlinx.coroutines.CancellationException) {
        throw e
    } catch (e: ApiException.Http) {
        if (e.code == 403) tr("Only an admin can delete from the server") else tr("Delete failed: {0}", e.message ?: "")
    } catch (e: Exception) {
        tr("Delete failed: {0}", e.message ?: "")
    }

    /** Sync unless it was done within [maxAgeMs]. */
    fun syncIfStale(maxAgeMs: Long) {
        if (System.currentTimeMillis() - syncedAt > maxAgeMs) syncInBackground()
    }

    fun syncInBackground() {
        scope.launch { runCatching { sync() } }
    }

    suspend fun toggleLike(track: Track) {
        val now = api.toggleLike(track.id)
        val cur = _snapshot.value
        _snapshot.value = Snapshot(cur.tracks, if (now) cur.liked + track.id else cur.liked - track.id)
        persist()
    }

    private suspend fun persist() = withContext(Dispatchers.IO) {
        val s = _snapshot.value
        val tmp = File(file.parentFile, "library.json.tmp")
        tmp.writeText(GrailJson.encodeToString(Cache.serializer(), Cache(s.tracks, s.liked.toList(), syncedAt)))
        tmp.renameTo(file)
    }

    fun clear() {
        _snapshot.value = Snapshot(emptyList(), emptySet())
        file.delete()
    }
}
