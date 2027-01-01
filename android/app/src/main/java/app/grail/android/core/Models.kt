package app.grail.android.core

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.util.Locale

/**
 * One library track, as /api/beets/songs/all returns it
 * (beets_library._item_to_dict). Decoded leniently, one element at a time
 * (see [Api.decodeTracks]): an odd track is left out, never the whole library.
 */
@Serializable
data class Track(
    val id: Int,
    val title: String = "",
    val artist: String = "",
    @SerialName("albumartist") val albumArtist: String = "",
    val album: String = "",
    val year: Int? = null,
    @SerialName("track") val trackNumber: Int? = null,
    val disc: Int? = null,
    val duration: Double = 0.0,
    val format: String = "",
    val path: String = "",
    @SerialName("cover_url") val coverPath: String? = null,
    val added: Double? = null,
    /** By an artist from a blocked country: shown with a sign, never played. */
    val blocked: Boolean = false,
    /** Loudness levelling (server loudness.py): dB to add to sound as loud as the rest, and the peak (linear). */
    @SerialName("gain_db") val gainDb: Double? = null,
    val peak: Double? = null,
) {
    /** The player's level for this track: a loud master turned down so tracks sound alike (never up past 1). */
    val levelVolume: Float get() {
        val g = gainDb ?: return 1f
        var f = Math.pow(10.0, g / 20)
        peak?.takeIf { it > 0 }?.let { f = minOf(f, 1 / it) }
        return f.coerceIn(0.05, 1.0).toFloat()
    }
    val displayTitle: String get() = title.ifEmpty { path.substringAfterLast('/') }
    val displayAlbumArtist: String get() = albumArtist.ifEmpty { artist }
    val albumKey: String get() = "${displayAlbumArtist.lowercase()}\u001F${album.lowercase()}"
    /** beets stores "unknown" as 0. */
    val realYear: Int? get() = year?.takeIf { it > 0 }
    val realTrack: Int? get() = trackNumber?.takeIf { it > 0 }
    val realDisc: Int? get() = disc?.takeIf { it > 0 }

    /** Formats ExoPlayer plays without help. */
    val isPlayableOnDevice: Boolean
        get() = !blocked && format.uppercase(Locale.ROOT) in PLAYABLE

    companion object {
        private val PLAYABLE = setOf("FLAC", "MP3", "AAC", "ALAC", "WAVE", "WAV", "AIFF", "OPUS", "OGG", "VORBIS", "M4A")

        /** Library order: artist, then year/album, then disc/track. */
        val libraryOrder: Comparator<Track> = compareBy<Track>(
            { it.displayAlbumArtist.lowercase() },
            { it.realYear ?: 0 },
            { it.album.lowercase() },
        ).then(albumOrder())

        fun albumOrder(): Comparator<Track> = compareBy(
            { it.realDisc ?: 0 },
            { it.realTrack ?: 0 },
            { it.displayTitle.lowercase() },
        )
    }
}

data class Album(
    val id: String,
    val title: String,
    val artist: String,
    val year: Int?,
    val tracks: List<Track>,
) {
    val cover: Track? get() = tracks.firstOrNull()
}

data class Artist(val name: String, val tracks: List<Track>) {
    val albumCount: Int get() = tracks.map { it.album.lowercase() }.distinct().size
}

@Serializable
data class User(
    val id: Int,
    val username: String = "",
    @SerialName("is_admin") val isAdmin: Boolean = false,
)

@Serializable
data class PlaylistSummary(
    val id: Int,
    val name: String,
    val songCount: Int = 0,
)

/** A playlist as kept on the phone: its tracks by id, in order. */
@Serializable
data class Playlist(
    val id: Int,
    val name: String,
    val trackIds: List<Int> = emptyList(),
)

// ── Player (protocol v2, docs/player-protocol.md) ───────────────────────────

