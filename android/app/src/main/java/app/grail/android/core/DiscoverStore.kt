package app.grail.android.core

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/**
 * Discover: a search of the whole catalog (not only the library), and Get —
 * the server finds the best copy of a track or an album and downloads it
 * into the library. Jobs are polled until they settle.
 */
class DiscoverStore(
    private val api: Api,
    private val library: LibraryStore,
    private val connectivity: Connectivity,
    private val scope: CoroutineScope,
) {
    data class Results(
        val query: String = "",
        val tracks: List<CatalogTrack> = emptyList(),
        val albums: List<CatalogAlbum> = emptyList(),
        val artists: List<CatalogArtist> = emptyList(),
        val loading: Boolean = false,
        val error: String? = null,
        /** What was searched for is from a blocked country. */
        val blocked: Boolean = false,
    )

    private val _results = MutableStateFlow(Results())
    val results: StateFlow<Results> = _results.asStateFlow()

    private val _jobs = MutableStateFlow<Map<String, GetJob>>(emptyMap())
    /** Get jobs by item key (CatalogTrack.key / CatalogAlbum.key). */
    val jobs: StateFlow<Map<String, GetJob>> = _jobs.asStateFlow()

    private val _queue = MutableStateFlow<List<DownloadItem>>(emptyList())
    /** The server's download queue. */
    val queue: StateFlow<List<DownloadItem>> = _queue.asStateFlow()

    private val _message = MutableStateFlow<String?>(null)
    val message: StateFlow<String?> = _message.asStateFlow()

    private var searchJob: Job? = null
    private var pollJob: Job? = null

    fun search(q: String) {
        searchJob?.cancel()
        val query = q.trim()
        if (query.length < 2) {
            _results.value = Results(query)
            return
        }
        if (!connectivity.isOnline) {
            _results.value = Results(query, error = tr("Discover needs the server. You're offline."))
            return
        }
        _results.value = _results.value.copy(query = query, loading = true, error = null)
        searchJob = scope.launch {
            delay(350)          // typing: wait for a pause
            run {
                val tracks = async { runCatching { api.catalogTracks(query) } }
                val albums = async { runCatching { api.catalogAlbums(query) } }
                val artists = async { runCatching { api.catalogArtists(query) } }
                val t = tracks.await(); val a = albums.await(); val r = artists.await()
                val err = listOf(t, a, r).firstNotNullOfOrNull { it.exceptionOrNull() }
                err?.let(connectivity::noteMissing)
                _results.value = Results(
                    query,
                    t.getOrNull()?.items.orEmpty().distinctBy { it.key }, a.getOrNull()?.items.orEmpty().distinctBy { it.key },
                    r.getOrNull()?.items.orEmpty().distinctBy { it.name.lowercase() },
                    loading = false,
                    error = if (t.isFailure && a.isFailure && r.isFailure) err?.message ?: tr("Search failed") else null,
                    blocked = listOf(t, a, r).any { it.getOrNull()?.blocked == true },
                )
            }
        }
    }

    /** The track is in the library already (same artist and title). */
    fun inLibrary(t: CatalogTrack): Track? {
        val a = foldName(t.artist)
        val title = foldName(t.title)
        return library.snapshot.value.tracks.firstOrNull {
            foldName(it.title) == title && (foldName(it.artist) == a || foldName(it.albumArtist) == a)
        }
    }

    fun get(t: CatalogTrack) = start(t.key, buildJsonObject {
        put("kind", "track"); put("artist", t.artist); put("title", t.title)
        t.album?.let { put("album", it) }
    }, "${t.artist} — ${t.title}")

    fun get(a: CatalogAlbum) = start(a.key, buildJsonObject {
        put("kind", "album"); put("artist", a.artist); put("album", a.name)
        a.releaseDate?.take(4)?.let { put("year", it) }
    }, "${a.artist} — ${a.name}")

    private fun start(key: String, body: kotlinx.serialization.json.JsonObject, label: String) {
        if (_jobs.value[key]?.isDone == false) return
        _jobs.value += (key to GetJob("", "searching"))
        labels[key] = label
        scope.launch {
            try {
                val job = api.getBest(body)
                _jobs.value += (key to job)
                if (job.isDone) announce(job, label) else poll()
            } catch (e: Exception) {
                connectivity.noteMissing(e)
                _jobs.value -= key
                _message.value = e.message ?: tr("Couldn't ask the server")
            }
        }
    }

    private val labels = mutableMapOf<String, String>()

    private fun poll() {
        if (pollJob?.isActive == true) return
        pollJob = scope.launch {
            while (true) {
                delay(2500)
                val pending = _jobs.value.filter { !it.value.isDone && it.value.id.isNotEmpty() }
                if (pending.isEmpty()) break
                for ((key, job) in pending) {
                    val fresh = runCatching { api.getJob(job.id) }.getOrNull() ?: continue
                    _jobs.value += (key to fresh)
                    if (fresh.isDone) announce(fresh, labels[key] ?: "")
                }
            }
            refreshQueue()
        }
    }

    private fun announce(job: GetJob, label: String) {
        _message.value = job.message ?: when (job.status) {
            "queued" -> tr("Getting {0}", label)
            "already" -> tr("Already in the library")
            "not_found" -> tr("No copy found for {0}", label)
            "blocked" -> tr("Not available")
            else -> tr("Couldn't get {0}", label)
        }
        if (job.status == "queued" || job.status == "already") library.syncInBackground()
    }

    fun refreshQueue() {
        scope.launch { runCatching { api.downloadQueue() }.onSuccess { _queue.value = it } }
    }

    fun clearMessage() {
        _message.value = null
    }
}
