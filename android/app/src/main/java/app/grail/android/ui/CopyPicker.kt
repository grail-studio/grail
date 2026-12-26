package app.grail.android.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.media3.common.util.UnstableApi
import app.grail.android.GrailApp
import app.grail.android.core.AlbumCopy
import app.grail.android.core.CatalogAlbum
import app.grail.android.core.CatalogTrack
import app.grail.android.core.DiscoverStore
import app.grail.android.core.SourceResult
import app.grail.android.core.formatTime
import app.grail.android.core.tr
import kotlinx.coroutines.launch

private val Good = Color(0xFF2E8B57)
private val Warn = Color(0xFFD9822B)

/**
 * "Choose a copy": every copy Soulseek and YouTube have of a track, best
 * first; tap one to download it (iOS SourcePickerView). The search keeps
 * going if this closes, and waits under Downloads.
 */
@androidx.annotation.OptIn(UnstableApi::class)
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun TrackCopyPicker(track: CatalogTrack, onDismiss: () -> Unit) {
    val g = GrailApp.graph
    val searches by g.discover.searches.collectAsState()
    val search = searches["c" + track.key]
    LaunchedEffect(track.key) { g.discover.searchCopies(track) }
    PickerSheet(track.title, onDismiss) {
        val results = search?.results
        when {
            search == null || search.running -> item { Searching(tr("Searching Soulseek and YouTube… up to a minute")) }
            search.failed != null -> item { Failed(search.failed) { g.discover.searchCopies(track, again = true) } }
            results.isNullOrEmpty() -> item { Empty(tr("Nothing found"), tr("Neither Soulseek nor YouTube has it right now.")) }
        }
        if (search != null && !results.isNullOrEmpty()) {
            val soulseek = results.filter { it.source != "youtube" }
            val youtube = results.filter { it.source == "youtube" }
            if (soulseek.isNotEmpty()) {
                item { PageSection("Soulseek") }
                items(soulseek.size) { i -> SourceRow(search, soulseek[i], onDismiss) }
            }
            if (youtube.isNotEmpty()) {
                item { PageSection("YouTube", tr("Sound from a video, re-encoded: lower quality than a real copy.")) }
                items(youtube.size) { i -> SourceRow(search, youtube[i], onDismiss) }
            }
        }
    }
}

/** Copies of an album on Soulseek (people's folders); tap one to download it (iOS AlbumCopyPicker). */
@androidx.annotation.OptIn(UnstableApi::class)
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AlbumCopyPicker(album: CatalogAlbum, onDismiss: () -> Unit) {
    val g = GrailApp.graph
    val searches by g.discover.searches.collectAsState()
    val search = searches["c" + album.key]
    LaunchedEffect(album.key) { g.discover.searchCopies(album) }
    PickerSheet(album.name, onDismiss) {
        val copies = search?.copies
        when {
            search == null || search.running -> item { Searching(tr("Searching Soulseek… up to a minute")) }
            search.failed != null -> item { Failed(search.failed) { g.discover.searchCopies(album, again = true) } }
            copies.isNullOrEmpty() -> item { Empty(tr("No copies right now"), tr("Nobody on Soulseek shares this album at the moment.")) }
        }
        if (search != null && !copies.isNullOrEmpty()) items(copies.size) { i -> AlbumCopyRow(search, copies[i], onDismiss) }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun PickerSheet(title: String, onDismiss: () -> Unit, content: androidx.compose.foundation.lazy.LazyListScope.() -> Unit) {
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = LocalGrail.current.paper,
    ) {
        Column(Modifier.fillMaxHeight(0.92f)) {
            Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(
                    title, fontFamily = Grail.Hand, fontSize = 22.sp, color = LocalGrail.current.text, maxLines = 1,
                    overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f).padding(start = 8.dp),
                )
                GrailChip(tr("Close"), onDismiss)
            }
            LazyColumn(Modifier.fillMaxWidth(), content = content)
        }
    }
}

@Composable
private fun Searching(text: String) {
    Column(Modifier.fillMaxWidth().padding(vertical = 40.dp, horizontal = 24.dp), horizontalAlignment = Alignment.CenterHorizontally) {
        CircularProgressIndicator(color = Grail.Pink)
        Text(text, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(top = 10.dp))
        Text(
            tr("You can close this: the search keeps going, and its results wait under Downloads."),
            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
            textAlign = TextAlign.Center, modifier = Modifier.padding(top = 6.dp),
        )
    }
}