/** The server's player state (player/state.py, `_snapshot`). */
data class PlayerSnapshot(
    val queue: List<Track>,
    val currentIdx: Int,
    val status: String,
    val position: Double,
    val volume: Double,
    val activeDeviceId: String?,
    val rev: Long,
    val room: String?,
    val radioMode: Boolean,
    val shuffle: Boolean = false,
    val radioSource: String? = null,
    /** Queue tracks the radio lined up (`_qsrc` "radio"), not the person. */
    val radioIds: Set<Int> = emptySet(),
) {
    val current: Track? get() = queue.getOrNull(currentIdx)
    val isPlaying: Boolean get() = status == "playing"

    companion object {
        fun parse(el: JsonElement, decodeTrack: (JsonElement) -> Track?): PlayerSnapshot {
            val o = el.jsonObject
            fun prim(k: String): JsonPrimitive? = (o[k] as? JsonPrimitive)
            return PlayerSnapshot(
                queue = (o["queue"]?.let { runCatching { it.jsonArray }.getOrNull() } ?: emptyList())
                    .mapNotNull(decodeTrack),
                currentIdx = prim("current_idx")?.intOrNull ?: -1,
                status = prim("status")?.takeIf { it.isString }?.content ?: "stopped",
                position = prim("position")?.doubleOrNull ?: 0.0,
                volume = prim("volume")?.doubleOrNull ?: 1.0,
                activeDeviceId = prim("active_device_id")?.takeIf { it.isString }?.content,
                rev = prim("rev")?.content?.toLongOrNull() ?: 0L,
                room = prim("room")?.takeIf { it.isString }?.content,
                radioMode = prim("radio_mode")?.booleanOrNull ?: false,
                shuffle = prim("shuffle")?.booleanOrNull ?: false,
                radioSource = prim("radio_source")?.takeIf { it.isString }?.content,
                radioIds = (o["queue"]?.let { runCatching { it.jsonArray }.getOrNull() } ?: emptyList())
                    .mapNotNull { q ->
                        val t = q as? kotlinx.serialization.json.JsonObject ?: return@mapNotNull null
                        if ((t["_qsrc"] as? JsonPrimitive)?.content == "radio") (t["id"] as? JsonPrimitive)?.intOrNull else null
                    }.toSet(),
            )
        }
    }
}

/** A speaker this person may use (/api/player/shared). */
@Serializable
data class Speaker(
    val id: String,
    val name: String = "",
    val online: Boolean = false,
    @SerialName("playing_for") val playingFor: String? = null,
    val here: Boolean? = null,
    @SerialName("busy_with") val busyWith: String? = null,
)

/** Another of this person's devices (a browser, a speaker playing for them). */
@Serializable
data class PlayerDevice(
    @SerialName("device_id") val deviceId: String,
    @SerialName("device_name") val name: String = "",
    @SerialName("is_cast_client") val isCastClient: Boolean = false,
    @SerialName("is_active") val isActive: Boolean = false,
    @SerialName("shared_id") val sharedId: String? = null,
)

// ── Discover (the catalog behind /api/search/catalog) ───────────────────────

@Serializable
data class CatalogTrack(
    val title: String = "",
    val artist: String = "",
    val album: String? = null,
    @SerialName("album_id") val albumId: Long? = null,
    val duration: Double? = null,
    @SerialName("cover_url") val coverUrl: String? = null,
    val reason: String? = null,
) {
    val key: String get() = "t|${artist.lowercase()}|${title.lowercase()}"
}

@Serializable
data class CatalogAlbum(
    val name: String = "",
    val artist: String = "",
    @SerialName("deezer_id") val deezerId: Long? = null,
    @SerialName("image_url") val imageUrl: String? = null,
    @SerialName("record_type") val recordType: String? = null,
    @SerialName("track_count") val trackCount: Int? = null,
    @SerialName("release_date") val releaseDate: String? = null,
) {
    val key: String get() = "a|${artist.lowercase()}|${name.lowercase()}"
}

@Serializable
data class CatalogArtist(
    val name: String = "",
    @SerialName("image_url") val imageUrl: String? = null,
    val fans: Int? = null,
    @SerialName("in_library") val inLibrary: Boolean? = null,
)

