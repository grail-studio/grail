@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)

package app.grail.android.ui

import androidx.compose.foundation.background
import kotlinx.coroutines.launch
import app.grail.android.core.MoodPlaylist
import androidx.compose.ui.graphics.Color
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.remember
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.foundation.layout.Box
import androidx.compose.ui.unit.sp
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.grail.android.GrailApp
import app.grail.android.core.CatalogAlbum
import app.grail.android.core.CatalogTrack
import app.grail.android.core.Track
import app.grail.android.core.GetJob
import app.grail.android.core.tr

/** A mood's colour, as on the web. */
private fun moodColor(id: String): Color = when (id.substringBefore('-')) {
    "calm" -> Color(0xFF7FB8C9)
    "happy" -> Grail.Yellow
    "sad" -> Color(0xFF9AA9C4)
    "energy" -> Grail.Pink
    "party" -> Color(0xFFF2A65A)
    "dark" -> Grail.Tape
    else -> Grail.Window
}

/** Search: what was asked for is from a blocked country. */
@Composable
private fun BlockedBanner(isAdmin: Boolean, onAdmin: () -> Unit) {
    Column(
        Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp)
            .background(Grail.Pink, RoundedCornerShape(12.dp))
            .border(2.dp, Grail.Ink, RoundedCornerShape(12.dp))
            .padding(12.dp),
    ) {
        Text(tr("Looks like what you're looking for is blocked here."), color = Grail.Ink, fontWeight = FontWeight.SemiBold)
        if (isAdmin) Text(
            tr("Blocked countries are in Server admin →"),
            color = Grail.Ink,
            style = MaterialTheme.typography.bodySmall,
            textDecoration = TextDecoration.Underline,
            modifier = Modifier.padding(top = 6.dp).clickable(onClick = onAdmin),
        )
    }
}

/**
 * Discover: the whole catalog, not only the library. "Get" asks the server
 * to find the best copy and download it into the library.
 */
