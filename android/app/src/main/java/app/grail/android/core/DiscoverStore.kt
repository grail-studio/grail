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
            // Artists whose country is still being checked are left out
            // ("checking"): asked again a few seconds later they come in; the
            // last ask shows unchecked Latin ones rather than nothing.
            for (attempt in 0 until 3) {
                val final = attempt == 2
                val tracks = async { runCatching { api.catalogTracks(query, final = final) } }
                val albums = async { runCatching { api.catalogAlbums(query, final = final) } }
                val artists = async { runCatching { api.catalogArtists(query, final = final) } }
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
                if (listOf(t, a, r).none { it.getOrNull()?.checking == true }) break
                delay(3000)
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
    private val misses = mutableMapOf<String, Int>()

    private fun poll() {
        if (pollJob?.isActive == true) return
        pollJob = scope.launch {
            while (true) {
                delay(2500)
                val pending = _jobs.value.filter { !it.value.isDone && it.value.id.isNotEmpty() }
                if (pending.isEmpty()) break
                for ((key, job) in pending) {
                    val fresh = runCatching { api.getJob(job.id) }.getOrNull()
                    if (fresh == null) {
                        // Gone from the server (restarted, expired) or offline: stop
                        // asking after a while instead of every 2.5 s forever.
                        val n = (misses[key] ?: 0) + 1
                        misses[key] = n
                        if (n >= 8) { _jobs.value -= key; misses.remove(key) }
                        continue
                    }
                    misses.remove(key)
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
        scope.launch { reloadQueue() }
    }

    private suspend fun reloadQueue() {
        runCatching { api.downloadQueue() }.onSuccess { _queue.value = it }
    }

    // ── Choose a copy ─────────────────────────────────────────────────────

    /** A search for copies of one track or album; it runs on even when its sheet closes. */
    data class CopySearch(
        val key: String,
        val title: String,
        val artist: String,
        val track: CatalogTrack? = null,
        val album: CatalogAlbum? = null,
        val results: List<SourceResult>? = null,
        val copies: List<AlbumCopy>? = null,
        val failed: String? = null,
    ) {
        val running: Boolean get() = results == null && copies == null && failed == null
        val found: Int get() = results?.size ?: copies?.size ?: 0
    }

    // ── Home: the feed and new releases ───────────────────────────────────

    private val _feed = MutableStateFlow<List<FeedSection>>(emptyList())
    val feed: StateFlow<List<FeedSection>> = _feed.asStateFlow()
    private val _releases = MutableStateFlow<List<CatalogAlbum>>(emptyList())
    val releases: StateFlow<List<CatalogAlbum>> = _releases.asStateFlow()
    private var homeLoadedAt = 0L

    /** At most every 10 minutes (the server works hard on it). */
    fun loadHome(force: Boolean = false) {
        if (!connectivity.isOnline) return
        val now = System.currentTimeMillis()
        if (!force && now - homeLoadedAt < 10 * 60_000) return
        homeLoadedAt = now
        scope.launch { runCatching { api.discoverHome(force) }.onSuccess { _feed.value = it } }
        scope.launch { runCatching { api.newReleases() }.onSuccess { _releases.value = it.distinctBy { a -> a.key } } }
    }

    /** The catalog album whose page is open. */
    var shownAlbum: CatalogAlbum? = null

    /** The copy picker to show (any screen can open it; MainActivity shows it). */
    val pickTrack = MutableStateFlow<CatalogTrack?>(null)
    val pickAlbum = MutableStateFlow<CatalogAlbum?>(null)

    private val _searches = MutableStateFlow<Map<String, CopySearch>>(emptyMap())
    val searches: StateFlow<Map<String, CopySearch>> = _searches.asStateFlow()

    fun searchCopies(t: CatalogTrack, again: Boolean = false) {
        val key = "c" + t.key
        val old = _searches.value[key]
        if (old != null && !again && old.failed == null) return
        _searches.value += (key to CopySearch(key, t.title, t.artist, track = t))
        scope.launch {
            val r = runCatching { api.sourceResults(t.artist, t.title, t.album) }
            _searches.value[key] ?: return@launch          // forgotten meanwhile
            _searches.value += (key to CopySearch(key, t.title, t.artist, track = t, results = r.getOrNull(),
                failed = r.exceptionOrNull()?.let { it.message ?: tr("Search failed") }))
        }
    }

    fun searchCopies(a: CatalogAlbum, again: Boolean = false) {
        val key = "c" + a.key
        val old = _searches.value[key]
        if (old != null && !again && old.failed == null) return
        _searches.value += (key to CopySearch(key, a.name, a.artist, album = a))
        scope.launch {
            val r = runCatching { api.albumCopies(a.artist, a.name) }
            _searches.value[key] ?: return@launch
            _searches.value += (key to CopySearch(key, a.name, a.artist, album = a, copies = r.getOrNull(),
                failed = r.exceptionOrNull()?.let { it.message ?: tr("Search failed") }))
        }
    }

    /** A copy was picked: the search has done its job. */
    fun forget(key: String) {
        _searches.value -= key
    }

    suspend fun take(search: CopySearch, r: SourceResult) {
        _message.value = api.download(r)
        forget(search.key); reloadQueue(); watchQueue()
    }

    suspend fun take(search: CopySearch, c: AlbumCopy) {
        val a = search.album ?: return
        _message.value = api.download(c, a.artist, a.name, a.releaseDate?.take(4))
        forget(search.key); reloadQueue(); watchQueue()
    }

    // ── Downloads screen ──────────────────────────────────────────────────

    /** Stop downloads that haven't finished (a person who never sends). */
    fun cancel(items: List<DownloadItem>, then: (() -> Unit)? = null) {
        scope.launch {
            for (id in items.map { it.id }.toSet()) runCatching { api.cancelDownload(id) }
            reloadQueue()
            then?.invoke()
        }
    }

    /** A failed download, once more (the next copy found for it). */
    fun retry(item: DownloadItem) {
        scope.launch {
            runCatching { api.retryDownload(item.id) }.onFailure { _message.value = it.message }
            reloadQueue(); watchQueue()
        }
    }

    fun remove(item: DownloadItem) {
        _queue.value = _queue.value.filter { it.id != item.id }
        scope.launch { runCatching { api.removeDownload(item.id) } }
    }

    /** Take finished and failed downloads off the list (the music stays). */
    fun clearFinished() {
        _queue.value = _queue.value.filter { it.isActive }
        _searches.value = _searches.value.filter { it.value.running }
        scope.launch { runCatching { api.clearFinishedDownloads() }; reloadQueue() }
    }

    /** A waiting download from another person: stop it, then ask the others. */
    fun switchCopy(item: DownloadItem) = cancel(listOf(item)) { elsewhere(item) }

    /** A failed download from another person: the server searches again, skipping those who failed. */
    fun elsewhere(item: DownloadItem) {
        val key = "d|${item.id}"
        if (!item.isSoulseek || !connectivity.isOnline || _jobs.value[key]?.isDone == false) return
        labels[key] = item.title ?: "—"
        _jobs.value += (key to GetJob("", "searching"))
        scope.launch {
            try {
                val job = api.downloadElsewhere(item.id)
                _jobs.value += (key to job)
                _message.value = tr("Asking other people for “{0}”…", item.title ?: "…")
                if (job.isDone) announce(job, labels[key] ?: "") else poll()
            } catch (e: Exception) {
                _jobs.value -= key
                _message.value = e.message ?: tr("Couldn't ask the server")
            }
        }
    }

    fun isLookingElsewhere(item: DownloadItem): Boolean = _jobs.value["d|${item.id}"]?.isDone == false

    /** Searches still running, with what they are for. */
    fun runningSearches(): List<Pair<String, GetJob>> =
        _jobs.value.filter { !it.value.isDone && !it.key.startsWith("d|") }.map { (labels[it.key] ?: "—") to it.value }

    private var queueWatch: Job? = null

    /** While the Downloads screen shows active downloads, look every few seconds. */
    fun watchQueue() {
        if (queueWatch?.isActive == true) return
        queueWatch = scope.launch {
            while (connectivity.isOnline) {
                reloadQueue()
                if (_queue.value.none { it.isActive } && _jobs.value.values.all { it.isDone }) break
                delay(3000)
            }
        }
    }

    fun clearMessage() {
        _message.value = null
    }
}
