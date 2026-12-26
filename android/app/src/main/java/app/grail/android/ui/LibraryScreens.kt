@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)

package app.grail.android.ui

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.ui.focus.focusRequester
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.heightIn
import androidx.compose.ui.unit.sp
import androidx.compose.material.icons.filled.CloudOff
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Clear
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Shuffle
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.grail.android.GrailApp
import androidx.compose.material.icons.automirrored.filled.Sort
import app.grail.android.core.Album
import app.grail.android.core.Track
import kotlinx.coroutines.launch
import app.grail.android.core.tr

/** How the screens move between each other. */
class Nav(
    val album: (String) -> Unit,
    val artist: (String) -> Unit,
    val playlist: (Int) -> Unit,
    val back: () -> Unit,
    val admin: () -> Unit = {},
    val downloads: () -> Unit = {},
    val catalogArtist: (String) -> Unit = {},
    val catalogAlbum: (app.grail.android.core.CatalogAlbum) -> Unit = {},
    val similar: (Int) -> Unit = {},
) {
    @androidx.compose.runtime.Composable
    fun actions(onAddToPlaylist: (Track) -> Unit, removeFrom: Int? = null): TrackActions {
        val g = GrailApp.graph
        val scope = rememberCoroutineScope()
        return TrackActions(
            playNext = g.player::playNext,
            enqueue = { g.player.enqueue(listOf(it)) },
            addToPlaylist = onAddToPlaylist,
            removeFromPlaylist = removeFrom?.let { id ->
                { t: Track ->
                    scope.launch { runCatching { g.playlists.remove(t.id, id) }.onFailure { g.player.say(it.message ?: tr("Couldn't change the playlist")) } }
                    Unit
                }
            },
            openAlbum = { album(it.albumKey) },
            openArtist = { if (it.displayAlbumArtist.isNotBlank()) artist(it.displayAlbumArtist) },
            info = { g.player.showInfo.value = it },
            similar = { similar(it.id) },
        )
    }
}

/** The search field: a cream card with an ink outline and a hard shadow (iOS grailHeader search). */
@Composable
fun SearchField(value: String, onChange: (String) -> Unit, hint: String) {
    GrailCard(Modifier.fillMaxWidth().padding(start = 16.dp, end = 18.dp, top = 8.dp, bottom = 10.dp)) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Icon(Icons.Filled.Search, null, tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(20.dp))
            Spacer(Modifier.width(8.dp))
            androidx.compose.foundation.layout.Box(Modifier.weight(1f)) {
                if (value.isEmpty()) Text(hint, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1)
                androidx.compose.foundation.text.BasicTextField(
                    value, onChange, singleLine = true,
                    textStyle = MaterialTheme.typography.bodyLarge.copy(color = LocalGrail.current.text),
                    cursorBrush = androidx.compose.ui.graphics.SolidColor(Grail.Pink),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            if (value.isNotEmpty()) Icon(
                Icons.Filled.Clear, tr("Clear"), tint = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.size(20.dp).clickable { onChange("") },
            )
        }
    }
}

/**
 * The top of a tab, as on iOS (grailHeader): the connection badge on the
 * left, the title in handwriting in the middle, the screen's keys on the right.
 */
@androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
@Composable
fun ScreenTitle(text: String, trailing: (@Composable () -> Unit)? = null) {
    val state by GrailApp.graph.connectivity.state.collectAsState()
    androidx.compose.foundation.layout.Box(Modifier.fillMaxWidth().padding(start = 12.dp, end = 12.dp, top = 8.dp).heightIn(min = 40.dp)) {
        Row(Modifier.align(Alignment.CenterStart), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            RadioChip()
            if (state == app.grail.android.core.Connectivity.State.Offline) {
                GrailChip(Icons.Filled.CloudOff, tr("Offline: playing what's saved on this phone"), {
                    GrailApp.graph.player.say(tr("Offline: playing what's saved on this phone"))
                }, active = true)
            }
        }
        Text(text, fontFamily = Grail.Hand, fontSize = 22.sp, color = LocalGrail.current.text, maxLines = 1,
            modifier = Modifier.align(Alignment.Center))
        Row(Modifier.align(Alignment.CenterEnd), verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp)) { trailing?.invoke() }
    }
}

