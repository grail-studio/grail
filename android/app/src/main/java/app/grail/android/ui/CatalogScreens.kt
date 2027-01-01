package app.grail.android.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.media3.common.util.UnstableApi
import app.grail.android.GrailApp
import app.grail.android.core.ArtistPage
import app.grail.android.core.CatalogAlbum
import app.grail.android.core.CatalogAlbumDetail
import app.grail.android.core.CatalogArtist
import app.grail.android.core.CatalogTrack
import app.grail.android.core.Track
import app.grail.android.core.formatTime
import app.grail.android.core.tr

/** Artists side by side, round pictures; tap for the artist's catalog page. */
@Composable
fun ArtistShelf(artists: List<CatalogArtist>, nav: Nav) {
    LazyRow(contentPadding = PaddingValues(horizontal = 12.dp)) {
        itemsIndexed(artists, key = { i, a -> "$i|${a.name}" }) { _, a ->
            Column(Modifier.width(96.dp).clickable { nav.catalogArtist(a.name) }.padding(4.dp),
                horizontalAlignment = Alignment.CenterHorizontally) {
                Cover(a.imageUrl, 80.dp, corner = 40.dp)
                Text(a.name, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall,
                    color = LocalGrail.current.text)
            }
        }
    }
}

/** Albums side by side; tap for the tracklist. */
@Composable
fun AlbumShelf(albums: List<CatalogAlbum>, nav: Nav) {
    LazyRow(contentPadding = PaddingValues(horizontal = 12.dp)) {
        itemsIndexed(albums, key = { i, a -> "$i|${a.key}" }) { _, a ->
            Column(Modifier.width(132.dp).clickable { nav.catalogAlbum(a) }.padding(4.dp)) {
                Cover(a.imageUrl, 124.dp, corner = 8.dp)
                Text(a.name, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall,
                    color = LocalGrail.current.text)
                Text(listOfNotNull(a.artist, a.releaseDate?.take(4)).joinToString(" · "), maxLines = 1, overflow = TextOverflow.Ellipsis,
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

/** The catalog's page of an artist (iOS CatalogArtistView): picture, bio, top songs, albums, similar artists. */
@androidx.annotation.OptIn(UnstableApi::class)
@Composable
fun CatalogArtistScreen(name: String, nav: Nav, padding: PaddingValues) {
    val g = GrailApp.graph
    val jobs by g.discover.jobs.collectAsState()
    var page by remember(name) { mutableStateOf<ArtistPage?>(null) }
    var albums by remember(name) { mutableStateOf<List<CatalogAlbum>?>(null) }
    var error by remember(name) { mutableStateOf<String?>(null) }
    var bioOpen by remember { mutableStateOf(false) }
    LaunchedEffect(name) {
        runCatching { g.api.artistPage(name) }.onSuccess { page = it }.onFailure { error = it.message ?: tr("Couldn't ask the server") }
        runCatching { g.api.artistAlbums(name) }.onSuccess { albums = it.distinctBy { a -> a.key } }
    }
    val inLibrary = g.library.snapshot.collectAsState().value.tracks.any { it.displayAlbumArtist.equals(name, ignoreCase = true) }
    LazyColumn(Modifier.fillMaxSize(), contentPadding = padding) {
        val p = page
        item {
            Column(Modifier.fillMaxWidth().padding(16.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                ArtistPass(p?.info?.name?.ifEmpty { null } ?: name, p?.info?.fans?.let { tr("{0} fans", it) } ?: "", p?.info?.imageUrl)
                if (inLibrary) GrailButton(tr("In your library"), { nav.artist(name) }, Modifier.padding(top = 10.dp))
            }
        }
        if (p == null && error == null) item { LinearProgressIndicator(Modifier.fillMaxWidth().padding(16.dp)) }
        error?.let { item { Empty(tr("Can't search"), it) } }
        if (p?.blocked == true) {
            item { Empty(tr("Not available"), p.message ?: "") }
            return@LazyColumn
        }
        p?.info?.bio?.takeIf { it.isNotBlank() }?.let { bio ->
            item {
                Text(bio, style = MaterialTheme.typography.bodyMedium, color = LocalGrail.current.text,
                    maxLines = if (bioOpen) Int.MAX_VALUE else 4, overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.clickable { bioOpen = !bioOpen }.padding(horizontal = 16.dp))
            }
        }
        if (!p?.topTracks.isNullOrEmpty()) {
            item { PageSection(tr("Top songs")) }
            val top = p!!.topTracks.take(10)
            itemsIndexed(top, key = { i, t -> "t$i|${t.key}" }) { _, t -> CatalogTrackRow(t, jobs[t.key], nav, queue = top) }
        }
        val list = albums ?: p?.topAlbums.orEmpty()
        if (list.isNotEmpty()) {
            item { PageSection(tr("Albums")) }
            item { AlbumShelf(list, nav) }
        }
        val similar = p?.info?.similar.orEmpty()
        if (similar.isNotEmpty()) {
            item { PageSection(tr("Similar artists")) }
            item { ArtistShelf(similar, nav) }
        }
        item { ArtistBlockRow(p?.info?.name?.ifEmpty { null } ?: name) }
        item { Spacer(Modifier.padding(16.dp)) }
    }
}

/** A catalog album's page (iOS CatalogAlbumView): cover, tracklist, Get the album or pick a copy. */
@androidx.annotation.OptIn(UnstableApi::class)
@Composable
fun CatalogAlbumScreen(album: CatalogAlbum, nav: Nav, padding: PaddingValues) {
    val g = GrailApp.graph
    val jobs by g.discover.jobs.collectAsState()
    var detail by remember(album.key) { mutableStateOf<CatalogAlbumDetail?>(null) }
    var error by remember(album.key) { mutableStateOf<String?>(null) }
    LaunchedEffect(album.key) {
        runCatching { g.api.catalogAlbum(album) }.onSuccess { detail = it }.onFailure { error = it.message ?: tr("Couldn't ask the server") }
    }
    val job = jobs[album.key]
    LazyColumn(Modifier.fillMaxSize(), contentPadding = padding) {
        item {
            Column(Modifier.fillMaxWidth().padding(16.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                Cover(detail?.imageUrl ?: album.imageUrl, 200.dp, corner = 10.dp)
                Text(album.name, fontFamily = Grail.Hand, fontSize = 26.sp, color = LocalGrail.current.text,
                    textAlign = TextAlign.Center, modifier = Modifier.padding(top = 10.dp))
                Text(listOfNotNull(album.artist, album.releaseDate?.take(4), detail?.tracks?.size?.let { tr("{0} tracks", it) })
                    .joinToString(" · "), color = Grail.Pink, modifier = Modifier.clickable { nav.catalogArtist(album.artist) })
                Row(Modifier.fillMaxWidth().padding(top = 12.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    GrailButton(
                        when {
                            job == null -> tr("Get the album")
                            !job.isDone -> tr("Searching…")
                            else -> job.message ?: tr("Getting")
                        },
                        { g.discover.get(album) }, Modifier.weight(1f), icon = Icons.Filled.Download, prominent = true,
                        enabled = job == null || job.status in setOf("not_found", "failed", "blocked"),
                    )
                    GrailButton(tr("Choose a copy…"), { g.discover.pickAlbum.value = album }, Modifier.weight(1f))
                }
            }
        }
        if (detail == null && error == null) item { LinearProgressIndicator(Modifier.fillMaxWidth().padding(16.dp)) }
        error?.let { item { Empty(tr("Can't search"), it) } }
        val d = detail
        if (d?.blocked == true) {
            item { Empty(tr("Not available"), d.message ?: "") }
            return@LazyColumn
        }
        itemsIndexed(d?.tracks.orEmpty(), key = { i, e -> "$i|${e.title}" }) { i, e ->
            val t = CatalogTrack(title = e.title, artist = e.artist ?: album.artist, album = album.name, duration = e.duration,
                coverUrl = d?.imageUrl ?: album.imageUrl)
            val have = g.discover.inLibrary(t)
            if (have != null) {
                // In the library: its own row (menu, play next, add to queue),
                // playing with the album's other tracks you have.
                val playing by g.player.state.collectAsState()
                var adding by remember { mutableStateOf<Track?>(null) }
                TrackRow(have, playing.current?.id == have.id, nav.actions({ adding = it })) {
                    g.previews.stop()
                    val owned = d?.tracks.orEmpty().mapNotNull { x ->
                        g.discover.inLibrary(CatalogTrack(title = x.title, artist = x.artist ?: album.artist, album = album.name))
                    }.distinctBy { it.id }.filter { g.player.canPlay(it) }
                    val at = owned.indexOfFirst { it.id == have.id }
                    if (at >= 0) g.player.play(owned, at) else g.player.play(listOf(have))
                }
                adding?.let { AddToPlaylistDialog(it) { adding = null } }
                return@itemsIndexed
            }
            val previewing by g.previews.playing.collectAsState()
            Row(Modifier.fillMaxWidth().clickable { g.previews.toggle(t) }.padding(horizontal = 16.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically) {
                Text("${i + 1}", color = if (previewing == t.key) Grail.Pink else MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.width(28.dp))
                Column(Modifier.weight(1f)) {
                    Text(e.title, maxLines = 1, overflow = TextOverflow.Ellipsis,
                        color = if (previewing == t.key) Grail.Pink else LocalGrail.current.text)
                    if (e.artist != null && !e.artist.equals(album.artist, ignoreCase = true)) {
                        Text(e.artist, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1)
                    }
                }
                e.duration?.let { Text(formatTime(it), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                GetButton(jobs[t.key]) { g.discover.get(t) }
            }
        }
        item { Spacer(Modifier.padding(16.dp)) }
    }
}
