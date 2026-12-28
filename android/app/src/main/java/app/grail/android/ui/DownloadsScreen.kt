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
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.MusicNote
import androidx.compose.material.icons.filled.PlayCircle
import androidx.compose.material.icons.filled.LibraryMusic
import androidx.compose.material.icons.filled.MoreHoriz
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.media3.common.util.UnstableApi
import app.grail.android.GrailApp
import app.grail.android.core.CatalogAlbum
import app.grail.android.core.CatalogTrack
import app.grail.android.core.DownloadItem
import app.grail.android.core.tr

/**
 * What the server is downloading, as on iOS (DiscoverViews.swift DownloadsView):
 * searches still running, active downloads (an album's tracks together under
 * its name), failed ones and finished ones. Tap one for its choices.
 */
@androidx.annotation.OptIn(UnstableApi::class)
@Composable
fun DownloadsScreen(
    padding: PaddingValues,
    onBack: () -> Unit,
    chooseTrack: (CatalogTrack) -> Unit,
    chooseAlbum: (CatalogAlbum) -> Unit,
) {
    val g = GrailApp.graph
    val queue by g.discover.queue.collectAsState()
    val jobs by g.discover.jobs.collectAsState()
    var showAllDone by remember { mutableStateOf(false) }
    var confirmClear by remember { mutableStateOf(false) }
    var actingFailed by remember { mutableStateOf<DownloadItem?>(null) }
    var actingActive by remember { mutableStateOf<DownloadItem?>(null) }
    var actingAlbum by remember { mutableStateOf<List<DownloadItem>?>(null) }
    LaunchedEffect(Unit) { g.discover.refreshQueue(); g.discover.watchQueue() }

    val active = queue.filter { it.isActive }
    val groups = remember(active) {
        active.groupBy { d -> d.album?.let { "${d.artist.orEmpty()}\u001F$it\u001F${d.person.orEmpty()}" } ?: "#${d.id}" }.values.toList()
    }
    val failed = queue.filter { it.status == "failed" }.reversed()
    val done = queue.filter { !it.isActive && it.status != "failed" }.reversed()
    val searches = remember(jobs) { g.discover.runningSearches() }
    val copySearches by g.discover.searches.collectAsState()
    val canClear = failed.isNotEmpty() || done.isNotEmpty() || copySearches.values.any { !it.running }

    PaperPage {
        LazyColumn(Modifier.fillMaxSize(), contentPadding = padding) {
            item {
                Row(
                    Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    GrailChip(Icons.AutoMirrored.Filled.ArrowBack, tr("Back"), onBack)
                    Text(
                        tr("Downloads"), fontFamily = Grail.Hand, fontSize = 22.sp, color = LocalGrail.current.text,
                        textAlign = TextAlign.Center, modifier = Modifier.weight(1f),
                    )
                    if (canClear) GrailChip(tr("Clear"), { confirmClear = true })
                    else Spacer(Modifier.width(34.dp))
                }
            }

            if (copySearches.isNotEmpty()) {
                item { PageSection(tr("Searches"), tr("Tap one to pick a copy")) }
                val list = copySearches.values.toList()
                items(list, key = { "s${it.key}" }) { s ->
                    Row(
                        Modifier.fillMaxWidth().clickable { s.track?.let(chooseTrack) ?: s.album?.let(chooseAlbum) }
                            .padding(horizontal = 16.dp, vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                    ) {
                        Icon(if (s.album != null) Icons.Filled.LibraryMusic else Icons.Filled.MusicNote, null,
                            tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(22.dp))
                        Column(Modifier.weight(1f)) {
                            Text(s.title, maxLines = 1, overflow = TextOverflow.Ellipsis, color = LocalGrail.current.text)
                            Text(s.artist, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1)
                        }
                        when {
                            s.running -> CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp, color = Grail.Pink)
                            s.failed != null -> Text(tr("Failed"), style = MaterialTheme.typography.bodySmall, color = Color(0xFFC0392B))
                            s.found == 0 -> Text(tr("Nothing found"), style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant)
                            else -> Text(tr("{0} found", s.found), style = MaterialTheme.typography.bodySmall, color = Grail.Pink)
                        }
                        GrailChip(Icons.Filled.Close, tr("Remove"), { g.discover.forget(s.key) })
                    }
                }
            }

            if (searches.isNotEmpty()) {
                item { PageSection(tr("Looking for the best copy")) }
                items(searches.size) { i ->
                    val (label, job) = searches[i]
                    Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(label, maxLines = 1, overflow = TextOverflow.Ellipsis, color = LocalGrail.current.text)
                            Text(job.message ?: tr("Searching…"), style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1)
                        }
                        CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp, color = Grail.Pink)
                    }
                }
            }

            if (active.isNotEmpty()) {
                item { PageSection(tr("Downloading"), tr("Tap one to cancel it or choose another copy")) }
                groups.forEach { group ->
                    val inAlbum = group.size > 1
                    if (inAlbum) item(key = "ah${group[0].id}") { AlbumDownloadHeader(group) { actingAlbum = group } }
                    items(group, key = { "a${it.id}" }) { d ->
                        DownloadRow(d, inAlbum = inAlbum, modifier = Modifier.padding(start = if (inAlbum) 34.dp else 0.dp)) {
                            actingActive = d
                        }
                    }
                }
            }

            if (failed.isNotEmpty()) {
                item { PageSection(tr("Failed"), tr("Tap one to try again or find it at someone else")) }
                items(failed, key = { "f${it.id}" }) { d ->
                    DownloadRow(d, looking = g.discover.isLookingElsewhere(d)) { actingFailed = d }
                }
                if (failed.size > 1) item {
                    GrailButton(
                        tr("Find all {0} at someone else", failed.size),
                        { failed.filter { it.isSoulseek }.forEach(g.discover::elsewhere) },
                        Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
                    )
                }
            }

            if (done.isNotEmpty()) {
                item { PageSection(tr("Done")) }
                // A finished download in the library plays on a tap, then the ones after it.
                val owned = done.mapNotNull { d -> d.takeIf { it.status == "completed" }?.let { g.discover.inLibrary(it.asTrack) }?.let { d.id to it } }
                items(if (showAllDone) done else done.take(5), key = { "d${it.id}" }) { d ->
                    val mine = owned.indexOfFirst { it.first == d.id }
                    DownloadRow(d, playable = mine >= 0) {
                        if (mine >= 0) {
                            val tracks = owned.map { it.second }.filter { g.player.canPlay(it) }
                            val start = tracks.indexOf(owned[mine].second)
                            if (start >= 0) g.player.play(tracks, startAt = start)
                        }
                    }
                }
                if (done.size > 5) item {
                    Text(
                        if (showAllDone) tr("Show fewer") else tr("Show all {0}", done.size),
                        color = LocalGrail.current.text, style = MaterialTheme.typography.titleMedium,
                        modifier = Modifier.clickable { showAllDone = !showAllDone }.padding(horizontal = 16.dp, vertical = 10.dp),
                    )
                }
                item {
                    Text(
                        tr("Done downloads leave this list after 2 days, failed ones after a week. The music stays in your library."),
                        style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
                    )
                }
            }

            if (queue.isEmpty() && searches.isEmpty() && copySearches.isEmpty()) item {
                Empty(tr("Nothing downloading"), tr("Search the whole catalog. Tap ↓ and Grail gets the best copy into your library."))
            }
        }
    }

    actingActive?.let { d ->
        ChoiceSheet(
            d.title ?: "—",
            d.person?.let { tr("Waiting for {0} to send it.", it) } ?: tr("Waiting for its turn."),
            listOfNotNull(
                if (d.isSoulseek) Choice(tr("Find it at someone else")) { g.discover.switchCopy(d) } else null,
                Choice(tr("Choose a copy…")) { g.discover.cancel(listOf(d)) { chooseTrack(d.asTrack) } },
                Choice(tr("Cancel download"), destructive = true) { g.discover.cancel(listOf(d)) },
            ),
        ) { actingActive = null }
    }
    actingAlbum?.let { items ->
        val first = items[0]
        ChoiceSheet(
            first.album ?: "—",
            first.person?.let { tr("{0} tracks wait for {1} to send them.", items.size, it) } ?: tr("{0} tracks", items.size),
            listOf(
                Choice(tr("Choose another copy of the album…")) {
                    g.discover.cancel(items) { chooseAlbum(CatalogAlbum(name = first.album ?: "", artist = first.artist ?: "")) }
                },
                Choice(tr("Cancel the album"), destructive = true) { g.discover.cancel(items) },
            ),
        ) { actingAlbum = null }
    }
    actingFailed?.let { d ->
        ChoiceSheet(
            d.title ?: "—",
            d.error ?: tr("The download failed."),
            listOfNotNull(
                Choice(d.person?.let { tr("Try {0} again", it) } ?: tr("Try again")) { g.discover.retry(d) },
                if (d.isSoulseek) Choice(tr("Find it at someone else")) { g.discover.elsewhere(d) } else null,
                Choice(tr("Choose a copy…")) { chooseTrack(d.asTrack) },
                Choice(tr("Remove from the list"), destructive = true) { g.discover.remove(d) },
            ),
        ) { actingFailed = null }
    }
    if (confirmClear) {
        ChoiceSheet(
            tr("Clear the finished and failed downloads from this list?"),
            tr("The music stays in your library."),
            listOf(Choice(tr("Clear list"), destructive = true) { g.discover.clearFinished() }),
        ) { confirmClear = false }
    }
}

