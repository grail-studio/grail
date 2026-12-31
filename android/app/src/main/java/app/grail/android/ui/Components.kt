@file:OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)

package app.grail.android.ui

import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CloudDone
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.MusicNote
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.media3.common.util.UnstableApi
import app.grail.android.GrailApp
import app.grail.android.R
import app.grail.android.core.Track
import app.grail.android.core.formatTime
import coil.compose.AsyncImage
import kotlinx.coroutines.launch
import androidx.compose.ui.unit.sp
import androidx.compose.ui.graphics.Color
import app.grail.android.core.tr

/** A cover from the server, or a note on the cassette blue when there is none. */
@Composable
fun Cover(url: String?, size: Dp, modifier: Modifier = Modifier, corner: Dp = 6.dp) {
    Box(
        modifier
            .size(size)
            .clip(RoundedCornerShape(corner))
            .background(Grail.Shell),
        contentAlignment = Alignment.Center,
    ) {
        Icon(Icons.Filled.MusicNote, null, tint = Grail.Window.copy(alpha = 0.8f), modifier = Modifier.size(size * 0.45f))
        if (url != null) {
            AsyncImage(url, null, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
        }
        // The ink line round every cover (iOS CoverView).
        if (corner > 0.dp) Box(Modifier.fillMaxSize().border(1.dp, Grail.Ink.copy(alpha = 0.85f), RoundedCornerShape(corner)))
    }
}

@androidx.annotation.OptIn(UnstableApi::class)
fun coverOf(t: Track?): String? = t?.let { GrailApp.graph.api.coverUrl(it) }

/** What a track menu can do; null hides the item. */
class TrackActions(
    val playNext: ((Track) -> Unit)? = null,
    val enqueue: ((Track) -> Unit)? = null,
    val addToPlaylist: ((Track) -> Unit)? = null,
    val removeFromPlaylist: ((Track) -> Unit)? = null,
    val openAlbum: ((Track) -> Unit)? = null,
    val openArtist: ((Track) -> Unit)? = null,
    val info: ((Track) -> Unit)? = null,
    val similar: ((Track) -> Unit)? = null,
)

@androidx.annotation.OptIn(UnstableApi::class)
@Composable
fun TrackRow(
    track: Track,
    playing: Boolean,
    actions: TrackActions,
    showCover: Boolean = true,
    number: Int? = null,
    onClick: () -> Unit,
) {
    val g = GrailApp.graph
    val saved by g.saves.saved.collectAsState()
    val progress by g.saves.progress.collectAsState()
    val snapshot by g.library.snapshot.collectAsState()
    val scope = rememberCoroutineScope()
    var menu by remember { mutableStateOf(false) }
    val playable = g.player.canPlay(track)
    val me by g.connectivity.user.collectAsState()
    var deleting by remember { mutableStateOf(false) }
    // Swipe right: play next; left: save on the phone or remove it (as iOS).
    // The row springs back: the swipe only triggers the action.
    val swipe = androidx.compose.material3.rememberSwipeToDismissBoxState(confirmValueChange = { v ->
        when (v) {
            androidx.compose.material3.SwipeToDismissBoxValue.StartToEnd -> if (playable) actions.playNext?.invoke(track)
            androidx.compose.material3.SwipeToDismissBoxValue.EndToStart ->
                if (track.id in saved) g.saves.remove(listOf(track.id)) else if (playable) g.saves.save(listOf(track))
            else -> {}
        }
        false
    })
    androidx.compose.material3.SwipeToDismissBox(
        swipe,
        enableDismissFromStartToEnd = playable && actions.playNext != null,
        backgroundContent = {
            val toRight = swipe.dismissDirection == androidx.compose.material3.SwipeToDismissBoxValue.StartToEnd
            val label = if (toRight) tr("Play next") else if (track.id in saved) tr("Remove from phone") else tr("Save on phone")
            Box(
                Modifier.fillMaxSize().background(if (toRight) Grail.Pink else Grail.Ink).padding(horizontal = 20.dp),
                contentAlignment = if (toRight) Alignment.CenterStart else Alignment.CenterEnd,
            ) { Text(label, fontFamily = Grail.Hand, fontSize = 18.sp, color = if (toRight) Grail.Ink else Grail.Window) }
        },
    ) {
    Row(
        Modifier
            .fillMaxWidth()
            .background(LocalGrail.current.paper)
            .combinedClickable(onClick = onClick, onLongClick = { menu = true })
            .padding(horizontal = 16.dp, vertical = 6.dp)
            .alpha(if (playable) 1f else 0.45f),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (showCover) {
            Cover(coverOf(track), 48.dp)
            Spacer(Modifier.width(12.dp))
        } else if (number != null) {
            Text("$number", Modifier.width(32.dp), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        Column(Modifier.weight(1f)) {
            Text(
                track.displayTitle, maxLines = 1, overflow = TextOverflow.Ellipsis,
                fontWeight = if (playing) FontWeight.Bold else FontWeight.Normal,
                color = if (playing) Grail.Pink else MaterialTheme.colorScheme.onSurface,
            )
            Text(
                listOf(track.artist, track.album).filter { it.isNotEmpty() }.joinToString(" · "),
                maxLines = 1, overflow = TextOverflow.Ellipsis,
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        if (track.id in snapshot.liked) Icon(Icons.Filled.Favorite, tr("Liked"), tint = Grail.Pink, modifier = Modifier.size(16.dp))
        when {
            track.id in saved -> Icon(Icons.Filled.CloudDone, tr("Saved"), tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(start = 6.dp).size(16.dp))
            track.id in progress -> CircularProgressIndicator(progress = { progress[track.id] ?: 0f }, modifier = Modifier.padding(start = 6.dp).size(14.dp), strokeWidth = 2.dp)
        }
        if (track.duration > 0) {
            Text(formatTime(track.duration), Modifier.padding(start = 8.dp), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        Box {
            IconButton(onClick = { menu = true }) { Icon(Icons.Filled.MoreVert, tr("More")) }
            DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                actions.playNext?.let { f -> DropdownMenuItem(text = { Text(tr("Play next")) }, onClick = { menu = false; f(track) }) }
                actions.enqueue?.let { f -> DropdownMenuItem(text = { Text(tr("Add to queue")) }, onClick = { menu = false; f(track) }) }
                DropdownMenuItem(
                    text = { Text(if (track.id in snapshot.liked) tr("Unlike") else tr("Like")) },
                    onClick = {
                        menu = false
                        scope.launch { runCatching { g.library.toggleLike(track) }.onFailure { g.player.say(tr("Liking needs the server")) } }
                    },
                )
                actions.addToPlaylist?.let { f -> DropdownMenuItem(text = { Text(tr("Add to playlist…")) }, onClick = { menu = false; f(track) }) }
                actions.removeFromPlaylist?.let { f -> DropdownMenuItem(text = { Text(tr("Remove from playlist")) }, onClick = { menu = false; f(track) }) }
                if (track.id in saved) {
                    DropdownMenuItem(text = { Text(tr("Remove from phone")) }, onClick = { menu = false; g.saves.remove(listOf(track.id)) })
                } else {
                    DropdownMenuItem(text = { Text(tr("Save on phone")) }, onClick = { menu = false; g.saves.save(listOf(track)) })
                }
                actions.openAlbum?.let { f -> DropdownMenuItem(text = { Text(tr("Go to album")) }, onClick = { menu = false; f(track) }) }
                actions.openArtist?.let { f -> DropdownMenuItem(text = { Text(tr("Go to artist")) }, onClick = { menu = false; f(track) }) }
                actions.similar?.let { f -> DropdownMenuItem(text = { Text(tr("Similar tracks")) }, onClick = { menu = false; f(track) }) }
                actions.info?.let { f -> DropdownMenuItem(text = { Text(tr("Track info")) }, onClick = { menu = false; f(track) }) }
                if (me?.isAdmin == true && g.connectivity.isOnline) {
                    DropdownMenuItem(text = { Text(tr("Delete from server…"), color = Color(0xFFC0392B)) }, onClick = { menu = false; deleting = true })
                }
            }
        }
    }
    }
    if (deleting) {
        ChoiceSheet(tr("Delete “{0}” for good?", track.displayTitle), tr("The file is removed from the server's disk for everyone."), listOf(
            Choice(tr("Delete from server"), destructive = true) { g.scope.launch { g.player.say(g.library.deleteFromServer(listOf(track))) } },
        )) { deleting = false }
    }
}

/**
 * The cassette: the artwork with the reels turning while it plays and the
 * tape winding from the left reel to the right as the track goes on.
 * Coordinates are those of the artwork (1082 × 702).
 */
@Composable
fun Cassette(playing: Boolean, progress: Float, modifier: Modifier = Modifier, blank: Boolean = false, angle: Float? = null) {
    // Only while it plays: an endless animation on every cassette in a list
    // redrew each row every frame. A deck that eases its reels passes `angle`.
    val turned = if (angle != null) angle else if (playing) {
        val spin = rememberInfiniteTransition(label = "reels")
        spin.animateFloat(
            0f, -360f,
            infiniteRepeatable(tween(2400, easing = LinearEasing), RepeatMode.Restart), label = "angle",
        ).value
    } else 0f
    BoxWithConstraints(modifier.aspectRatio(ART_W / ART_H)) {
        val k = maxWidth / ART_W
        val p = progress.coerceIn(0f, 1f)
        // What shows through the windows, and the wound tape.
        Box(
            Modifier.fillMaxSize().drawBehind {
                val s = size.width / ART_W
                drawRect(Grail.Window, topLeft = Offset((541 - 300) * s, (318 - 85) * s), size = androidx.compose.ui.geometry.Size(600 * s, 170 * s))
                fun tape(cx: Float, cy: Float, r: Float) {
                    val w = (r - TAPE_MIN + 4) * s
                    drawCircle(Grail.Tape, radius = (r - (r - TAPE_MIN + 4) / 2) * s, center = Offset(cx * s, cy * s), style = Stroke(width = w.coerceAtLeast(0.5f)))
                }
                tape(322.8f, 320f, TAPE_MIN + (TAPE_MAX - TAPE_MIN) * (1 - p))
                tape(763f, 318f, TAPE_MIN + (TAPE_MAX - TAPE_MIN) * p)
            },
        )
        val a = turned
        Reel(R.drawable.reel_left, 322.8f, 320f, 109.4f, a, k)
        Reel(R.drawable.reel_right, 763f, 318f, 107.5f, a, k)
        Image(
            painterResource(if (blank) R.drawable.cassette_blank else R.drawable.cassette), null,
            Modifier.fillMaxSize(), contentScale = ContentScale.FillBounds,
        )
    }
}

@Composable
private fun Reel(res: Int, cx: Float, cy: Float, d: Float, angle: Float, k: Dp) {
    Image(
        painterResource(res), null,
        Modifier
            .offset(k * (cx - d / 2), k * (cy - d / 2))
            .size(k * d)
            .rotate(angle),
    )
}

private const val ART_W = 1082f
private const val ART_H = 702f
private const val TAPE_MIN = 60f
private const val TAPE_MAX = 188f

/** A big, cheerful empty state. */
@Composable
fun Empty(title: String, text: String, modifier: Modifier = Modifier, action: (@Composable () -> Unit)? = null) {
    Column(
        modifier.fillMaxWidth().padding(32.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(title, style = MaterialTheme.typography.titleLarge)
        Text(text, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        action?.invoke()
    }
}

/** A round pink key, as on the recorder. */
@Composable
fun Key(onClick: () -> Unit, size: Dp = 56.dp, content: @Composable () -> Unit) {
    Box(
        Modifier
            .size(size)
            .clip(CircleShape)
            .background(Grail.Pink)
            .border(2.dp, Grail.Ink, CircleShape)
            .combinedClickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) { androidx.compose.runtime.CompositionLocalProvider(androidx.compose.material3.LocalContentColor provides Grail.Ink) { content() } }
}
