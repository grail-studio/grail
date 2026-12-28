package app.grail.android.core

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.serialization.KSerializer
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.builtins.serializer
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import okhttp3.Call
import okhttp3.Callback
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import java.io.IOException
import java.net.URLEncoder
import java.util.UUID
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resumeWithException

sealed class ApiException(message: String) : IOException(message) {
    object NotConfigured : ApiException("") { override val message get() = tr("Server address is not set") }
    object NotSignedIn : ApiException("") { override val message get() = tr("Not signed in") }
    object WrongCredentials : ApiException("") { override val message get() = tr("Wrong username or password") }
    /** The server answered, but it has no such endpoint: it is older than the app. */
    class MissingEndpoint(path: String) : ApiException(tr("Your server doesn't have this yet ({0}). Update your server.", path))
    class Http(val code: Int, message: String) : ApiException(message)
    /** Not an answer from Grail at all (a login page of a proxy in front, a captive portal). */
    object NotGrail : ApiException("") { override val message get() = tr("That address doesn't answer like a Grail server") }
}

val GrailJson = Json {
    ignoreUnknownKeys = true
    coerceInputValues = true
    isLenient = true
    explicitNulls = false
}

/**
 * The Flask API. Every request has a short timeout: without the VPN (or off
 * the home network) the server is simply unreachable, and the app must find
 * that out fast instead of hanging — it then works on what is saved.
 */
class Api(private val settings: Settings, val cookies: PersistentCookieJar) {