@Composable
private fun Failed(text: String, retry: () -> Unit) {
    Empty(tr("Search failed"), text) { GrailButton(tr("Try again"), retry) }
}

@Composable
private fun FormatBadge(format: String) {
    val flac = format.equals("FLAC", ignoreCase = true)
    Text(
        format.ifEmpty { "?" }, fontSize = 12.sp, fontWeight = FontWeight.Bold, color = LocalGrail.current.text,
        modifier = Modifier.background(if (flac) Good.copy(alpha = 0.2f) else LocalGrail.current.text.copy(alpha = 0.12f), CircleShape)
            .padding(horizontal = 6.dp, vertical = 1.dp),
    )
}

@androidx.annotation.OptIn(UnstableApi::class)
@Composable
private fun SourceRow(search: DiscoverStore.CopySearch, r: SourceResult, onDismiss: () -> Unit) {
    val g = GrailApp.graph
    var busy by remember { mutableStateOf(false) }
    Row(
        Modifier.fillMaxWidth().clickable(enabled = !busy) {
            busy = true
            g.scope.launch {
                runCatching { g.discover.take(search, r) }
                    .onSuccess { onDismiss() }
                    .onFailure { g.player.say(it.message ?: tr("Couldn't ask the server")) }
                busy = false
            }
        }.padding(horizontal = 16.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Column(Modifier.weight(1f)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                FormatBadge(r.format)
                val q = buildList {
                    val b = r.bitDepth; val s = r.sampleRate
                    if (b != null && s != null) add("$b-bit/${"%g".format(s / 1000.0)} kHz") else r.bitrate?.let { add("$it kbps") }
                    if (r.quality > 0) add("★".repeat(r.quality.coerceAtMost(5)))
                }.joinToString(" ")
                Text(q, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Text(r.fileName ?: r.title, maxLines = 2, overflow = TextOverflow.Ellipsis, color = LocalGrail.current.text)
            Text(
                listOfNotNull(
                    if (r.source == "youtube") "YouTube" else r.peer, r.wording, r.duration?.let(::formatTime),
                    r.sizeMB?.let { "%.1f MB".format(it) }, r.availability,
                ).joinToString(" · "),
                style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1,
            )
        }
        if (busy) CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp, color = Grail.Pink)
        else Column(horizontalAlignment = Alignment.End) {
            Text("${r.score}", fontWeight = FontWeight.Bold, fontSize = 13.sp,
                color = when { r.score >= 70 -> Good; r.score >= 40 -> Warn; else -> MaterialTheme.colorScheme.onSurfaceVariant })
            r.confidence?.let {
                Text(tr(it.replaceFirstChar { c -> c.uppercase() }), style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

@androidx.annotation.OptIn(UnstableApi::class)
@Composable
private fun AlbumCopyRow(search: DiscoverStore.CopySearch, c: AlbumCopy, onDismiss: () -> Unit) {
    val g = GrailApp.graph
    var busy by remember { mutableStateOf(false) }
    Row(
        Modifier.fillMaxWidth().clickable(enabled = !busy) {
            busy = true
            g.scope.launch {
                runCatching { g.discover.take(search, c) }
                    .onSuccess { onDismiss() }
                    .onFailure { g.player.say(it.message ?: tr("Couldn't ask the server")) }
                busy = false
            }
        }.padding(horizontal = 16.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                FormatBadge(c.format)
                val m = c.matched; val e = c.expected
                if (m != null && e != null) {
                    Text(if (c.exact) tr("Exact tracklist") else tr("{0} of {1} tracks", m, e),
                        style = MaterialTheme.typography.bodySmall, color = if (c.exact || m == e) Good else Warn)
                } else {
                    Text(tr("{0} files", c.trackCount), style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
            Text(c.folderName, maxLines = 2, overflow = TextOverflow.Ellipsis, color = LocalGrail.current.text)
            Text(listOfNotNull(c.username, "%.0f MB".format(c.sizeMB), c.availability).joinToString(" · "),
                style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1)
            if (c.missing.isNotEmpty()) {
                Text(tr("Missing: {0}", c.missing.take(3).joinToString(", ") + if (c.missing.size > 3) "…" else ""),
                    style = MaterialTheme.typography.labelSmall, color = Warn, maxLines = 1)
            }
        }
        if (busy) CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp, color = Grail.Pink)
    }
}