/** A playlist by mood, from the library's own sound analysis (/api/moods). */
@Serializable
data class MoodPlaylist(
    val id: String,
    val title: String,
    val subtitle: String = "",
    val items: List<MoodItem> = emptyList(),
)

@Serializable
data class MoodItem(val id: Int)

@Serializable
data class MoodsAnswer(val moods: List<MoodPlaylist> = emptyList())

@Serializable
data class CatalogPage<T>(
    val items: List<T> = emptyList(),
    val total: Int? = null,
    /** What was searched for is from a blocked country. */
    val blocked: Boolean = false,
    /** Some artists' country is still being checked: left out, ask again (final on the last ask). */
    val checking: Boolean = false,
)

/** A one-tap download (/api/get): the server searches and takes the best copy. */
@Serializable
data class GetJob(
    val id: String,
    /** searching | queued | already | not_found | blocked | failed */
    val status: String,
    val message: String? = null,
) {
    val isDone: Boolean get() = status != "searching"
}

/** One entry of the server's download queue (/api/queue). */
@Serializable
data class DownloadItem(
    val id: Int,
    val title: String? = null,
    val artist: String? = null,
    val album: String? = null,
    val status: String = "",
    @SerialName("progress_pct") val progress: Double? = null,
    @SerialName("error_message") val error: String? = null,
    val format: String? = null,
    val source: String? = null,
    @SerialName("download_url") val downloadUrl: String? = null,
    /** What was asked for, before the file's own name and tags (newer servers). */
    @SerialName("wanted_title") val wantedTitle: String? = null,
    @SerialName("wanted_artist") val wantedArtist: String? = null,
    /** The person in Grail who asked for it. */
    @SerialName("added_by") val addedBy: String? = null,
    /** Waiting in this Soulseek user's upload queue (at this place), not started. */
    @SerialName("waiting_on") val waitingOn: String? = null,
    @SerialName("queue_place") val queuePlace: Int? = null,
    /** The file's quality and size, as the person shares it. */
    @SerialName("sample_rate_hz") val sampleRate: Int? = null,
    @SerialName("bit_depth") val bitDepth: Int? = null,
    @SerialName("bitrate_kbps") val bitrate: Int? = null,
    @SerialName("file_size_bytes") val size: Long? = null,
    /** How the person it comes from is doing (while it is on its way). */
    val peer: Peer? = null,
    /** The track's length, as the search found it. */
    @SerialName("duration_seconds") val duration: Double? = null,
    /** Listening while it comes: ready now, or in about [Listen.wait] seconds. */
    val listen: Listen? = null,
) {
    @Serializable
    data class Listen(val ready: Boolean = false, val wait: Int? = null)

    /** The track to play while it still downloads: the download's id, negative. */
    fun comingTrack(): Track = Track(
        id = -id, title = title ?: wantedTitle.orEmpty(), artist = artist ?: wantedArtist.orEmpty(),
        album = album.orEmpty(), duration = duration ?: 0.0, format = format.orEmpty().uppercase(),
    )

    @Serializable
    data class Peer(
        val speed: Long? = null,
        @SerialName("free_slot") val freeSlot: Boolean? = null,
        @SerialName("queue_length") val queueLength: Int? = null,
    )

    /** "FLAC 24/96", "MP3 320": the format and how fine it is. */
    val quality: String? get() {
        val f = format?.takeIf { it.isNotEmpty() } ?: return null
        val d = bitDepth; val r = sampleRate
        if (d != null && r != null && d > 0 && r > 0) {
            val khz = r / 1000.0
            return "$f $d/" + (if (khz == Math.rint(khz)) khz.toInt().toString() else String.format(java.util.Locale.US, "%.1f", khz))
        }
        bitrate?.takeIf { it > 0 }?.let { return "$f $it" }
        return f
    }

    /** "for Anna" when someone else in Grail asked for it. */
    fun askedBy(me: String?): String? = addedBy?.takeIf { it.isNotEmpty() && it != me }?.let { tr("for {0}", it) }
    val isActive: Boolean get() = status in setOf("queued", "downloading", "processing", "importing", "pending")
    val isSoulseek: Boolean get() = source == "soulseek"
    /** Who it was asked from on Soulseek. */
    val person: String? get() = downloadUrl?.takeIf { it.startsWith("soulseek://") }
        ?.removePrefix("soulseek://")?.substringBefore('/')?.takeIf { it.isNotEmpty() }
    /** As a catalog track, to look for copies of it: the title without the number a file name puts in front. */
    val asTrack: CatalogTrack get() {
        if (!wantedTitle.isNullOrEmpty()) return CatalogTrack(title = wantedTitle, artist = wantedArtist ?: artist ?: "")
        val name = (title ?: "").replace(Regex("^\\d{1,2}(-\\d{1,2})?\\s*[-._)]+\\s*(?=\\D)"), "")
        return CatalogTrack(title = name.ifEmpty { title ?: "" }, artist = artist ?: "")
    }
}

