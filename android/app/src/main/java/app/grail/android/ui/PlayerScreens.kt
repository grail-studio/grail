@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)

package app.grail.android.ui

import androidx.compose.foundation.background
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.material.icons.filled.DragHandle
import androidx.compose.ui.zIndex
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.ui.unit.sp
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.KeyboardArrowUp
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.Lyrics
import androidx.compose.material.icons.filled.Radio
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.FavoriteBorder
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material.icons.filled.FastForward
import androidx.compose.material.icons.filled.FastRewind
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Repeat
import androidx.compose.material.icons.filled.RepeatOne
import androidx.compose.material.icons.filled.Shuffle
import androidx.compose.material.icons.filled.SkipNext
import androidx.compose.material.icons.filled.SkipPrevious
import androidx.compose.material.icons.filled.Speaker
import androidx.compose.material.icons.filled.PhoneAndroid
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Slider
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.media3.common.Player
import app.grail.android.GrailApp
import app.grail.android.core.Speaker
import app.grail.android.core.formatTime
import kotlinx.coroutines.launch
import app.grail.android.core.tr

/** The small deck above the tabs: the tape playing, play/pause, next. Tap to open Now Playing. */
@Composable
fun MiniPlayer(onOpen: () -> Unit) {
    val g = GrailApp.graph
    val st by g.player.state.collectAsState()
    val clock by g.player.clock.collectAsState()
    val t = st.current ?: return
    val shape = RoundedCornerShape(14.dp)
    Column(
        Modifier
            .fillMaxWidth()
            .padding(horizontal = 8.dp, vertical = 4.dp)
            .background(LocalGrail.current.card, shape)
            .border(1.5.dp, Grail.Ink.copy(alpha = 0.5f), shape)
            .clickable(onClick = onOpen),
    ) {
        Row(Modifier.padding(8.dp), verticalAlignment = Alignment.CenterVertically) {
            Cassette(st.isPlaying, if (clock.duration > 0) (clock.position / clock.duration).toFloat() else 0f, Modifier.width(64.dp))
            Spacer(Modifier.width(10.dp))
            Column(Modifier.weight(1f)) {
                Text(t.displayTitle, maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text(
                    st.remote?.let { tr("On {0}", it) } ?: t.artist, maxLines = 1, overflow = TextOverflow.Ellipsis,
                    style = MaterialTheme.typography.bodySmall,
                    color = if (st.remote != null) Grail.Pink else MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            IconButton(onClick = g.player::toggle) {
                Icon(if (st.isPlaying) Icons.Filled.Pause else Icons.Filled.PlayArrow, if (st.isPlaying) tr("Pause") else tr("Play"))
            }
            IconButton(onClick = g.player::next) { Icon(Icons.Filled.SkipNext, tr("Next")) }
        }
        if (clock.duration > 0) {
            LinearProgressIndicator(
                progress = { (clock.position / clock.duration).toFloat().coerceIn(0f, 1f) },
                modifier = Modifier.fillMaxWidth().height(2.dp).padding(horizontal = 12.dp),
                color = Grail.Pink, trackColor = Color.Transparent,
            )
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun NowPlayingSheet(nav: Nav, onDismiss: () -> Unit) {
    val g = GrailApp.graph
    val st by g.player.state.collectAsState()
    val clock by g.player.clock.collectAsState()
    val snap by g.library.snapshot.collectAsState()
    val scope = rememberCoroutineScope()
    var seeking by remember { mutableStateOf<Float?>(null) }
    var speakers by remember { mutableStateOf(false) }
    // Up next drag: which row is held, how far it moved, a row's height.
    var dragFrom by remember { mutableStateOf(-1) }
    var dragBy by remember { mutableStateOf(0f) }
    var rowHeight by remember { mutableStateOf(1f) }
    var showLyrics by remember { mutableStateOf(false) }
    val sheet = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = sheet, containerColor = LocalGrail.current.paper) {
        val t = st.current
        LazyColumn(Modifier.fillMaxWidth()) {
            item {
                Column(Modifier.fillMaxWidth().padding(horizontal = 24.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                    Row(Modifier.fillMaxWidth().padding(bottom = 8.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        GrailChip(Icons.Filled.KeyboardArrowDown, tr("Minimize"), onDismiss)
                        RadioChip()
                        JamChip()
                        Spacer(Modifier.weight(1f))
                        if (t != null) GrailChip(Icons.Filled.Lyrics, tr("Lyrics"), { showLyrics = !showLyrics }, active = showLyrics)
                        GrailChip(Icons.Filled.Speaker, tr("Play on a speaker"), { speakers = true }, active = st.remote != null)
                    }
                    if (showLyrics && t != null) LyricsPanel(t.id, clock.position, Modifier.fillMaxWidth())
                    else CassetteDeck(
                        t, st.isPlaying, if (clock.duration > 0) (clock.position / clock.duration).toFloat() else 0f,
                        onTap = { g.player.toggle() },
                    )
                    Spacer(Modifier.height(12.dp))
                    if (t == null) {
                        Text(tr("Nothing playing"), style = MaterialTheme.typography.titleLarge)
                        return@Column
                    }
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Cover(coverOf(t), 56.dp)
                        Spacer(Modifier.width(12.dp))
                        Column(Modifier.weight(1f)) {
                            Text(t.displayTitle, style = MaterialTheme.typography.titleLarge, maxLines = 2, overflow = TextOverflow.Ellipsis)
                            Text(
                                t.artist, color = Grail.Pink, maxLines = 1,
                                modifier = Modifier.clickable { onDismiss(); nav.artist(t.displayAlbumArtist) },
                            )
                            if (t.album.isNotEmpty()) Text(
                                t.album, style = MaterialTheme.typography.bodySmall, maxLines = 1,
                                modifier = Modifier.clickable { onDismiss(); nav.album(t.albumKey) },
                            )
                        }
                        IconButton(onClick = {
                            scope.launch { runCatching { g.library.toggleLike(t) }.onFailure { g.player.say(tr("Liking needs the server")) } }
                        }) {
                            val liked = t.id in snap.liked
                            Icon(if (liked) Icons.Filled.Favorite else Icons.Filled.FavoriteBorder, if (liked) tr("Unlike") else tr("Like"), tint = Grail.Pink)
                        }
                    }
                    Slider(
                        value = seeking ?: clock.position.toFloat(),
                        onValueChange = { seeking = it },
                        onValueChangeFinished = { seeking?.let { g.player.seek(it.toDouble()) }; seeking = null },
                        valueRange = 0f..clock.duration.toFloat().coerceAtLeast(1f),
                    )
                    Row(Modifier.fillMaxWidth()) {
                        Text(formatTime((seeking ?: clock.position.toFloat()).toDouble()), style = MaterialTheme.typography.bodySmall)
                        Spacer(Modifier.weight(1f))
                        Text(formatTime(clock.duration), style = MaterialTheme.typography.bodySmall)
                    }
                    Row(
                        Modifier.fillMaxWidth().padding(vertical = 8.dp),
                        horizontalArrangement = Arrangement.SpaceEvenly,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        IconButton(onClick = g.player::toggleShuffle) {
                            Icon(Icons.Filled.Shuffle, tr("Shuffle"), tint = if (st.shuffle) Grail.Pink else MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        IconButton(onClick = g.player::previous) { Icon(Icons.Filled.FastRewind, tr("Previous"), Modifier.size(34.dp), tint = LocalGrail.current.text) }
                        Key(onClick = g.player::toggle, size = 68.dp) {
                            Icon(
                                if (st.isPlaying) Icons.Filled.Pause else Icons.Filled.PlayArrow,
                                if (st.isPlaying) tr("Pause") else tr("Play"), tint = Grail.Ink, modifier = Modifier.size(36.dp),
                            )
                        }
                        IconButton(onClick = g.player::next) { Icon(Icons.Filled.FastForward, tr("Next"), Modifier.size(34.dp), tint = LocalGrail.current.text) }
                        IconButton(onClick = g.player::cycleRepeat, enabled = st.remote == null) {
                            Icon(
                                if (st.repeat == Player.REPEAT_MODE_ONE) Icons.Filled.RepeatOne else Icons.Filled.Repeat, tr("Repeat"),
                                tint = if (st.repeat != Player.REPEAT_MODE_OFF) Grail.Pink else MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    if (st.remote != null) {
                        Text(tr("Playing on {0}", st.remote), color = Grail.Pink)
                        // Sent when the finger lifts: one command per movement
                        // flooded the server and the phone with snapshots.
                        var level by remember { mutableStateOf<Float?>(null) }
                        Slider(
                            value = level ?: st.volume.toFloat(),
                            onValueChange = { level = it },
                            onValueChangeFinished = { level?.let { g.player.setRemoteVolume(it.toDouble()) }; level = null },
                            valueRange = 0f..1f,
                        )
                    }
                    TextButton(onClick = { speakers = true }) {
                        Icon(Icons.Filled.Speaker, null); Spacer(Modifier.width(6.dp))
                        Text(if (st.remote != null) tr("Speakers · {0}", st.remote) else tr("Play on a speaker"))
                    }
                }
            }
            if (st.upNext.isNotEmpty()) {
                item {
                    Row(Modifier.fillMaxWidth().padding(end = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                        PageSection(tr("Next in queue"), modifier = Modifier.weight(1f))
                        if (st.upNext.any { !g.player.isRadioPick(it.id) }) GrailChip(tr("Clear"), { g.player.clearUpNext() })
                    }
                }
                itemsIndexed(st.upNext, key = { i, q -> "n$i-${q.id}" }) { i, q ->
                    Column {
                    // Where the radio's picks begin (they come last): a heading over them.
                    if (g.player.isRadioPick(q.id) && (i == 0 || !g.player.isRadioPick(st.upNext[i - 1].id))) {
                        Text(tr("Next from the radio"), style = MaterialTheme.typography.titleMedium,
                            modifier = Modifier.padding(start = 16.dp, top = 14.dp, bottom = 4.dp))
                    }
                    val index = st.index + 1 + i
                    val count = st.upNext.size
                    // Where the held row would land, and how the others make room for it.
                    val target = if (dragFrom < 0) -1 else (dragFrom + kotlin.math.round(dragBy / rowHeight).toInt()).coerceIn(0, count - 1)
                    val shift = when {
                        dragFrom < 0 || i == dragFrom -> 0f
                        i in (dragFrom + 1)..target -> -rowHeight
                        i in target until dragFrom -> rowHeight
                        else -> 0f
                    }
                    val slide by animateFloatAsState(shift, label = "queue")
                    Row(
                        Modifier.fillMaxWidth()
                            .onSizeChanged { rowHeight = it.height.toFloat().coerceAtLeast(1f) }
                            .zIndex(if (i == dragFrom) 1f else 0f)
                            .graphicsLayer {
                                translationY = if (i == dragFrom) dragBy else slide
                                shadowElevation = if (i == dragFrom) 8f else 0f
                            }
                            .background(if (i == dragFrom) LocalGrail.current.card else Color.Transparent)
                            .clickable { g.player.jump(index) }
                            .padding(horizontal = 16.dp, vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Cover(coverOf(q), 40.dp)
                        Spacer(Modifier.width(10.dp))
                        Column(Modifier.weight(1f)) {
                            Text(q.displayTitle, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Text(q.artist, maxLines = 1, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        IconButton(onClick = { g.player.removeAt(index) }) { Icon(Icons.Filled.Close, tr("Remove")) }
                        // Hold the handle (or long-press it) and drag to change the order.
                        Icon(
                            Icons.Filled.DragHandle, tr("Drag to reorder"),
                            Modifier.padding(start = 4.dp).size(28.dp).pointerInput(i, count) {
                                detectDragGestures(
                                    onDragStart = { dragFrom = i; dragBy = 0f },
                                    onDrag = { change, amount -> change.consume(); dragBy += amount.y },
                                    onDragEnd = {
                                        val to = (dragFrom + kotlin.math.round(dragBy / rowHeight).toInt()).coerceIn(0, count - 1)
                                        if (dragFrom >= 0 && to != dragFrom) g.player.move(st.index + 1 + dragFrom, st.index + 1 + to)
                                        dragFrom = -1; dragBy = 0f
                                    },
                                    onDragCancel = { dragFrom = -1; dragBy = 0f },
                                )
                            },
                            tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    }
                }
            }
            item { Spacer(Modifier.height(24.dp)) }
        }
    }
    if (speakers) SpeakersDialog { speakers = false }
}

/**
 * Where it plays (iOS OutputPicker): this phone, the speakers this person may
 * use (in a jam, the host's too), each with what it's doing.
 */
@androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SpeakersDialog(onDismiss: () -> Unit) {
    val g = GrailApp.graph
    val st by g.player.state.collectAsState()
    val jam by g.jam.state.collectAsState()
    // The app's scope, not the sheet's: picking closes the sheet, and that
    // cancelled the request half way (the music stayed on the phone).
    val scope = g.scope
    var list by remember { mutableStateOf<List<Speaker>?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf<Speaker?>(null) }
    androidx.compose.runtime.LaunchedEffect(Unit) {
        runCatching { g.api.speakers(st.jamRoom ?: "me") }.onSuccess { list = it }.onFailure { error = it.message ?: tr("Speakers need the server") }
    }
    val inJam = st.jamRoom != null
    val canPick = !inJam || jam.joined?.canPick != false
    fun detail(s: Speaker): String = when {
        !s.online -> tr("Offline")
        s.here == true && inJam -> tr("Playing this jam")
        st.remoteId == s.id -> tr("Playing your music")
        s.playingFor != null -> tr("Playing for {0}", s.playingFor)
        else -> tr("Ready")
    }
    ModalBottomSheet(onDismissRequest = onDismiss, containerColor = LocalGrail.current.paper) {
        Column(Modifier.fillMaxWidth().padding(bottom = 24.dp)) {
            Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(tr("Play on"), fontFamily = Grail.Hand, fontSize = 24.sp, color = LocalGrail.current.text, modifier = Modifier.weight(1f))
                GrailChip(tr("Done"), onDismiss)
            }
            if (inJam) {
                Text(
                    if (canPick) tr("Choose where it plays for everyone.")
                    else tr("The host chooses where it plays. Leave the jam to play your own music here or on a speaker."),
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(horizontal = 16.dp, vertical = 6.dp),
                )
            }
            OutputRow(Icons.Filled.PhoneAndroid, if (inJam) tr("Leave the jam") else tr("This phone"), null, st.remote == null) {
                onDismiss(); if (inJam) g.jam.leave() else scope.launch { g.player.playHere() }
            }
            PageSection(tr("Speakers"))
            when {
                error != null -> Text(error!!, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(horizontal = 16.dp))
                list == null -> Row(Modifier.padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                    androidx.compose.material3.CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp, color = Grail.Pink)
                    Text(tr("Looking for speakers…"), modifier = Modifier.padding(start = 10.dp), color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                list!!.isEmpty() -> Text(tr("No speakers on your server."), style = MaterialTheme.typography.bodySmall,
                    modifier = Modifier.padding(horizontal = 16.dp))
            }
            list?.forEach { s ->
                OutputRow(Icons.Filled.Speaker, s.name.ifEmpty { s.id }, detail(s), st.remoteId == s.id || (inJam && s.here == true),
                    enabled = s.online && canPick) {
                    if (s.busyWith != null && s.here != true) busy = s
                    else { onDismiss(); scope.launch { g.player.playOn(s) } }
                }
            }
        }
    }
    busy?.let { s ->
        ChoiceSheet(
            tr("{0} is listening on {1}", s.busyWith ?: tr("Someone"), s.name),
            tr("In a jam you share one queue and both control it. Your own queue waits until you leave."),
            listOfNotNull(
                if (!inJam) Choice(s.busyWith?.let { tr("Join {0}'s jam", it) } ?: tr("Join their jam")) { onDismiss(); g.jam.join(s) } else null,
                Choice(tr("Stop their music, play mine"), destructive = true) { onDismiss(); scope.launch { g.player.playOn(s, take = true) } },
            ),
        ) { busy = null }
    }
}

@Composable
private fun OutputRow(icon: androidx.compose.ui.graphics.vector.ImageVector, name: String, detail: String?, selected: Boolean,
                      enabled: Boolean = true, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().clickable(enabled = enabled, onClick = onClick).padding(horizontal = 16.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(icon, null, tint = if (selected) Grail.Pink else MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(24.dp))
        Column(Modifier.weight(1f).padding(start = 12.dp)) {
            Text(name, color = if (enabled) LocalGrail.current.text else MaterialTheme.colorScheme.onSurfaceVariant)
            detail?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
        }
        if (selected) Icon(Icons.Filled.Check, null, tint = Grail.Pink)
    }
}

/**
 * The words of what's playing, where the cassette was (iOS LyricsView): the
 * sung line inked and kept in view; − / + nudge them when they come early or
 * late, and "Search again" looks everywhere once more.
 */
@androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
@Composable
fun LyricsPanel(trackId: Int, position: Double, modifier: Modifier = Modifier) {
    val g = GrailApp.graph
    val entries by g.lyrics.entries.collectAsState()
    androidx.compose.runtime.LaunchedEffect(trackId) { g.lyrics.load(trackId) }
    val l = entries[trackId]
    val list = androidx.compose.foundation.lazy.rememberLazyListState()
    val current = l?.currentLine(position)
    androidx.compose.runtime.LaunchedEffect(current) {
        if (current != null) list.animateScrollToItem((current - 2).coerceAtLeast(0))
    }
    Column(modifier) {
        androidx.compose.foundation.layout.Box(Modifier.fillMaxWidth().height(340.dp)) {
            when {
                l == null || (!l.hasText && !l.isFinal) -> Column(
                    Modifier.fillMaxSize(), horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.Center,
                ) {
                    androidx.compose.material3.CircularProgressIndicator(color = Grail.Pink)
                    Text(tr("Looking for the words…"), style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 8.dp))
                }
                l.status == "instrumental" -> Empty(tr("Instrumental"), tr("No words in this one."))
                !l.hasText -> Empty(tr("No lyrics found"), tr("Try Search again: it looks everywhere, Soulseek too."))
                else -> LazyColumn(Modifier.fillMaxSize(), state = list) {
                    itemsIndexed(l.lines) { i, line ->
                        val sung = current != null && i <= current
                        Text(
                            line.text.ifEmpty { "♪" },
                            fontFamily = Grail.Hand,
                            fontSize = if (i == current) 24.sp else 20.sp,
                            color = when {
                                !l.synced -> LocalGrail.current.text
                                i == current -> Grail.Pink
                                sung -> LocalGrail.current.text
                                else -> LocalGrail.current.text.copy(alpha = 0.45f)
                            },
                            modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp)
                                .clickable(enabled = l.synced && line.t != null) {
                                    line.t?.let { g.player.seek((it + l.userOffsetMs / 1000.0).coerceAtLeast(0.0)) }
                                },
                        )
                    }
                }
            }
        }
        Row(Modifier.fillMaxWidth().padding(top = 8.dp), verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (l?.synced == true) {
                GrailChip(tr("−0.25 s"), { g.lyrics.nudge(trackId, -250) })
                Text("%+.2f s".format((l.userOffsetMs) / 1000.0), style = MaterialTheme.typography.bodySmall)
                GrailChip(tr("+0.25 s"), { g.lyrics.nudge(trackId, 250) })
            }
            Spacer(Modifier.weight(1f))
            GrailChip(tr("Search again"), { g.lyrics.refresh(trackId) })
        }
        l?.source?.let {
            Text(tr("Words from {0}", it), style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 4.dp))
        }
    }
}

/** The radio key (iOS RadioMenu): pink while on; tap to pick what it plays from, or turn it off. */
@androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
@Composable
fun RadioChip() {
    val g = GrailApp.graph
    val st by g.player.state.collectAsState()
    var open by remember { mutableStateOf(false) }
    GrailChip(Icons.Filled.Radio, tr("Radio"), { open = true }, active = st.radio != null)
    if (open) {
        val sources = if (st.remote != null) listOf(app.grail.android.player.RadioSource.LIBRARY, app.grail.android.player.RadioSource.LIKED)
            else app.grail.android.player.RadioSource.entries
        ChoiceSheet(
            tr("Radio"),
            tr("When the queue runs out, it keeps playing: what you haven't heard in a while first."),
            sources.map { s -> Choice((if (st.radio == s) "✓ " else "") + s.title) { g.player.setRadio(s) } } +
                listOfNotNull(if (st.radio != null) Choice(tr("Radio off"), destructive = true) { g.player.setRadio(null) } else null),
        ) { open = false }
    }
}
