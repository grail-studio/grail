package app.grail.android.core

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.withContext
import kotlinx.serialization.builtins.ListSerializer
import java.io.File

/**
 * This person's playlists, kept on the phone so they open offline (their
 * tracks play from what is saved). Changes go to the server first: offline,
 * editing is refused rather than queued.
 */
class PlaylistStore(context: Context, private val api: Api) {
    private val file = File(context.filesDir, "playlists.json")
    private val _playlists = MutableStateFlow(
        runCatching { GrailJson.decodeFromString(ListSerializer(Playlist.serializer()), file.readText()) }.getOrElse { emptyList() },
    )
    val playlists: StateFlow<List<Playlist>> = _playlists.asStateFlow()

    fun playlist(id: Int): Playlist? = _playlists.value.firstOrNull { it.id == id }

    suspend fun sync() {
        val summaries = api.playlists()
        val fresh = summaries.map { s -> Playlist(s.id, s.name, api.playlistTracks(s.id).map { it.id }) }
        set(fresh)
    }

    suspend fun refresh(id: Int) {
        val ids = api.playlistTracks(id).map { it.id }
        set(_playlists.value.map { if (it.id == id) it.copy(trackIds = ids) else it })
    }

    suspend fun create(name: String): Int {
        val id = api.createPlaylist(name)
        set(_playlists.value + Playlist(id, name))
        return id
    }

    suspend fun rename(id: Int, name: String) {
        api.renamePlaylist(id, name)
        set(_playlists.value.map { if (it.id == id) it.copy(name = name) else it })
    }

    suspend fun delete(id: Int) {
        api.deletePlaylist(id)
        set(_playlists.value.filterNot { it.id == id })
    }

    suspend fun add(trackIds: List<Int>, to: Int) {
        api.addToPlaylist(to, trackIds)
        set(_playlists.value.map { p -> if (p.id == to) p.copy(trackIds = p.trackIds + trackIds.filterNot { it in p.trackIds }) else p })
        runCatching { refresh(to) }
    }

    suspend fun remove(trackId: Int, from: Int) {
        api.removeFromPlaylist(from, trackId)
        set(_playlists.value.map { p -> if (p.id == from) p.copy(trackIds = p.trackIds - trackId) else p })
    }

    suspend fun move(id: Int, fromIndex: Int, toIndex: Int) {
        val p = playlist(id) ?: return
        val ids = p.trackIds.toMutableList()
        if (fromIndex !in ids.indices || toIndex !in ids.indices) return
        ids.add(toIndex, ids.removeAt(fromIndex))
        api.reorderPlaylist(id, ids)
        set(_playlists.value.map { if (it.id == id) it.copy(trackIds = ids) else it })
    }

    fun clear() {
        _playlists.value = emptyList()
        file.delete()
    }

    private suspend fun set(list: List<Playlist>) {
        val sorted = list.sortedBy { it.name.lowercase() }
        _playlists.value = sorted
        withContext(Dispatchers.IO) {
            file.writeText(GrailJson.encodeToString(ListSerializer(Playlist.serializer()), sorted))
        }
    }
}