/** /api/server/info, when the server has it (newer servers). */
data class ServerInfo(val version: String?, val features: Set<String>) {
    companion object {
        fun parse(o: JsonObject): ServerInfo = ServerInfo(
            version = (o["version"] as? JsonPrimitive)?.content,
            features = (o["features"]?.let { runCatching { it.jsonArray }.getOrNull() } ?: emptyList())
                .mapNotNull { runCatching { it.jsonPrimitive.content }.getOrNull() }.toSet(),
        )
    }
}

fun formatTime(seconds: Double): String {
    if (!seconds.isFinite() || seconds < 0) return "0:00"
    val s = seconds.toInt()
    return if (s >= 3600) String.format(Locale.ROOT, "%d:%02d:%02d", s / 3600, (s % 3600) / 60, s % 60)
    else String.format(Locale.ROOT, "%d:%02d", s / 60, s % 60)
}

/** Case- and accent-insensitive key for search ("Ё" = "Е", "é" = "e"). */
fun foldName(s: String): String {
    val n = java.text.Normalizer.normalize(s.lowercase(Locale.ROOT), java.text.Normalizer.Form.NFD)
    return n.replace(Regex("\\p{Mn}+"), "").replace('ё', 'е').replace('ї', 'і')
}

private fun JsonObject.str(k: String): String? = (this[k] as? JsonPrimitive)?.takeIf { it.isString }?.content
private fun JsonObject.num(k: String): Double? = (this[k] as? JsonPrimitive)?.content?.toDoubleOrNull()
private fun JsonObject.obj(k: String): JsonObject? = this[k] as? JsonObject

/** One copy of a track on Soulseek or YouTube (/api/search); sent back as is to download it. */
class SourceResult(val raw: JsonObject) {
    val source: String get() = raw.str("source") ?: ""
    val title: String get() = raw.str("title") ?: ""
    val format: String get() = raw.str("format") ?: ""
    val bitrate: Int? get() = raw.num("bitrate_kbps")?.toInt()
    val sampleRate: Int? get() = raw.num("sample_rate_hz")?.toInt()
    val bitDepth: Int? get() = raw.num("bit_depth")?.toInt()
    val sizeMB: Double? get() = raw.num("file_size_mb")
    val duration: Double? get() = raw.num("duration_seconds")
    val quality: Int get() = raw.num("quality_rating")?.toInt() ?: 0
    val score: Int get() = raw.obj("precise_score")?.num("total")?.toInt() ?: 0
    val confidence: String? get() = raw.obj("precise_score")?.str("confidence")
    val peer: String? get() = raw.obj("extra")?.str("username")
    val availability: String? get() = raw.str("availability")
    val wording: String? get() {
        val extra = raw.obj("extra")
        if ((extra?.get("censored") as? JsonPrimitive)?.content == "true") return tr("Censored")
        return if ((extra?.get("explicit") as? JsonPrimitive)?.content == "true") tr("Explicit") else null
    }
    val fileName: String? get() = raw.obj("extra")?.str("remote_path")?.replace('\\', '/')?.substringAfterLast('/')
}

