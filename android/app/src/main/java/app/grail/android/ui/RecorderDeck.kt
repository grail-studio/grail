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
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material.icons.filled.GraphicEq
import androidx.compose.material.icons.filled.HourglassTop
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.SkipNext
import androidx.compose.material.icons.filled.SkipPrevious
import androidx.compose.material.icons.filled.Speaker
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ColorFilter
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.media3.common.util.UnstableApi
import app.grail.android.GrailApp
import app.grail.android.R
import app.grail.android.core.formatTime
import app.grail.android.core.tr

private val KeyCreamFront = Color(0xFFDBCFAD)
private val KeyPinkFront = Color(0xFFB84F6B)

/** One key along the deck's front edge. */
class DeckKey(val label: String, val icon: ImageVector, val pressed: Boolean, val onClick: () -> Unit)

/**
 * The bottom of the screen as a cassette recorder, as on iOS (RootView.swift
 * RecorderDeck): the bay with the playing cassette (tap it for Now Playing),
 * back · play/pause · forward, and the tabs as the keys along the front.
 */
@androidx.annotation.OptIn(UnstableApi::class)
@Composable
fun RecorderDeck(keys: List<DeckKey>, onOpen: () -> Unit) {
    val g = GrailApp.graph
    val st by g.player.state.collectAsState()
    val t = st.current
    val deck = RoundedCornerShape(topStart = 18.dp, topEnd = 18.dp)
    Column(
        Modifier
            .fillMaxWidth()
            .padding(horizontal = 6.dp)
            .background(Grail.Shell, deck)
            .border(2.dp, Grail.Ink, deck)
            .padding(start = 8.dp, end = 8.dp, top = 7.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        PreviewBar()
        if (t != null) {
            Row(Modifier.fillMaxWidth().height(56.dp), horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically) {
                Bay(Modifier.weight(1f).fillMaxHeight().clickable(onClick = onOpen))
                RoundKey(Icons.Filled.SkipPrevious, tr("Previous"), onClick = g.player::previous)
                RoundKey(
                    if (st.isPlaying) Icons.Filled.Pause else Icons.Filled.PlayArrow,
                    if (st.isPlaying) tr("Pause") else tr("Play"), fill = Grail.Pink, onClick = g.player::toggle,
                )
                RoundKey(Icons.Filled.SkipNext, tr("Next"), onClick = g.player::next)
            }
        }
        // The keys' slot runs down to the bottom edge.
        Row(
            Modifier.fillMaxWidth()
                .background(Grail.Ink, RoundedCornerShape(topStart = 6.dp, topEnd = 6.dp))
                .padding(start = 3.dp, end = 3.dp, top = 3.dp)
                .navigationBarsPadding(),
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            keys.forEach { k -> RecorderKey(k, Modifier.weight(1f)) }
        }
    }
}

/** A recorder key: cream top with an ink outline and a front edge; the open tab's key is down and pink. */
@Composable
private fun RecorderKey(k: DeckKey, modifier: Modifier) {
    val top = 32.dp
    val front = 9.dp
    Box(modifier.height(top + front).clickable(onClick = k.onClick)) {
        val sink = if (k.pressed) front - 3.dp else 0.dp
        Box(
            Modifier.fillMaxWidth().offset(y = sink).height(top - 2.dp + if (k.pressed) 3.dp else front)
                .background(if (k.pressed) KeyPinkFront else KeyCreamFront, RoundedCornerShape(3.dp))
                .border(1.5.dp, Grail.Ink, RoundedCornerShape(3.dp)),
        )
        Row(
            Modifier.fillMaxWidth().offset(y = sink).height(top)
                .background(if (k.pressed) Grail.Pink else Grail.Window, RoundedCornerShape(4.dp))
                .border(1.5.dp, Grail.Ink, RoundedCornerShape(4.dp))
                .padding(horizontal = 3.dp),
            horizontalArrangement = Arrangement.Center,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(k.icon, null, tint = Grail.Ink, modifier = Modifier.size(12.dp))
            Spacer(Modifier.width(3.dp))
            Text(k.label, fontFamily = Grail.Hand, fontSize = 12.sp, color = Grail.Ink, maxLines = 1, softWrap = false,
                overflow = TextOverflow.Clip)
        }
    }
}

/** A small round cream key with an ink outline and a hard shadow; pressed, it sinks onto its shadow. */
@Composable
private fun RoundKey(icon: ImageVector, label: String, fill: Color = Grail.Window, onClick: () -> Unit) {
    val source = remember { MutableInteractionSource() }
    val down by source.collectIsPressedAsState()
    Box(Modifier.size(width = 28.dp, height = 44.dp).clickable(source, null, onClick = onClick), contentAlignment = Alignment.Center) {
        Box(Modifier.size(26.dp).offset(2.dp, 2.dp).background(Grail.Ink, CircleShape))
        Box(
            Modifier.size(26.dp).offset(if (down) 2.dp else 0.dp, if (down) 2.dp else 0.dp)
                .background(fill, CircleShape).border(1.5.dp, Grail.Ink, CircleShape),
            contentAlignment = Alignment.Center,
        ) { Icon(icon, label, tint = Grail.Ink, modifier = Modifier.size(14.dp)) }
    }
}

/** The bay with a Grail cassette: the pink label with A, the title and a reel turning; the yellow band with the artist and the time; the tape below. */
@androidx.annotation.OptIn(UnstableApi::class)
@Composable
private fun Bay(modifier: Modifier) {
    val g = GrailApp.graph
    val st by g.player.state.collectAsState()
    val clock by g.player.clock.collectAsState()
    val t = st.current ?: return
    Box(modifier.clip(RoundedCornerShape(8.dp)).background(Grail.Ink)) {
        Column(
            Modifier.fillMaxWidth().fillMaxHeight().padding(4.dp)
                .background(Grail.Shell, RoundedCornerShape(6.dp))
                .border(1.5.dp, Grail.Window, RoundedCornerShape(6.dp))
                .padding(start = 4.dp, end = 4.dp, top = 2.dp),
        ) {
            // Label
            Row(
                Modifier.fillMaxWidth().height(26.dp)
                    .background(Grail.Pink, RoundedCornerShape(4.dp))
                    .border(1.5.dp, Grail.Ink, RoundedCornerShape(4.dp))
                    .padding(start = 6.dp, end = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("A", fontFamily = FontFamily.Serif, fontWeight = FontWeight.Bold, fontSize = 11.sp, color = Grail.Ink)
                Spacer(Modifier.width(5.dp))
                Text(t.displayTitle, fontFamily = Grail.Hand, fontSize = 12.sp, color = Grail.Ink, maxLines = 1,
                    overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                BayReel(st.isPlaying)
            }
            Spacer(Modifier.weight(1f))
            // Band
            Row(
                Modifier.fillMaxWidth().height(13.dp)
                    .background(Grail.Yellow, RoundedCornerShape(3.dp))
                    .border(1.5.dp, Grail.Ink, RoundedCornerShape(3.dp))
                    .padding(horizontal = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(t.artist, fontFamily = Grail.Hand, fontSize = 10.sp, color = Grail.Ink, maxLines = 1,
                    overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f), lineHeight = 10.sp)
                if (st.remote != null) Icon(Icons.Filled.Speaker, tr("On {0}", st.remote ?: ""), tint = Grail.Ink, modifier = Modifier.size(9.dp))
                Text("${formatTime(clock.position)} / ${formatTime(clock.duration)}", fontFamily = Grail.Hand, fontSize = 10.sp,
                    color = Grail.Ink, maxLines = 1, lineHeight = 10.sp)
            }
            // Tape: how far the track is
            val p = if (clock.duration > 0) (clock.position / clock.duration).toFloat().coerceIn(0f, 1f) else 0f
            Box(
                Modifier.fillMaxWidth().padding(horizontal = 4.dp, vertical = 1.5.dp).height(2.5.dp).drawBehind {
                    val r = CornerRadius(size.height / 2, size.height / 2)
                    drawRoundRect(Grail.Tape, cornerRadius = r)
                    drawRoundRect(Grail.Yellow, size = size.copy(width = size.width * p), cornerRadius = r)
                },
            )
        }
        // The clear door: a soft shine.
        Box(
            Modifier.matchParentSize().background(
                Brush.linearGradient(listOf(Color.White.copy(alpha = 0.22f), Color.White.copy(alpha = 0f)), end = Offset(260f, 120f)),
            ),
        )
    }
}

/** The reel on the label, turning while the music plays: cream with a hard ink shadow. */
@Composable
private fun BayReel(playing: Boolean) {
    val angle = if (playing) {
        val spin = rememberInfiniteTransition(label = "bay")
        spin.animateFloat(0f, -360f, infiniteRepeatable(tween(2400, easing = LinearEasing), RepeatMode.Restart), label = "a").value
    } else 0f
    Box(Modifier.size(22.dp)) {
        Image(painterResource(R.drawable.reel_right), null, colorFilter = ColorFilter.tint(Grail.Ink),
            modifier = Modifier.size(20.dp).offset(1.5.dp, 1.5.dp).rotate(angle))
        Image(painterResource(R.drawable.reel_right), null, colorFilter = ColorFilter.tint(Grail.Window),
            modifier = Modifier.size(20.dp).rotate(angle))
    }
}

/** A preview playing (iOS PreviewBar): what it is, how far, a key to stop it. */
@Composable
private fun PreviewBar() {
    val g = GrailApp.graph
    val t by g.previews.track.collectAsState()
    val progress by g.previews.progress.collectAsState()
    val started by g.previews.started.collectAsState()
    val track = t ?: return
    val shape = RoundedCornerShape(10.dp)
    Column(
        Modifier.fillMaxWidth().background(Grail.Window, shape).border(1.5.dp, Grail.Ink, shape)
            .clickable { g.previews.stop() }.padding(horizontal = 10.dp, vertical = 6.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            androidx.compose.material3.Icon(
                if (started) Icons.Filled.GraphicEq else Icons.Filled.HourglassTop, null,
                tint = Grail.Pink, modifier = Modifier.size(18.dp),
            )
            androidx.compose.foundation.layout.Spacer(Modifier.width(8.dp))
            Column(Modifier.weight(1f)) {
                androidx.compose.material3.Text(track.title, color = Grail.Ink, maxLines = 1,
                    overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
                    style = androidx.compose.material3.MaterialTheme.typography.bodyMedium)
                androidx.compose.material3.Text(tr("Preview · {0}", track.artist), color = Grail.Pink, maxLines = 1,
                    overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
                    style = androidx.compose.material3.MaterialTheme.typography.labelSmall)
            }
            androidx.compose.material3.Icon(Icons.Filled.Stop, tr("Stop"), tint = Grail.Ink, modifier = Modifier.size(22.dp))
        }
        androidx.compose.material3.LinearProgressIndicator(
            progress = { progress }, color = Grail.Pink, trackColor = Grail.Ink.copy(alpha = 0.15f),
            modifier = Modifier.fillMaxWidth().padding(top = 4.dp).height(2.dp),
        )
    }
}
