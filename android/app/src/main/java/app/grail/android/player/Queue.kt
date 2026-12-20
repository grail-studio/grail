package app.grail.android.player

import android.content.Context
import android.net.Uri
import android.os.Bundle
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import app.grail.android.core.Api
import app.grail.android.core.GrailJson
import app.grail.android.core.MediaStorage
import app.grail.android.core.Track
import kotlinx.serialization.Serializable
import java.io.File

/** Library tracks ↔ Media3 items. The item's id is the track id. */
object Items {
    private const val EXTRA_TRACK = "grail.track"

    fun of(track: Track, api: Api): MediaItem {
        val meta = MediaMetadata.Builder()
            .setTitle(track.displayTitle)
            .setArtist(track.artist)
            .setAlbumTitle(track.album)
            .setAlbumArtist(track.displayAlbumArtist)
            .setArtworkUri(api.coverUrl(track)?.let(Uri::parse))
            .setIsPlayable(true)
            .setIsBrowsable(false)
            .setExtras(Bundle().apply { putString(EXTRA_TRACK, GrailJson.encodeToString(Track.serializer(), track)) })
            .build()
        return MediaItem.Builder()
            .setMediaId(track.id.toString())
            .setMediaMetadata(meta)
            .apply { resolve(this, track.id, api) }
            .build()
    }

    /**
     * Give an item its address. Items that came from a controller have lost
     * theirs on the way into the session; the cache key makes a saved copy
     * play whatever the server's address is now.
     */
    fun resolved(item: MediaItem, api: Api): MediaItem {
        val id = item.mediaId.toIntOrNull() ?: return item
        return item.buildUpon().apply { resolve(this, id, api) }.build()
    }

    private fun resolve(b: MediaItem.Builder, id: Int, api: Api) {
        val uri = runCatching { api.streamUrl(id) }.getOrNull() ?: "grail://track/$id"
        b.setUri(uri).setCustomCacheKey(MediaStorage.key(id))
    }

    /** The track an item stands for, from the library or the item itself. */
    fun track(item: MediaItem, lookup: (Int) -> Track?): Track? {
        val id = item.mediaId.toIntOrNull() ?: return null
        lookup(id)?.let { return it }
        item.mediaMetadata.extras?.getString(EXTRA_TRACK)?.let { json ->
            runCatching { GrailJson.decodeFromString(Track.serializer(), json) }.getOrNull()?.let { return it }
        }
        val m = item.mediaMetadata
        return Track(id, title = m.title?.toString().orEmpty(), artist = m.artist?.toString().orEmpty(), album = m.albumTitle?.toString().orEmpty())
    }
}

/**
 * The queue and place, kept in a file so a restart restores them — paused:
 * the app never starts sound by itself (protocol rule R1).
 */
class SavedQueue(context: Context) {
    @Serializable
    data class State(val tracks: List<Track>, val index: Int, val positionMs: Long)

    private val file = File(context.filesDir, "queue.json")

    fun read(): State? = runCatching { GrailJson.decodeFromString(State.serializer(), file.readText()) }.getOrNull()

    fun write(state: State) {
        runCatching {
            val tmp = File(file.parentFile, "queue.json.tmp")
            tmp.writeText(GrailJson.encodeToString(State.serializer(), state))
            tmp.renameTo(file)
        }
    }
}