/** One copy of an album on Soulseek (a person's folder), /api/search/album. */
class AlbumCopy(val raw: JsonObject) {
    val username: String get() = raw.str("username") ?: ""
    val folderName: String get() = raw.str("folder_name") ?: raw.str("folder") ?: ""
    val files: JsonArray get() = raw["files"] as? JsonArray ?: JsonArray(emptyList())
    val trackCount: Int get() = raw.num("track_count")?.toInt() ?: files.size
    val format: String get() = raw.str("best_format") ?: ""
    val availability: String? get() = raw.str("availability")
    private val match: JsonObject? get() = raw.obj("match")
    val matched: Int? get() = match?.num("matched")?.toInt()
    val expected: Int? get() = match?.num("expected")?.toInt()
    val missing: List<String> get() = (match?.get("missing") as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.content } ?: emptyList()
    val exact: Boolean get() = (match?.get("exact") as? JsonPrimitive)?.content == "true"
    val sizeMB: Double get() = files.sumOf { f ->
        val o = f as? JsonObject
        (o?.num("file_size_bytes") ?: o?.num("size") ?: 0.0)
    } / 1_048_576
}

/** /api/jam: guests of your own jam, invitations to others', and the one you're in. */
@Serializable
data class JamState(
    val guests: List<Guest> = emptyList(),
    val invites: List<Invite> = emptyList(),
    val joined: Joined? = null,
    /** Everyone who could be invited (only in GET /api/jam). */
    val users: List<User>? = null,
    @SerialName("guests_can_pick") val guestsCanPick: Boolean = true,
) {
    @Serializable
    data class Guest(val id: Int, val username: String = "", val status: String = "") {
        val joined: Boolean get() = status == "joined"
    }
    @Serializable
    data class Invite(@SerialName("host_id") val hostId: Int, @SerialName("host_name") val hostName: String = "")
    @Serializable
    data class Joined(
        @SerialName("host_id") val hostId: Int,
        @SerialName("host_name") val hostName: String = "",
        @SerialName("can_pick") val canPick: Boolean? = null,
    )
    @Serializable
    data class User(val id: Int, val username: String = "")
}

/** /api/artist/<name>: the catalog's page of an artist. */
@Serializable
data class ArtistPage(
    val info: Info = Info(),
    @SerialName("top_tracks") val topTracks: List<CatalogTrack> = emptyList(),
    @SerialName("top_albums") val topAlbums: List<CatalogAlbum> = emptyList(),
    /** From a blocked country: nothing of it is shown, only [message]. */
    val blocked: Boolean = false,
    val message: String? = null,
) {
    @Serializable
    data class Info(
        val name: String = "",
        @SerialName("image_url") val imageUrl: String? = null,
        val fans: Int? = null,
        val bio: String? = null,
        val similar: List<CatalogArtist>? = null,
        val tags: List<String>? = null,
    )
}

/** /api/album/tracks: a catalog album's tracklist. */
@Serializable
data class CatalogAlbumDetail(
    val name: String = "",
    val artist: String = "",
    @SerialName("image_url") val imageUrl: String? = null,
    val tracks: List<Entry> = emptyList(),
    val blocked: Boolean? = null,
    val message: String? = null,
) {
    @Serializable
    data class Entry(val title: String = "", val artist: String? = null, val duration: Double? = null, val rank: Int? = null)
}

/** One section of /api/discover/home (the web's Discover feed). */
data class FeedSection(
    val id: String,
    /** tracks | artists | library */
    val kind: String,
    val title: String,
    val subtitle: String?,
    val tracks: List<CatalogTrack> = emptyList(),
    val artists: List<CatalogArtist> = emptyList(),
    /** Library track ids the feed suggests playing again. */
    val library: List<Int> = emptyList(),
)