@Composable
fun DiscoverScreen(nav: Nav, padding: PaddingValues, onSettings: @Composable () -> Unit) {
    val g = GrailApp.graph
    val results by g.discover.results.collectAsState()
    val jobs by g.discover.jobs.collectAsState()
    val queue by g.discover.queue.collectAsState()
    val snap by g.library.snapshot.collectAsState()
    val user by g.connectivity.user.collectAsState()
    val player by g.player.state.collectAsState()
    var moods by remember { mutableStateOf<List<MoodPlaylist>>(emptyList()) }
    var openMood by rememberSaveable { mutableStateOf<String?>(null) }
    var savedMood by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    val actions = nav.actions({ g.player.say(tr("Add it to a playlist from Tracks")) })
    LaunchedEffect(Unit) { runCatching { g.api.moods() }.onSuccess { moods = it } }
    val feed by g.discover.feed.collectAsState()
    val releases by g.discover.releases.collectAsState()
    LaunchedEffect(Unit) { g.discover.loadHome() }
    var q by rememberSaveable { mutableStateOf(results.query) }
    LaunchedEffect(Unit) { g.discover.refreshQueue() }
    LazyColumn(Modifier.fillMaxSize(), contentPadding = padding) {
        item {
            ScreenTitle(tr("Discover")) {
                // Hum a song (HumChip) is off until it finds songs well enough.
                val busy = queue.count { it.isActive }
                GrailChip(nav.downloads, active = busy > 0) {
                    Icon(Icons.Filled.Download, tr("Downloads"), Modifier.size(18.dp))
                    if (busy > 0) Text(" $busy", fontSize = 14.sp, fontWeight = FontWeight.SemiBold)
                }
                Spacer(Modifier.width(6.dp))
                onSettings()
            }
        }
        item { SearchField(q, { q = it; g.discover.search(it) }, tr("Artists, albums, songs")) }
        if (results.loading) item { LinearProgressIndicator(Modifier.fillMaxWidth().padding(horizontal = 16.dp)) }
        results.error?.let { e -> item { Empty(tr("Can't search"), e) } }
        if (results.query.length >= 2 && results.blocked) item { BlockedBanner(user?.isAdmin == true, nav.admin) }

        if (results.query.length < 2) {
            val active = queue.filter { it.isActive }
            if (active.isNotEmpty()) {
                item { PageSection(tr("Getting"), tr("Tap to see all downloads")) }
                items(active.take(5), key = { "q${it.id}" }) { d ->
                    Column(Modifier.fillMaxWidth().clickable(onClick = nav.downloads).padding(horizontal = 16.dp, vertical = 6.dp)) {
                        Text(listOfNotNull(d.artist, d.title).joinToString(" — "), maxLines = 1, overflow = TextOverflow.Ellipsis)
                        LinearProgressIndicator(
                            progress = { ((d.progress ?: 0.0) / 100).toFloat() },
                            modifier = Modifier.fillMaxWidth().padding(top = 4.dp),
                        )
                    }
                }
            }
            if (moods.isNotEmpty()) {
                item { Section(tr("Moods")) }
                item {
                    LazyRow(contentPadding = PaddingValues(horizontal = 12.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        items(moods, key = { "mood${it.id}" }) { m ->
                            val ink = if (m.id.startsWith("dark")) Grail.Window else Grail.Ink
                            Column(
                                Modifier.width(150.dp).height(92.dp)
                                    .background(moodColor(m.id), RoundedCornerShape(12.dp))
                                    .border(if (openMood == m.id) 3.dp else 2.dp, Grail.Ink, RoundedCornerShape(12.dp))
                                    .clickable { openMood = if (openMood == m.id) null else m.id }
                                    .padding(12.dp),
                            ) {
                                Text(m.title, color = ink, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                                Text("${m.subtitle} · ${m.items.size}", color = ink, style = MaterialTheme.typography.bodySmall, maxLines = 2)
                            }
                        }
                    }
                }
                moods.firstOrNull { it.id == openMood }?.let { m ->
                    val list = m.items.mapNotNull { snap.byId[it.id] }
                    if (list.isNotEmpty()) {
                        item { PlayButtons(list, save = false) }
                        item {
                            androidx.compose.material3.TextButton(
                                onClick = {
                                    savedMood = m.id
                                    scope.launch {
                                        runCatching {
                                            val id = g.playlists.create(tr("{0} mood", m.title))
                                            g.playlists.add(list.map { it.id }, id)
                                        }.onFailure { savedMood = null; g.player.say(it.message ?: tr("Couldn't save the playlist")) }
                                    }
                                },
                                enabled = savedMood != m.id,
                                modifier = Modifier.padding(horizontal = 8.dp),
                            ) { Text(if (savedMood == m.id) tr("Saved as a playlist") else tr("Save as playlist")) }
                        }
                        itemsIndexed(list, key = { i, t -> "m${m.id}|$i|${t.id}" }) { i, t ->
                            TrackRow(t, player.current?.id == t.id, actions) { g.player.play(list, i) }
                        }
                    }
                }
            }
            item { StatsTeaser(nav.stats) }
            if (releases.isNotEmpty()) {
                item { PageSection(tr("New releases"), tr("From artists in your library")) }
                item { AlbumShelf(releases, nav) }
            }
            feed.forEach { sec ->
                when {
                    sec.kind == "artists" && sec.artists.isNotEmpty() -> {
                        item(key = "fh${sec.id}") { PageSection(sec.title, sec.subtitle) }
                        item(key = "fs${sec.id}") { ArtistShelf(sec.artists, nav) }
                    }
                    sec.kind == "library" && sec.library.isNotEmpty() -> {
                        val list = sec.library.mapNotNull { snap.byId[it] }
                        if (list.isNotEmpty()) {
                            item(key = "fh${sec.id}") { PageSection(sec.title, sec.subtitle) }
                            itemsIndexed(list.take(8), key = { i, t -> "f${sec.id}|$i|${t.id}" }) { i, t ->
                                TrackRow(t, player.current?.id == t.id, actions) { g.player.play(list, i) }
                            }
                        }
                    }
                    sec.tracks.isNotEmpty() -> {
                        item(key = "fh${sec.id}") { PageSection(sec.title, sec.subtitle) }
                        itemsIndexed(sec.tracks.take(8), key = { i, t -> "f${sec.id}|$i|${t.key}" }) { _, t -> CatalogTrackRow(t, jobs[t.key], nav) }
                    }
                }
            }
            val recent = snap.tracks.sortedByDescending { it.added ?: 0.0 }.take(12)
            if (recent.isNotEmpty()) {
                item { Section(tr("Recently added")) }
                item {
                    LazyRow(contentPadding = PaddingValues(horizontal = 12.dp)) {
                        itemsIndexed(recent, key = { i, t -> "r$i|${t.id}" }) { i, t ->
                            Column(Modifier.width(132.dp).clickable { g.player.play(recent, i) }.padding(4.dp)) {
                                Cover(coverOf(t), 124.dp, corner = 8.dp)
                                Text(t.displayTitle, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall)
                                Text(t.artist, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                    }
                }
            }
            item { Empty(tr("Find anything"), tr("Search the whole catalog. Tap ↓ and Grail gets the best copy into your library.")) }
            return@LazyColumn
        }

        if (results.artists.isNotEmpty()) {
            item { Section(tr("Artists")) }
            item {
                LazyRow(contentPadding = PaddingValues(horizontal = 12.dp)) {
                    itemsIndexed(results.artists, key = { i, a -> "ar$i|${a.name}" }) { _, a ->
                        Column(
                            Modifier.width(96.dp).clickable { nav.catalogArtist(a.name) }.padding(4.dp),
                            horizontalAlignment = Alignment.CenterHorizontally,
                        ) {
                            Cover(a.imageUrl, 80.dp, corner = 40.dp)
                            Text(a.name, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall)
                        }
                    }
                }
            }
        }
        if (results.albums.isNotEmpty()) {
            item { Section(tr("Albums")) }
            itemsIndexed(results.albums, key = { i, a -> "a$i|${a.key}" }) { _, a -> CatalogAlbumRow(a, jobs[a.key], nav) }
        }
        if (results.tracks.isNotEmpty()) {
            item { Section(tr("Songs")) }
            itemsIndexed(results.tracks, key = { i, t -> "t$i|${t.key}" }) { _, t -> CatalogTrackRow(t, jobs[t.key], nav) }
        }
    }
}

@Composable
private fun Section(text: String) {
    PageSection(text)
}

/** A catalog song: tap the cover for a 30-second preview, the row for the artist's page. */
@Composable
fun CatalogTrackRow(t: CatalogTrack, job: GetJob?, nav: Nav, queue: List<CatalogTrack>? = null) {
    val g = GrailApp.graph
    val have = g.discover.inLibrary(t)
    if (have != null) {
        // Already downloaded: the library's own row (menu, swipes, saved mark).
        // In an artist's list it plays with the others you have after it.
        val player by g.player.state.collectAsState()
        var adding by remember { mutableStateOf<Track?>(null) }
        TrackRow(have, player.current?.id == have.id, nav.actions({ adding = it })) {
            g.previews.stop()
            val owned = (queue ?: listOf(t)).mapNotNull { g.discover.inLibrary(it) }.distinctBy { it.id }
            val i = owned.indexOfFirst { it.id == have.id }
            if (i >= 0) g.player.play(owned, i) else g.player.play(listOf(have))
        }
        adding?.let { AddToPlaylistDialog(it) { adding = null } }
        return
    }
    val previewing by g.previews.playing.collectAsState()
    Row(Modifier.fillMaxWidth().clickable { nav.catalogArtist(t.artist) }.padding(horizontal = 16.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.clickable { g.previews.toggle(t) }, contentAlignment = Alignment.Center) {
            Cover(t.coverUrl, 48.dp)
            Box(Modifier.size(24.dp).background(Grail.Window.copy(alpha = 0.85f), androidx.compose.foundation.shape.CircleShape),
                contentAlignment = Alignment.Center) {
                Icon(if (previewing == t.key) Icons.Filled.Stop else Icons.Filled.PlayArrow, tr("Preview"), tint = Grail.Ink, modifier = Modifier.size(16.dp))
            }
        }
        Spacer(Modifier.width(12.dp))
        Column(Modifier.weight(1f)) {
            Text(t.title, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(
                listOfNotNull(t.artist, t.album).joinToString(" · "), maxLines = 1, overflow = TextOverflow.Ellipsis,
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        when {
            have != null -> IconButton(onClick = { g.player.play(listOf(have)) }) { Icon(Icons.Filled.PlayArrow, tr("Play")) }
            else -> GetButton(job) { g.discover.get(t) }
        }
        CopyMenu { g.discover.pickTrack.value = t }
    }
}

/** A catalog album: tap for its tracklist. */
@Composable
fun CatalogAlbumRow(a: CatalogAlbum, job: GetJob?, nav: Nav) {
    val g = GrailApp.graph
    Row(Modifier.fillMaxWidth().clickable { nav.catalogAlbum(a) }.padding(horizontal = 16.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Cover(a.imageUrl, 56.dp)
        Spacer(Modifier.width(12.dp))
        Column(Modifier.weight(1f)) {
            Text(a.name, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(
                listOfNotNull(a.artist, a.releaseDate?.take(4), a.trackCount?.let { tr("{0} tracks", it) }).joinToString(" · "),
                maxLines = 1, overflow = TextOverflow.Ellipsis,
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        GetButton(job) { g.discover.get(a) }
        CopyMenu { g.discover.pickAlbum.value = a }
    }
}

/** ⋯ beside the Get key: pick the copy yourself instead of the best one. */
@Composable
fun CopyMenu(onChoose: () -> Unit) {
    var open by remember { mutableStateOf(false) }
    Box {
        IconButton(onClick = { open = true }) { Icon(Icons.Filled.MoreVert, tr("More")) }
        DropdownMenu(open, { open = false }, containerColor = LocalGrail.current.card) {
            DropdownMenuItem(text = { Text(tr("Choose a copy…")) }, onClick = { open = false; onChoose() })
        }
    }
}

@Composable
fun GetButton(job: GetJob?, onGet: () -> Unit) {
    when {
        job == null || job.status in setOf("not_found", "failed", "blocked") ->
            IconButton(onClick = onGet) { Icon(Icons.Filled.Download, tr("Get")) }
        !job.isDone -> CircularProgressIndicator(Modifier.padding(12.dp).size(22.dp), strokeWidth = 2.dp)
        else -> Icon(Icons.Filled.Check, tr("Getting"), tint = Grail.Pink, modifier = Modifier.padding(12.dp))
    }
}