/** Play and shuffle, side by side, for a list of tracks. */
@Composable
fun PlayButtons(tracks: List<Track>, save: Boolean = true) {
    val g = GrailApp.graph
    Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        GrailButton(tr("Play"), { g.player.play(tracks) }, Modifier.weight(1f), icon = Icons.Filled.PlayArrow, prominent = true)
        GrailButton(tr("Shuffle"), { g.player.play(tracks, shuffle = true) }, Modifier.weight(1f), icon = Icons.Filled.Shuffle)
        if (save) {
            IconButton(onClick = { g.saves.save(tracks); g.player.say(tr("Saving {0} tracks on this phone", tracks.size)) }) {
                Icon(Icons.Filled.Download, tr("Save on phone"))
            }
        }
    }
}

// ── Sorting (as iOS TrackSort / AlbumSort) ────────────────────────────────

private val byText = Comparator<String> { a, b -> a.compareTo(b, ignoreCase = true) }

private val trackSorts: List<Pair<String, (List<Track>) -> List<Track>>> = listOf(
    "Recently added" to { l -> l.sortedByDescending { it.added ?: 0.0 } },
    "Title" to { l -> l.sortedWith(compareBy(byText) { it.displayTitle }) },
    "Artist" to { l -> l.sortedWith(compareBy<Track, String>(byText) { it.artist }.thenBy(byText) { it.album }
        .thenBy { it.disc ?: 0 }.thenBy { it.trackNumber ?: 0 }) },
    "Album" to { l -> l.sortedWith(compareBy<Track, String>(byText) { it.album }.thenBy { it.disc ?: 0 }.thenBy { it.trackNumber ?: 0 }) },
    "Year" to { l -> l.sortedWith(compareByDescending<Track> { it.year ?: 0 }.thenBy(byText) { it.artist }) },
)

private val albumSorts: List<Pair<String, (List<Album>) -> List<Album>>> = listOf(
    "Recently added" to { l -> l.map { it to (it.tracks.mapNotNull { t -> t.added }.maxOrNull() ?: 0.0) }.sortedByDescending { it.second }.map { it.first } },
    "Title" to { l -> l.sortedWith(compareBy(byText) { it.title }) },
    "Artist" to { l -> l.sortedWith(compareBy<Album, String>(byText) { it.artist }.thenBy { it.year ?: 0 }) },
    "Year" to { l -> l.sortedWith(compareByDescending<Album> { it.year ?: 0 }.thenBy(byText) { it.artist }) },
)

/** The sort key: shows the order in use; tap to pick another. */
@Composable
private fun SortChip(names: List<String>, picked: Int, onPick: (Int) -> Unit) {
    var open by remember { mutableStateOf(false) }
    androidx.compose.foundation.layout.Box {
        GrailChip(Icons.AutoMirrored.Filled.Sort, tr("Sort"), { open = true })
        androidx.compose.material3.DropdownMenu(open, { open = false }, containerColor = LocalGrail.current.card) {
            names.forEachIndexed { i, n ->
                androidx.compose.material3.DropdownMenuItem(
                    text = { Text((if (i == picked) "✓ " else "") + tr(n)) },
                    onClick = { open = false; onPick(i) },
                )
            }
        }
    }
}

// ── Tracks ─────────────────────────────────────────────────────────────────