/** The album a group of downloads belongs to; tapping it opens the album's choices. */
@Composable
private fun AlbumDownloadHeader(items: List<DownloadItem>, onClick: () -> Unit) {
    val first = items[0]
    val me = GrailApp.graph.connectivity.user.collectAsState().value?.username
    Row(
        Modifier.fillMaxWidth().clickable(onClick = onClick).padding(horizontal = 16.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Icon(Icons.Filled.LibraryMusic, null, tint = Grail.Pink, modifier = Modifier.size(22.dp))
        Column(Modifier.weight(1f)) {
            Text(first.album ?: "—", fontFamily = Grail.Hand, fontSize = 19.sp, color = LocalGrail.current.text, maxLines = 1,
                overflow = TextOverflow.Ellipsis)
            Text(
                listOfNotNull(first.artist, tr("Album"), tr("{0} tracks", items.size), first.person?.let { tr("from {0}", it) }, first.askedBy(me))
                    .joinToString(" · "),
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            // What this copy is: its quality, its size, how the person sends.
            Text(copyLine(items), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1, overflow = TextOverflow.Ellipsis)
            // Waiting in that person's queue: another copy is for the whole album (⋯).
            items.firstOrNull { it.waitingOn != null }?.let { w ->
                Text(
                    w.queuePlace?.let { tr("In {0}'s queue, place {1} · tap for another copy of the album", w.waitingOn, it) }
                        ?: tr("In {0}'s queue · tap for another copy of the album", w.waitingOn),
                    style = MaterialTheme.typography.labelSmall, color = Grail.Pink, maxLines = 2,
                )
            }
        }
        GrailChip(Icons.Filled.MoreHoriz, null, onClick)
    }
}

/** One download: title, artist · album · format, its error if it failed, progress or status on the right. */
@Composable
private fun DownloadRow(
    d: DownloadItem,
    modifier: Modifier = Modifier,
    looking: Boolean = false,
    inAlbum: Boolean = false,
    /** Finished and in the library: a tap plays it. */
    playable: Boolean = false,
    onClick: () -> Unit,
) {
    Row(
        Modifier.fillMaxWidth().clickable(enabled = !looking, onClick = onClick).then(modifier)
            .padding(horizontal = 16.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Column(Modifier.weight(1f)) {
            Text(d.title ?: "—", fontFamily = Grail.Hand, fontSize = 17.sp, color = LocalGrail.current.text, maxLines = 1,
                overflow = TextOverflow.Ellipsis)
            val me = GrailApp.graph.connectivity.user.collectAsState().value?.username
            val line = (if (inAlbum) listOf(d.quality, d.size?.let(::byteSize))
                else listOf(d.artist, d.album, d.quality, d.size?.takeIf { d.isActive }?.let(::byteSize), d.askedBy(me)))
                .filterNotNull().joinToString(" · ")
            if (line.isNotEmpty()) Text(line, style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (d.status == "failed") d.error?.let {
                Text(it, style = MaterialTheme.typography.labelSmall, color = Color(0xFFC0392B), maxLines = 2)
            } else if (d.isActive && !inAlbum && d.waitingOn != null) {
                Text(
                    d.queuePlace?.let { tr("In {0}'s queue, place {1} · tap for another copy", d.waitingOn, it) }
                        ?: tr("In {0}'s queue · tap for another copy", d.waitingOn),
                    style = MaterialTheme.typography.labelSmall, color = Grail.Pink, maxLines = 2,
                )
            }
        }
        val p = d.progress ?: 0.0
        when {
            looking -> CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp, color = Grail.Pink)
            d.isActive && p > 0 -> LinearProgressIndicator(
                progress = { (p.coerceAtMost(100.0) / 100).toFloat() }, modifier = Modifier.width(60.dp), color = Grail.Pink,
            )
            d.isActive -> Text(tr("Waiting"), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            d.status == "failed" -> GrailChip(Icons.Filled.Refresh, tr("Retry"), onClick)
            d.status == "completed" -> Icon(if (playable) Icons.Filled.PlayCircle else Icons.Filled.CheckCircle, null, tint = Grail.Shell)
            else -> Text(d.status.replaceFirstChar { it.uppercase() }, style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

/** "412 MB", "1.2 MB/s". */
private fun byteSize(n: Long): String = when {
    n >= 1_000_000_000 -> String.format(java.util.Locale.US, "%.1f GB", n / 1e9)
    n >= 1_000_000 -> String.format(java.util.Locale.US, "%.1f MB", n / 1e6)
    n >= 1_000 -> "${n / 1000} KB"
    else -> "$n B"
}

/** "FLAC 24/96 · 412 MB · 1.2 MB/s · free slot": a copy on its way. */
private fun copyLine(items: List<DownloadItem>): String {
    val qualities = items.mapNotNull { it.quality }.toSet()
    val total = items.mapNotNull { it.size }.sum()
    val parts = mutableListOf<String>()
    if (qualities.size == 1) parts += qualities.first() else if (qualities.isNotEmpty()) parts += tr("mixed quality")
    if (total > 0) parts += byteSize(total)
    items.firstNotNullOfOrNull { it.peer }?.let { p ->
        p.speed?.takeIf { it > 0 }?.let { parts += tr("{0}/s", byteSize(it)) }
        if (p.freeSlot == true) parts += tr("free slot")
        else p.queueLength?.takeIf { it > 0 }?.let { parts += tr("{0} waiting there", it) }
    }
    return parts.joinToString(" · ")
}
