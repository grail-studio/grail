@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)

package app.grail.android.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.FavoriteBorder
import androidx.compose.material.icons.filled.Pause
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
    val sheet = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = sheet, containerColor = LocalGrail.current.paper) {
        val t = st.current
        LazyColumn(Modifier.fillMaxWidth()) {
            item {
                Column(Modifier.fillMaxWidth().padding(horizontal = 24.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                    Cassette(st.isPlaying, if (clock.duration > 0) (clock.position / clock.duration).toFloat() else 0f, Modifier.fillMaxWidth())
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
                        IconButton(onClick = g.player::previous) { Icon(Icons.Filled.SkipPrevious, tr("Previous"), Modifier.size(32.dp)) }
                        Key(onClick = g.player::toggle, size = 68.dp) {
                            Icon(
                                if (st.isPlaying) Icons.Filled.Pause else Icons.Filled.PlayArrow,
                                if (st.isPlaying) tr("Pause") else tr("Play"), tint = Grail.Ink, modifier = Modifier.size(36.dp),
                            )
                        }
                        IconButton(onClick = g.player::next) { Icon(Icons.Filled.SkipNext, tr("Next"), Modifier.size(32.dp)) }
                        IconButton(onClick = g.player::cycleRepeat, enabled = st.remote == null) {
                            Icon(
                                if (st.repeat == Player.REPEAT_MODE_ONE) Icons.Filled.RepeatOne else Icons.Filled.Repeat, tr("Repeat"),
                                tint = if (st.repeat != Player.REPEAT_MODE_OFF) Grail.Pink else MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    if (st.remote != null) {
                        Text(tr("Playing on {0}", st.remote), color = Grail.Pink)
                        Slider(
                            value = st.volume.toFloat(),
                            onValueChange = { g.player.setRemoteVolume(it.toDouble()) },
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
                    Text(tr("Up next"), style = MaterialTheme.typography.titleMedium, modifier = Modifier.padding(16.dp, 12.dp, 16.dp, 4.dp))
                }
                itemsIndexed(st.upNext, key = { i, q -> "n$i-${q.id}" }) { i, q ->
                    val index = st.index + 1 + i
                    Row(
                        Modifier.fillMaxWidth().clickable { g.player.jump(index) }.padding(horizontal = 16.dp, vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Cover(coverOf(q), 40.dp)
                        Spacer(Modifier.width(10.dp))
                        Column(Modifier.weight(1f)) {
                            Text(q.displayTitle, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Text(q.artist, maxLines = 1, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        IconButton(onClick = { g.player.removeAt(index) }) { Icon(Icons.Filled.Close, tr("Remove")) }
                    }
                }
            }
            item { Spacer(Modifier.height(24.dp)) }
        }
    }
    if (speakers) SpeakersDialog { speakers = false }
}

/** Speakers this person may use, and "This phone" to take the music back. */
@Composable
fun SpeakersDialog(onDismiss: () -> Unit) {
    val g = GrailApp.graph
    val st by g.player.state.collectAsState()
    // The app's scope, not the dialog's: picking closes the dialog, and that
    // cancelled the request half way (the music stayed on the phone).
    val scope = g.scope
    var list by remember { mutableStateOf<List<Speaker>?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf<Speaker?>(null) }
    androidx.compose.runtime.LaunchedEffect(Unit) {
        runCatching { g.api.speakers() }.onSuccess { list = it }.onFailure { error = it.message ?: tr("Speakers need the server") }
    }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(tr("Play on")) },
        text = {
            Column {
                Row(
                    Modifier.fillMaxWidth().clickable { onDismiss(); scope.launch { g.player.playHere() } }.padding(vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Icon(Icons.Filled.PhoneAndroid, null); Spacer(Modifier.width(10.dp))
                    Text(tr("This phone"), color = if (st.remote == null) Grail.Pink else MaterialTheme.colorScheme.onSurface)
                }
                when {
                    error != null -> Text(error!!, style = MaterialTheme.typography.bodySmall)
                    list == null -> LinearProgressIndicator(Modifier.fillMaxWidth())
                    list!!.isEmpty() -> Text(tr("No speakers on your server."), style = MaterialTheme.typography.bodySmall)
                }
                list?.forEach { s ->
                    Row(
                        Modifier.fillMaxWidth().clickable(enabled = s.online) {
                            if (s.busyWith != null && s.here != true) busy = s
                            else { onDismiss(); scope.launch { g.player.playOn(s) } }
                        }.padding(vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Icon(Icons.Filled.Speaker, null); Spacer(Modifier.width(10.dp))
                        Column {
                            Text(s.name.ifEmpty { s.id }, color = if (st.remote == s.name) Grail.Pink else MaterialTheme.colorScheme.onSurface)
                            val note = when {
                                !s.online -> tr("Offline")
                                s.busyWith != null -> tr("{0} is listening", s.busyWith)
                                else -> null
                            }
                            note?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                        }
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text(tr("Close")) } },
    )
    busy?.let { s ->
        AlertDialog(
            onDismissRequest = { busy = null },
            title = { Text(tr("{0} is listening on {1}", s.busyWith, s.name)) },
            text = { Text(tr("Play your music there instead? Their music stops."), textAlign = TextAlign.Start) },
            confirmButton = {
                TextButton(onClick = { busy = null; onDismiss(); scope.launch { g.player.playOn(s, take = true) } }) { Text(tr("Play anyway")) }
            },
            dismissButton = { TextButton(onClick = { busy = null }) { Text(tr("Cancel")) } },
        )
    }
}