    /** Shared by the API, the player (streams, covers) and downloads. */
    val http: OkHttpClient = OkHttpClient.Builder()
        .cookieJar(cookies)
        .connectTimeout(6, TimeUnit.SECONDS)
        .readTimeout(30, TimeUnit.SECONDS)
        .callTimeout(0, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .build()

    /** For the player's live state (SSE): idles up to 25 s between keepalives. */
    val streamHttp: OkHttpClient = http.newBuilder()
        .readTimeout(60, TimeUnit.SECONDS)
        .build()

    val base: HttpUrl? get() = settings.serverUrl?.toHttpUrlOrNull()

    fun url(path: String): HttpUrl {
        val b = base ?: throw ApiException.NotConfigured
        return b.resolve(path.removePrefix("/").let { joinPath(b, it) }) ?: throw ApiException.NotConfigured
    }

    /** Keep a server living under a sub-path (https://host/grail) working. */
    private fun joinPath(b: HttpUrl, rel: String): String {
        val prefix = b.encodedPath.trimEnd('/')
        return "$prefix/$rel"
    }

    /** A negative id is a track still downloading: it streams as it comes. */
    fun streamUrl(id: Int): String = url(if (id < 0) "/api/queue/${-id}/listen" else "/api/stream/$id").toString()
    fun coverUrl(t: Track): String? = runCatching { url(t.coverPath ?: "/api/cover/${t.id}").toString() }.getOrNull()

    // ── Plumbing ────────────────────────────────────────────────────────────

    suspend fun raw(
        path: String,
        method: String = "GET",
        body: JsonElement? = null,
        timeoutSec: Long = 10,
    ): String = withContext(Dispatchers.IO) {
        val req = Request.Builder()
            .url(url(path))
            .header("Accept", "application/json")
            .header("X-Grail-Lang", I18n.lang)
            .method(method, body?.toString()?.toRequestBody(JSON) ?: if (method == "GET") null else "{}".toRequestBody(JSON))
            .build()
        val call = http.newBuilder().callTimeout(timeoutSec, TimeUnit.SECONDS).build().newCall(req)
        call.await().use { resp ->
            val text = resp.body?.string().orEmpty()
            when {
                resp.code == 401 -> throw ApiException.NotSignedIn
                resp.code == 404 && !looksLikeJson(text) -> throw ApiException.MissingEndpoint(path.substringBefore('?'))
                !resp.isSuccessful -> throw ApiException.Http(resp.code, errorMessage(text) ?: tr("Server error {0}", resp.code))
            }
            if (!looksLikeJson(text)) throw ApiException.NotGrail
            text
        }
    }

    suspend fun json(path: String, method: String = "GET", body: JsonElement? = null, timeoutSec: Long = 10): JsonElement {
        val text = raw(path, method, body, timeoutSec)
        return withContext(Dispatchers.Default) { GrailJson.parseToJsonElement(text) }
    }

    suspend fun <T> get(path: String, serializer: KSerializer<T>, timeoutSec: Long = 10): T {
        val text = raw(path, timeoutSec = timeoutSec)
        return withContext(Dispatchers.Default) { GrailJson.decodeFromString(serializer, text) }
    }

    private fun looksLikeJson(text: String): Boolean {
        val t = text.trimStart()
        return t.startsWith("{") || t.startsWith("[")
    }

    private fun errorMessage(text: String): String? = runCatching {
        (GrailJson.parseToJsonElement(text).jsonObject["error"] as? JsonPrimitive)?.content
    }.getOrNull()

    /** Library tracks, one by one: a track that doesn't decode is skipped, not the page. */
    fun decodeTracks(el: JsonElement): List<Track> =
        (el as? JsonArray)?.mapNotNull(::decodeTrack) ?: emptyList()

    fun decodeTrack(el: JsonElement): Track? = runCatching { GrailJson.decodeFromJsonElement(Track.serializer(), el) }.getOrNull()

    // ── Reachability & account ─────────────────────────────────────────────

    sealed interface Probe {
        object Unreachable : Probe
        object SignedOut : Probe
        data class SignedIn(val user: User) : Probe
    }

    /**
     * One quick request that answers "is the server there?" and "am I signed
     * in?". Anything that isn't a clean answer counts as unreachable.
     */
    suspend fun probe(): Probe = try {
        Probe.SignedIn(GrailJson.decodeFromString(User.serializer(), raw("/api/auth/me", timeoutSec = 4)))
    } catch (e: ApiException.NotSignedIn) {
        Probe.SignedOut
    } catch (e: Exception) {
        Probe.Unreachable
    }

    /** /api/health: there on every server that speaks protocol v2. */
    suspend fun health(timeoutSec: Long = 4): Boolean = runCatching {
        json("/api/health", timeoutSec = timeoutSec).jsonObject["ok"] != null
    }.getOrDefault(false)

    /** Null when the server is older than /api/server/info. */
    suspend fun serverInfo(): ServerInfo? = try {
        ServerInfo.parse(json("/api/server/info", timeoutSec = 5).jsonObject)
    } catch (e: ApiException.MissingEndpoint) {
        null
    }

    suspend fun login(username: String, password: String): User = try {
        GrailJson.decodeFromString(
            User.serializer(),
            raw("/api/auth/login", "POST", buildJsonObject { put("username", username); put("password", password) }),
        )
    } catch (e: ApiException.NotSignedIn) {
        throw ApiException.WrongCredentials
    }

    suspend fun logout() {
        runCatching { raw("/api/auth/logout", "POST", timeoutSec = 3) }
        cookies.clear()
    }

    // ── Library ─────────────────────────────────────────────────────────────

    suspend fun allSongs(): List<Track> {
        val all = mutableListOf<Track>()
        val page = 500
        var offset = 0
        while (true) {
            val arr = json("/api/beets/songs/all?count=$page&offset=$offset", timeoutSec = 40)
            val size = (arr as? JsonArray)?.size ?: 0
            all += decodeTracks(arr)
            if (size < page) break
            offset += page
        }
        // Pages are fetched by offset: an import between two pages (or rows
        // that sort alike) can bring the same track twice.
        return all.distinctBy { it.id }
    }

    /** Everything known about one library track (Track info). */
    suspend fun trackInfo(id: Int): JsonObject = json("/api/library/songs/$id/info", timeoutSec = 15) as? JsonObject ?: JsonObject(emptyMap())

    /** Library tracks like this one, best first. */
    suspend fun similarTracks(id: Int): List<Track> = decodeTracks(json("/api/library/songs/$id/similar?limit=40", timeoutSec = 40))

    suspend fun likedIds(): List<Int> = get("/api/library/liked/ids", ListSerializer(Int.serializer()))

    suspend fun toggleLike(id: Int): Boolean =
        json("/api/library/liked/$id/toggle", "POST").jsonObject["liked"]?.jsonPrimitive?.content == "true"

    // ── Playlists ───────────────────────────────────────────────────────────

    suspend fun playlists(): List<PlaylistSummary> = get("/api/library/playlists", ListSerializer(PlaylistSummary.serializer()))

    /** In playlist order; tracks gone from the library are already left out. */
    suspend fun playlistTracks(id: Int): List<Track> = decodeTracks(json("/api/library/playlist/$id/songs", timeoutSec = 20))

    suspend fun createPlaylist(name: String): Int =
        json("/api/library/playlists", "POST", buildJsonObject { put("name", name) }).jsonObject["id"]!!.jsonPrimitive.int

    suspend fun renamePlaylist(id: Int, name: String) {
        raw("/api/library/playlists/$id", "PUT", buildJsonObject { put("name", name) })
    }

    suspend fun deletePlaylist(id: Int) {
        raw("/api/library/playlists/$id", "DELETE")
    }

    suspend fun addToPlaylist(id: Int, trackIds: List<Int>) {
        raw("/api/library/playlists/$id/tracks", "POST", buildJsonObject { put("song_ids", ints(trackIds)) })
    }

    suspend fun removeFromPlaylist(id: Int, trackId: Int) {
        raw("/api/library/playlists/$id/tracks/$trackId", "DELETE")
    }

    suspend fun reorderPlaylist(id: Int, trackIds: List<Int>) {
        raw("/api/library/playlists/$id/order", "PUT", buildJsonObject { put("beets_ids", ints(trackIds)) })
    }

    // ── Player (protocol v2) ───────────────────────────────────────────────

    /**
     * One command to this person's player. Every command carries this
     * phone's id and a fresh cmd_id, so a retry is never applied twice (V4).
     */
    suspend fun playerCommand(cmd: String, args: Map<String, JsonElement> = emptyMap(), room: String = "me"): PlayerSnapshot {
        val body = JsonObject(
            args + mapOf(
                "cmd" to JsonPrimitive(cmd),
                "room" to JsonPrimitive(room),
                "cmd_id" to JsonPrimitive(UUID.randomUUID().toString()),
            ) + (if (room == "me") mapOf("device_id" to JsonPrimitive(settings.deviceId)) else emptyMap()),
        )
        val state = json("/api/player/command", "POST", body).jsonObject["state"] ?: JsonNull
        return PlayerSnapshot.parse(state, ::decodeTrack)
    }

    /** This phone in the server's eyes. */
    val deviceId: String get() = settings.deviceId

    /** "This phone is here": answers whether the server has the music on it. */
    /** The heartbeat's answer. rev/changed only for the device playing the music. */
    data class Beat(val active: Boolean, val rev: Long?, val changed: Boolean, val jamGuests: Boolean, val free: Boolean = false)

    suspend fun heartbeat(position: Double?, rev: Long? = null): Beat {
        val body = kotlinx.serialization.json.buildJsonObject {
            put("device_id", JsonPrimitive(settings.deviceId))
            put("device_name", JsonPrimitive(android.os.Build.MODEL ?: "Android"))
            put("device_info", kotlinx.serialization.json.buildJsonObject {
                put("kind", JsonPrimitive("phone")); put("app", JsonPrimitive("Grail Android"))
            })
            if (position != null) put("position_sec", JsonPrimitive(position))
            if (rev != null) put("rev", JsonPrimitive(rev))
        }
        val o = json("/api/player/heartbeat", "POST", body, timeoutSec = 6) as? JsonObject
        fun flag(k: String) = (o?.get(k) as? JsonPrimitive)?.content == "true"
        val guests = ((o?.get("jam") as? JsonObject)?.get("guests") as? kotlinx.serialization.json.JsonArray).orEmpty()
        return Beat(
            active = flag("active"),
            rev = (o?.get("rev") as? JsonPrimitive)?.content?.toLongOrNull(),
            changed = flag("changed"),
            free = flag("free"),
            jamGuests = guests.any { ((it as? JsonObject)?.get("status") as? JsonPrimitive)?.content == "joined" },
        )
    }

    suspend fun playerState(room: String = "me"): PlayerSnapshot =
        PlayerSnapshot.parse(json("/api/player/state?room=$room", timeoutSec = 5), ::decodeTrack)

    /** In a jam (room "u:<host>") the host's speakers are in the list too. */
    suspend fun speakers(room: String = "me"): List<Speaker> =
        get("/api/player/shared?room=${query(room)}", ListSerializer(Speaker.serializer()), 5)

    suspend fun devices(): List<PlayerDevice> = get("/api/player/devices", ListSerializer(PlayerDevice.serializer()), 5)

    /** "Play here" on a speaker. Someone else listening on it: refused (423) unless [take]. */
    suspend fun speakerPlayHere(id: String, take: Boolean = false, room: String = "me"): PlayerSnapshot {
        val body = buildJsonObject { put("room", room); put("take", take) }
        val state = json("/api/player/speakers/${pathPart(id)}/play", "POST", body).jsonObject["state"] ?: JsonNull
        return PlayerSnapshot.parse(state, ::decodeTrack)
    }

    // ── Jam ─────────────────────────────────────────────────────────────────

    suspend fun jamState(): JamState = get("/api/jam", JamState.serializer(), 8)
    private suspend fun jamPost(path: String, body: JsonObject): JamState =
        GrailJson.decodeFromString(JamState.serializer(), raw(path, "POST", body))
    suspend fun jamInvite(userId: Int) = jamPost("/api/jam/invite", buildJsonObject { put("user_id", userId) })
    suspend fun jamRespond(hostId: Int, accept: Boolean) =
        jamPost("/api/jam/respond", buildJsonObject { put("host_id", hostId); put("accept", accept) })
    /** A guest leaving ([hostId]), or the host removing a guest or an invitation ([userId]). */
    suspend fun jamLeave(hostId: Int? = null, userId: Int? = null) = jamPost("/api/jam/leave", buildJsonObject {
        hostId?.let { put("host_id", it) }; userId?.let { put("user_id", it) }
    })
    suspend fun jamEnd() = jamPost("/api/jam/end", buildJsonObject {})
    suspend fun jamHandOver(userId: Int) = jamPost("/api/jam/hand_over", buildJsonObject { put("user_id", userId) })
    suspend fun jamJoin(speakerId: String) = jamPost("/api/jam/join", buildJsonObject { put("speaker_id", speakerId) })
    suspend fun jamSettings(guestsCanPick: Boolean) =
        jamPost("/api/jam/settings", buildJsonObject { put("guests_can_pick", guestsCanPick) })

    /** V8: listens made on the phone. Answers the ids the server now has. */
    suspend fun syncPlays(plays: List<JsonObject>): List<String> {
        val answer = json("/api/sync", "POST", buildJsonObject { put("plays", JsonArray(plays)) }, timeoutSec = 30)
        return answer.jsonObject["accepted"]?.jsonArray?.map { it.jsonPrimitive.content } ?: emptyList()
    }

    // ── Hum a song ──────────────────────────────────────────────────────────

    class HumAnswer(val id: String, val tracks: List<Int>)

    /** A recording of someone humming: the library tracks with that tune, best first. */
    suspend fun hum(recording: ByteArray): HumAnswer = withContext(Dispatchers.IO) {
        val req = Request.Builder()
            .url(url("/api/hum"))
            .header("Accept", "application/json")
            .header("X-Grail-Lang", I18n.lang)
            .post(recording.toRequestBody("audio/mp4".toMediaType()))
            .build()
        val call = http.newBuilder().callTimeout(60, TimeUnit.SECONDS).build().newCall(req)
        val text = call.await().use { resp ->
            val t = resp.body?.string().orEmpty()
            when {
                resp.code == 401 -> throw ApiException.NotSignedIn
                !resp.isSuccessful -> throw ApiException.Http(resp.code, errorMessage(t) ?: tr("Server error {0}", resp.code))
            }
            t
        }
        val o = GrailJson.parseToJsonElement(text).jsonObject
        HumAnswer(
            o["id"]?.jsonPrimitive?.content.orEmpty(),
            o["tracks"]?.jsonArray?.mapNotNull { it.jsonObject["id"]?.jsonPrimitive?.content?.toIntOrNull() } ?: emptyList(),
        )
    }

    /** The track taken from a hum's answer: the server learns from it. */
    suspend fun humPicked(queryId: String, trackId: Int) {
        json("/api/hum/$queryId/picked", "POST", buildJsonObject { put("track_id", trackId) })
    }

    // ── Discover & Get ──────────────────────────────────────────────────────

    suspend fun moods(): List<MoodPlaylist> = get("/api/moods", MoodsAnswer.serializer(), 20).moods

    suspend fun catalogTracks(q: String, limit: Int = 40, final: Boolean = false): CatalogPage<CatalogTrack> =
        get("/api/search/catalog?type=tracks&limit=$limit&q=${query(q)}" + (if (final) "&final=1" else ""), CatalogPage.serializer(CatalogTrack.serializer()), 20)

    suspend fun catalogAlbums(q: String, limit: Int = 40, final: Boolean = false): CatalogPage<CatalogAlbum> =
        get("/api/search/catalog?type=albums&limit=$limit&q=${query(q)}" + (if (final) "&final=1" else ""), CatalogPage.serializer(CatalogAlbum.serializer()), 20)

    suspend fun catalogArtists(q: String, limit: Int = 30, final: Boolean = false): CatalogPage<CatalogArtist> =
        get("/api/search/catalog?type=artists&limit=$limit&q=${query(q)}" + (if (final) "&final=1" else ""), CatalogPage.serializer(CatalogArtist.serializer()), 20)

    /** Start a one-tap download on the server; the answer is a job to poll. */
    suspend fun getBest(body: JsonObject): GetJob =
        GrailJson.decodeFromString(GetJob.serializer(), raw("/api/get", "POST", body, timeoutSec = 15))

    suspend fun getJob(id: String): GetJob = get("/api/get/${pathPart(id)}", GetJob.serializer(), 5)

    suspend fun downloadQueue(): List<DownloadItem> = get("/api/queue", ListSerializer(DownloadItem.serializer()))

    /** Every copy Soulseek and YouTube have of a track, best first (/api/search). Slow: up to a minute. */
    suspend fun sourceResults(artist: String, title: String, album: String?): List<SourceResult> {
        var path = "/api/search?track=${query(title)}&artist=${query(artist)}&sources=soulseek&sources=youtube"
        if (!album.isNullOrEmpty()) path += "&album=${query(album)}"
        val arr = json(path, timeoutSec = 110) as? JsonArray ?: return emptyList()
        return arr.mapNotNull { (it as? JsonObject)?.let(::SourceResult) }
    }

    /** Download one picked copy; answers a short note to show. */
    suspend fun download(r: SourceResult): String {
        val a = json("/api/download", "POST", r.raw, timeoutSec = 15) as? JsonObject
        if ((a?.get("status") as? JsonPrimitive)?.content == "already_in_library") return tr("Already in the library")
        return tr("Downloading {0} from {1}", r.format, if (r.source == "soulseek") r.peer ?: "Soulseek" else "YouTube")
    }

    /** Copies of an album on Soulseek (people's folders), closest to the tracklist first. */
    suspend fun albumCopies(artist: String, album: String): List<AlbumCopy> {
        val arr = json("/api/search/album?artist=${query(artist)}&album=${query(album)}", timeoutSec = 110) as? JsonArray
            ?: return emptyList()
        return arr.mapNotNull { (it as? JsonObject)?.let(::AlbumCopy) }
    }

    suspend fun download(c: AlbumCopy, artist: String, album: String, year: String?): String {
        val body = buildJsonObject {
            put("username", c.username); put("files", c.files); put("artist", artist); put("album", album)
            year?.let { put("year", it) }
        }
        val a = json("/api/download/album", "POST", body, timeoutSec = 20) as? JsonObject
        val n = (a?.get("enqueued") as? JsonPrimitive)?.content?.toIntOrNull() ?: 0
        val skipped = (a?.get("skipped") as? JsonArray)?.size ?: 0
        if (n == 0) return tr("Already in the library")
        return tr("Downloading {0} tracks from {1}", n, c.username) + if (skipped > 0) tr(" ({0} already here)", skipped) else ""
    }

    suspend fun cancelDownload(id: Int) { raw("/api/download/$id/cancel", "POST") }
    suspend fun retryDownload(id: Int) { raw("/api/downloads/$id/retry", "POST") }
    suspend fun removeDownload(id: Int) { raw("/api/downloads/$id", "DELETE") }
    suspend fun clearFinishedDownloads() { raw("/api/queue/clear_done", "POST") }
    /** A failed or cancelled download: the server asks other people for it. */
    suspend fun downloadElsewhere(id: Int): GetJob =
        GrailJson.decodeFromString(GetJob.serializer(), raw("/api/downloads/$id/elsewhere", "POST"))

    /** 30-second preview from the catalog; null when there is none. */
    suspend fun discoverHome(refresh: Boolean = false): List<FeedSection> {
        val o = json("/api/discover/home?scope=me" + if (refresh) "&refresh=1" else "", timeoutSec = 60) as? JsonObject ?: return emptyList()
        return (o["sections"] as? JsonArray).orEmpty().mapNotNull { el ->
            val s = el as? JsonObject ?: return@mapNotNull null
            fun str(k: String) = (s[k] as? JsonPrimitive)?.takeIf { it.isString }?.content
            val kind = str("kind") ?: "tracks"
            val items = s["items"] as? JsonArray ?: JsonArray(emptyList())
            FeedSection(
                id = str("id") ?: return@mapNotNull null, kind = kind, title = str("title") ?: "", subtitle = str("subtitle"),
                tracks = if (kind == "tracks") items.mapNotNull { runCatching { GrailJson.decodeFromJsonElement(CatalogTrack.serializer(), it) }.getOrNull() } else emptyList(),
                artists = if (kind == "artists") items.mapNotNull { runCatching { GrailJson.decodeFromJsonElement(CatalogArtist.serializer(), it) }.getOrNull() } else emptyList(),
                library = if (kind == "library") items.mapNotNull { ((it as? JsonObject)?.get("id") as? JsonPrimitive)?.content?.toIntOrNull() } else emptyList(),
            )
        }
    }

    suspend fun newReleases(): List<CatalogAlbum> =
        get("/api/discover/releases?scope=me", CatalogPage.serializer(CatalogAlbum.serializer()), 120).items

    suspend fun artistPage(name: String): ArtistPage {
        val p = get("/api/artist/${pathPart(name)}", ArtistPage.serializer(), 25)
        return p.copy(topAlbums = p.topAlbums.map { if (it.artist.isEmpty()) it.copy(artist = p.info.name.ifEmpty { name }) else it })
    }

    suspend fun artistAlbums(name: String): List<CatalogAlbum> =
        get("/api/artist/${pathPart(name)}/albums?limit=100", CatalogPage.serializer(CatalogAlbum.serializer()), 25).items
            .map { if (it.artist.isEmpty()) it.copy(artist = name) else it }

    suspend fun catalogAlbum(a: CatalogAlbum): CatalogAlbumDetail = get(
        a.deezerId?.let { "/api/album/tracks?dz=$it" } ?: "/api/album/tracks?artist=${query(a.artist)}&album=${query(a.name)}",
        CatalogAlbumDetail.serializer(), 20,
    )

    suspend fun previewUrl(artist: String, title: String): String? =
        (json("/api/preview?artist=${query(artist)}&title=${query(title)}", timeoutSec = 12)
            .jsonObject["preview_url"] as? JsonPrimitive)?.takeIf { it.isString }?.content

    // ── Helpers ─────────────────────────────────────────────────────────────

    private fun ints(ids: List<Int>) = JsonArray(ids.map { JsonPrimitive(it) })

    fun query(s: String): String = URLEncoder.encode(s, "UTF-8")
    private fun pathPart(s: String): String = URLEncoder.encode(s, "UTF-8").replace("+", "%20")

    companion object {
        private val JSON = "application/json".toMediaType()

        /** Retry a request that dies with the connection (phone locked, network change). */
        suspend fun <T> patiently(times: Int = 3, work: suspend () -> T): T {
            var attempt = 0
            while (true) {
                try {
                    return work()
                } catch (e: ApiException) {
                    throw e
                } catch (e: IOException) {
                    if (++attempt > times) throw e
                    delay(attempt * 3000L)
                }
            }
        }
    }
}

/** OkHttp call as a cancellable suspend function. */
suspend fun Call.await(): Response = suspendCancellableCoroutine { cont ->
    enqueue(object : Callback {
        override fun onResponse(call: Call, response: Response) {
            cont.resume(response) { _ -> response.close() }
        }

        override fun onFailure(call: Call, e: IOException) {
            if (!cont.isCancelled) cont.resumeWithException(e)
        }
    })
    cont.invokeOnCancellation { runCatching { cancel() } }
}