@Composable
fun TracksScreen(nav: Nav, padding: PaddingValues, onAddToPlaylist: (Track) -> Unit, onSettings: @Composable () -> Unit) {
    val g = GrailApp.graph
    val snap by g.library.snapshot.collectAsState()
    val loaded by g.library.loaded.collectAsState()
    val player by g.player.state.collectAsState()
    var q by rememberSaveable { mutableStateOf("") }
    var likedOnly by rememberSaveable { mutableStateOf(false) }
    var sort by rememberSaveable { mutableStateOf(-1) }
    val list = remember(snap, q, likedOnly, sort) {
        snap.search(q).let { l -> if (likedOnly) l.filter { it.id in snap.liked } else l }
            .let { l -> trackSorts.getOrNull(sort)?.second?.invoke(l) ?: l }
    }
    val actions = nav.actions(onAddToPlaylist)
    LazyColumn(Modifier.fillMaxSize(), contentPadding = padding) {
        item { ScreenTitle(tr("Tracks")) { onSettings() } }
        item { SearchField(q, { q = it }, tr("Search your library")) }
        item {
            Row(Modifier.padding(horizontal = 16.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                GrailChip(tr("Liked"), { likedOnly = !likedOnly }, active = likedOnly)
                SortChip(trackSorts.map { it.first }, sort) { sort = it }
                Text(tr("{0} tracks", list.size), Modifier.align(Alignment.CenterVertically), style = MaterialTheme.typography.bodySmall)
            }
        }
        if (list.isNotEmpty()) item { PlayButtons(list, save = false) }
        if (loaded && snap.tracks.isEmpty()) item { Empty(tr("No music yet"), tr("Find some in Discover, or add your own files in Settings → Add music.")) }
        itemsIndexed(list, key = { i, t -> "$i-${t.id}" }) { i, t ->
            TrackRow(t, player.current?.id == t.id, actions) { g.player.play(list, i) }
        }
    }
}

// ── Albums ─────────────────────────────────────────────────────────────────

@Composable
fun AlbumsScreen(nav: Nav, padding: PaddingValues, onSettings: @Composable () -> Unit) {
    val g = GrailApp.graph
    val snap by g.library.snapshot.collectAsState()
    var q by rememberSaveable { mutableStateOf("") }
    var sort by rememberSaveable { mutableStateOf(-1) }
    val list = remember(snap, q, sort) { snap.searchAlbums(q).let { l -> albumSorts.getOrNull(sort)?.second?.invoke(l) ?: l } }
    LazyVerticalGrid(GridCells.Adaptive(150.dp), Modifier.fillMaxSize(), contentPadding = padding) {
        item(span = { androidx.compose.foundation.lazy.grid.GridItemSpan(maxLineSpan) }) {
            Column {
                ScreenTitle(tr("Albums")) { SortChip(albumSorts.map { it.first }, sort) { sort = it }; onSettings() }
                SearchField(q, { q = it }, tr("Search albums"))
            }
        }
        items(list, key = { it.id }) { a ->
            Column(Modifier.clickable { nav.album(a.id) }.padding(10.dp)) {
                Cover(coverOf(a.tracks.firstOrNull()), 150.dp, Modifier.fillMaxWidth(), corner = 8.dp)
                Text(a.title, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 6.dp))
                Text(
                    listOfNotNull(a.artist, a.year?.toString()).joinToString(" · "),
                    maxLines = 1, overflow = TextOverflow.Ellipsis,
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

@Composable
fun AlbumScreen(key: String, nav: Nav, padding: PaddingValues, onAddToPlaylist: (Track) -> Unit) {
    val g = GrailApp.graph
    val snap by g.library.snapshot.collectAsState()
    val player by g.player.state.collectAsState()
    val album = remember(snap, key) { snap.album(key) }
    val actions = nav.actions(onAddToPlaylist)
    LazyColumn(Modifier.fillMaxSize(), contentPadding = padding) {
        if (album == null) {
            item { Empty(tr("Not in the library"), tr("This album isn't here any more.")) }
            return@LazyColumn
        }
        item {
            Column(Modifier.fillMaxWidth().padding(16.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                Cover(coverOf(album.tracks.firstOrNull()), 220.dp, corner = 10.dp)
                Spacer(Modifier.height(12.dp))
                Text(album.title, style = MaterialTheme.typography.titleLarge)
                Text(
                    album.artist, color = Grail.Pink,
                    modifier = Modifier.clickable { nav.artist(album.artist) },
                )
                album.year?.let { Text("$it", style = MaterialTheme.typography.bodySmall) }
            }
        }
        item { PlayButtons(album.tracks) }
        itemsIndexed(album.tracks, key = { i, t -> "$i-${t.id}" }) { i, t ->
            TrackRow(t, player.current?.id == t.id, actions, showCover = false, number = t.realTrack ?: (i + 1)) {
                g.player.play(album.tracks, i)
            }
        }
    }
}

// ── Artists ────────────────────────────────────────────────────────────────

@Composable
fun ArtistsScreen(nav: Nav, padding: PaddingValues, onSettings: @Composable () -> Unit) {
    val g = GrailApp.graph
    val snap by g.library.snapshot.collectAsState()
    var q by rememberSaveable { mutableStateOf("") }
    val list = remember(snap, q) { snap.searchArtists(q) }
    LazyColumn(Modifier.fillMaxSize(), contentPadding = padding) {
        item { ScreenTitle(tr("Artists")) { onSettings() } }
        item { SearchField(q, { q = it }, tr("Search artists")) }
        // "Unknown artist" (no tag) and a real "Unknown Artist" share a name.
        itemsIndexed(list, key = { i, a -> "$i-${a.name.lowercase()}" }) { _, a ->
            Row(
                Modifier.fillMaxWidth().clickable { nav.artist(a.name) }.padding(horizontal = 16.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Cover(coverOf(a.tracks.firstOrNull()), 48.dp, corner = 24.dp)
                Spacer(Modifier.width(12.dp))
                Column(Modifier.weight(1f)) {
                    Text(a.name, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(
                        tr("{0} albums", a.albumCount) + " · " + tr("{0} tracks", a.tracks.size),
                        style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
    }
}

@Composable
fun ArtistScreen(name: String, nav: Nav, padding: PaddingValues, onAddToPlaylist: (Track) -> Unit) {
    val g = GrailApp.graph
    val snap by g.library.snapshot.collectAsState()
    val player by g.player.state.collectAsState()
    val artist = remember(snap, name) { snap.artist(name) }
    val albums = remember(snap, name) { snap.albums.filter { it.artist.equals(name, ignoreCase = true) } }
    val actions = nav.actions(onAddToPlaylist)
    LazyColumn(Modifier.fillMaxSize(), contentPadding = padding) {
        item { ScreenTitle(name) }
        if (artist == null) {
            item { Empty(tr("Not in the library"), tr("Nothing by {0} here any more.", name)) }
            return@LazyColumn
        }
        item { PlayButtons(artist.tracks) }
        if (albums.isNotEmpty()) {
            item { PageSection(tr("Albums")) }
            item {
                androidx.compose.foundation.lazy.LazyRow(contentPadding = PaddingValues(horizontal = 12.dp)) {
                    items(albums, key = { it.id }) { a ->
                        Column(Modifier.width(140.dp).clickable { nav.album(a.id) }.padding(4.dp)) {
                            Cover(coverOf(a.tracks.firstOrNull()), 132.dp, corner = 8.dp)
                            Text(a.title, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall)
                        }
                    }
                }
            }
        }
        item { PageSection(tr("Tracks")) }
        itemsIndexed(artist.tracks, key = { i, t -> "$i-${t.id}" }) { i, t ->
            TrackRow(t, player.current?.id == t.id, actions) { g.player.play(artist.tracks, i) }
        }
    }
}

// ── Playlists ──────────────────────────────────────────────────────────────

@Composable
fun PlaylistsScreen(nav: Nav, padding: PaddingValues, onSettings: @Composable () -> Unit) {
    val g = GrailApp.graph
    val lists by g.playlists.playlists.collectAsState()
    val snap by g.library.snapshot.collectAsState()
    val scope = rememberCoroutineScope()
    var creating by remember { mutableStateOf(false) }
    LazyColumn(Modifier.fillMaxSize(), contentPadding = padding) {
        item {
            ScreenTitle(tr("Playlists")) {
                IconButton(onClick = { creating = true }) { Icon(Icons.Filled.Add, tr("New playlist")) }
                onSettings()
            }
        }
        if (lists.isEmpty()) item { Empty(tr("No playlists"), tr("Make one with +, or add tracks from their menu.")) }
        items(lists, key = { it.id }) { p ->
            Row(
                Modifier.fillMaxWidth().clickable { nav.playlist(p.id) }.padding(horizontal = 16.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Cassette(false, 0f, Modifier.width(72.dp), blank = true)
                Spacer(Modifier.width(12.dp))
                Column(Modifier.weight(1f)) {
                    Text(p.name, style = MaterialTheme.typography.titleMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(tr("{0} tracks", p.trackIds.count { it in snap.byId }), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
    }
    if (creating) {
        NameDialog(tr("New playlist"), "", { creating = false }) { name ->
            creating = false
            scope.launch { runCatching { g.playlists.create(name) }.onFailure { g.player.say(it.message ?: tr("Couldn't make the playlist")) } }
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
fun PlaylistScreen(id: Int, nav: Nav, padding: PaddingValues, onAddToPlaylist: (Track) -> Unit) {
    val g = GrailApp.graph
    val lists by g.playlists.playlists.collectAsState()
    val snap by g.library.snapshot.collectAsState()
    val player by g.player.state.collectAsState()
    val scope = rememberCoroutineScope()
    val playlist = lists.firstOrNull { it.id == id }
    val tracks = remember(playlist, snap) { playlist?.trackIds?.mapNotNull { snap.byId[it] } ?: emptyList() }
    var renaming by remember { mutableStateOf(false) }
    var deleting by remember { mutableStateOf(false) }
    val actions = nav.actions(onAddToPlaylist, removeFrom = id)
    LazyColumn(Modifier.fillMaxSize(), contentPadding = padding) {
        if (playlist == null) {
            item { Empty(tr("Gone"), tr("This playlist isn't here any more.")) }
            return@LazyColumn
        }
        item {
            Column(Modifier.fillMaxWidth().padding(16.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                Cassette(false, 0f, Modifier.width(240.dp), blank = true)
                Text(playlist.name, style = MaterialTheme.typography.titleLarge, modifier = Modifier.padding(top = 8.dp))
                Row {
                    GrailChip(tr("Rename"), { renaming = true })
                    GrailChip(tr("Delete"), { deleting = true })
                }
            }
        }
        if (tracks.isNotEmpty()) item { PlayButtons(tracks) }
        else item { Empty(tr("Empty"), tr("Add tracks from their menu: Add to playlist…")) }
        itemsIndexed(tracks, key = { i, t -> "$i-${t.id}" }) { i, t ->
            TrackRow(t, player.current?.id == t.id, actions) { g.player.play(tracks, i) }
        }
    }
    if (renaming && playlist != null) {
        NameDialog(tr("Rename playlist"), playlist.name, { renaming = false }) { name ->
            renaming = false
            scope.launch { runCatching { g.playlists.rename(id, name) }.onFailure { g.player.say(it.message ?: tr("Couldn't rename")) } }
        }
    }
    if (deleting && playlist != null) {
        ChoiceSheet(tr("Delete “{0}”?", playlist.name), tr("The tracks stay in your library."), listOf(
            Choice(tr("Delete"), destructive = true) {
                scope.launch {
                    runCatching { g.playlists.delete(id) }.onSuccess { nav.back() }.onFailure { g.player.say(it.message ?: tr("Couldn't delete")) }
                }
            },
        )) { deleting = false }
    }
}

/** Asks for a name, on a paper sheet; the keyboard opens with it. */
@OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)
@Composable
fun NameDialog(title: String, initial: String, onDismiss: () -> Unit, onDone: (String) -> Unit) {
    var name by remember { mutableStateOf(initial) }
    val focus = remember { androidx.compose.ui.focus.FocusRequester() }
    androidx.compose.material3.ModalBottomSheet(onDismissRequest = onDismiss, containerColor = LocalGrail.current.paper) {
        Column(Modifier.fillMaxWidth().padding(start = 20.dp, end = 20.dp, bottom = 24.dp).imePadding()) {
            Text(title, fontFamily = Grail.Hand, fontSize = 22.sp, color = LocalGrail.current.text)
            Spacer(Modifier.height(8.dp))
            OutlinedTextField(name, { name = it }, Modifier.fillMaxWidth().focusRequester(focus), singleLine = true,
                label = { Text(tr("Name")) },
                keyboardActions = androidx.compose.foundation.text.KeyboardActions(onDone = { if (name.isNotBlank()) onDone(name.trim()) }),
                keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(imeAction = androidx.compose.ui.text.input.ImeAction.Done))
            Row(Modifier.fillMaxWidth().padding(top = 12.dp), horizontalArrangement = Arrangement.spacedBy(10.dp, Alignment.End)) {
                GrailChip(tr("Cancel"), onDismiss)
                GrailChip(tr("OK"), { if (name.isNotBlank()) onDone(name.trim()) }, active = name.isNotBlank())
            }
        }
    }
    androidx.compose.runtime.LaunchedEffect(Unit) { runCatching { focus.requestFocus() } }
}

/** Settings → which playlist gets this track. */
@OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)
@Composable
fun AddToPlaylistDialog(track: Track, onDismiss: () -> Unit) {
    val g = GrailApp.graph
    val lists by g.playlists.playlists.collectAsState()
    val scope = rememberCoroutineScope()
    var creating by remember { mutableStateOf(false) }
    fun add(id: Int) {
        onDismiss()
        // Not the dialog's scope: closing the dialog would cancel the request.
        g.scope.launch {
            runCatching { g.playlists.add(listOf(track.id), id) }
                .onSuccess { g.player.say(tr("Added to {0}", g.playlists.playlist(id)?.name ?: tr("the playlist"))) }
                .onFailure { g.player.say(it.message ?: tr("Playlists need the server")) }
        }
    }
    if (creating) {
        NameDialog(tr("New playlist"), "", onDismiss) { name ->
            scope.launch {
                runCatching { g.playlists.create(name) }.onSuccess { add(it) }.onFailure { onDismiss(); g.player.say(it.message ?: tr("Couldn't make the playlist")) }
            }
        }
        return
    }
    androidx.compose.material3.ModalBottomSheet(onDismissRequest = onDismiss, containerColor = LocalGrail.current.paper) {
        LazyColumn(Modifier.fillMaxWidth().padding(bottom = 24.dp)) {
            item {
                Text(tr("Add to playlist"), fontFamily = Grail.Hand, fontSize = 22.sp, color = LocalGrail.current.text,
                    modifier = Modifier.padding(horizontal = 20.dp))
                Text(track.displayTitle, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1, modifier = Modifier.padding(horizontal = 20.dp, vertical = 2.dp))
            }
            item {
                Row(Modifier.fillMaxWidth().clickable { creating = true }.padding(horizontal = 20.dp, vertical = 14.dp), verticalAlignment = Alignment.CenterVertically) {
                    Icon(Icons.Filled.Add, null, Modifier.size(20.dp), tint = Grail.Pink); Spacer(Modifier.width(10.dp))
                    Text(tr("New playlist…"), fontSize = 17.sp, color = LocalGrail.current.text)
                }
            }
            items(lists, key = { it.id }) { p ->
                Text(p.name, fontSize = 17.sp, color = LocalGrail.current.text,
                    modifier = Modifier.fillMaxWidth().clickable { add(p.id) }.padding(horizontal = 20.dp, vertical = 14.dp))
            }
        }
    }
}
