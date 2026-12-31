package app.grail.android.ui

import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.spring
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.requiredSize
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.wrapContentSize
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.min
import app.grail.android.core.Track
import app.grail.android.core.tr
import kotlin.math.exp

// As on iOS (CassetteDeck.swift, Components.swift AlbumCassette): the cassette
// slides out of its case while the music plays, its reels turn, and the tape
// winds from the left reel to the right one.

/**
 * Reel angle and how far the cassette is out of its case (0 inside, 1 out),
 * moved by one frame clock: the reels ease up to speed on play and stop about
 * as fast as the cassette slides back in on pause.
 */
private class ReelSpin(playing: Boolean) {
    var angle by mutableFloatStateOf(0f)
    val slide = Animatable(if (playing) 1f else 0f)
    var velocity = if (playing) DEG_PER_S else 0f
}

private const val DEG_PER_S = -360f / 3f      // a turn in three seconds, counter-clockwise as the artwork's
private const val EASE_UP_S = 0.4f
private const val EASE_DOWN_S = 0.1f

/** The slide: a spring settling in about 0.6 s with a slight overshoot (iOS: ω = 2π/0.6, ζ = 0.82). */
private val slideSpring = spring<Float>(dampingRatio = 0.82f, stiffness = 110f)

@Composable
private fun rememberReelSpin(playing: Boolean): ReelSpin {
    val spin = remember { ReelSpin(playing) }
    LaunchedEffect(playing) { spin.slide.animateTo(if (playing) 1f else 0f, slideSpring) }
    LaunchedEffect(playing) {
        var last = 0L
        while (true) {
            val now = withFrameNanos { it }
            val dt = if (last == 0L) 0f else ((now - last) / 1e9f).coerceAtMost(0.05f)
            last = now
            val target = if (playing) DEG_PER_S else 0f
            spin.velocity += (target - spin.velocity) * (1 - exp(-dt / if (playing) EASE_UP_S else EASE_DOWN_S))
            if (!playing && kotlin.math.abs(spin.velocity) < 1f) spin.velocity = 0f
            if (spin.velocity != 0f) spin.angle = (spin.angle + spin.velocity * dt) % 360f
            if (!playing && spin.velocity == 0f) break
        }
    }
    return spin
}

private const val CASE_ASPECT = 0.64f        // case height / width
private const val CASSETTE_SCALE = 0.9f      // cassette width / case width
private const val INSIDE_PLAYING = 0.18f     // how much stays in the case while playing
private const val CASE_INSET = 0.035f        // margin between the case's edge and what's inside
private const val CASSETTE_ASPECT = 702f / 1082f

/** Now Playing's centrepiece: the track's cover on a cassette case. Tap to play / pause. */
@Composable
fun CassetteDeck(track: Track?, playing: Boolean, progress: Float, onTap: () -> Unit, modifier: Modifier = Modifier) {
    val spin = rememberReelSpin(playing)
    BoxWithConstraints(
        modifier
            .fillMaxWidth()
            .clickable(remember { MutableInteractionSource() }, null, role = Role.Button, onClick = onTap)
            .semantics { contentDescription = track?.let { "${it.displayTitle}, ${it.artist}" } ?: tr("Nothing playing") },
        contentAlignment = Alignment.Center,
    ) {
        val perWidth = CASE_ASPECT + CASSETTE_SCALE * CASSETTE_ASPECT * (1 - INSIDE_PLAYING)
        val caseW = min(min(maxWidth, 380.dp), if (maxHeight == Dp.Infinity) 380.dp else maxHeight / perWidth).coerceAtLeast(120.dp)
        val caseH = caseW * CASE_ASPECT
        val cassW = caseW * CASSETTE_SCALE
        val cassH = cassW * CASSETTE_ASPECT
        val total = caseH + cassH * (1 - INSIDE_PLAYING)
        // Both move the cassette up from "bottom edge on the case's bottom edge".
        val playingY = -(caseH - cassH * INSIDE_PLAYING)
        val pausedY = -(caseW * CASE_INSET * 0.5f)
        Box(Modifier.width(caseW).height(total), contentAlignment = Alignment.BottomCenter) {
            CaseBack(caseW)
            Cassette(
                playing, progress, Modifier
                    .width(cassW)
                    .graphicsLayer { translationY = (pausedY + (playingY - pausedY) * spin.slide.value).toPx() },
                angle = spin.angle,
            )
            CaseFront(track, caseW)
        }
    }
}

/** The case's back half, behind the cassette: the back wall, the spindle clips, a faint shadow. */
@Composable
private fun CaseBack(width: Dp) {
    val height = width * CASE_ASPECT
    val corner = width * 0.035f
    Box(
        Modifier
            .size(width, height)
            .shadow(10.dp, RoundedCornerShape(corner), ambientColor = Grail.Ink.copy(alpha = 0.15f), spotColor = Grail.Ink.copy(alpha = 0.15f))
            .background(Color.White.copy(alpha = 0.08f), RoundedCornerShape(corner)),
    ) {
        Box(
            Modifier.fillMaxSize().padding(width * 0.025f)
                .border(1.dp, Grail.Ink.copy(alpha = 0.16f), RoundedCornerShape(corner * 0.7f)),
        )
        for (x in listOf(0.317f, 0.684f)) {
            Box(
                Modifier
                    .offset(width * x - width * 0.015f, height * 0.475f - width * 0.0275f)
                    .size(width * 0.03f, width * 0.055f)
                    .background(Color.White.copy(alpha = 0.4f), RoundedCornerShape(width * 0.006f))
                    .border(1.dp, Grail.Ink.copy(alpha = 0.25f), RoundedCornerShape(width * 0.006f)),
            )
        }
    }
}

/** The case's front half: clear acrylic with the cover and the label stuck on it as stickers. */
@Composable
private fun CaseFront(track: Track?, width: Dp) {
    val height = width * CASE_ASPECT
    val corner = width * 0.035f
    val shape = RoundedCornerShape(corner)
    val pad = width * CASE_INSET
    Box(
        Modifier
            .size(width, height)
            .clip(shape)
            .background(Color.White.copy(alpha = 0.12f))
            .drawWithContent {
                drawContent()
                // The lid's rim: a ridge across the top.
                drawRect(Color.White.copy(alpha = 0.18f), size = Size(size.width, size.height * 0.1f))
                drawRect(Color.White.copy(alpha = 0.85f), Offset(0f, size.height * 0.1f), Size(size.width, 1.dp.toPx()))
                drawRect(Grail.Ink.copy(alpha = 0.18f), Offset(0f, size.height * 0.1f + 1.dp.toPx()), Size(size.width, 1.dp.toPx()))
                // Light on the acrylic: a soft sheen.
                drawRect(
                    Brush.linearGradient(
                        listOf(Color.White.copy(alpha = 0.28f), Color.White.copy(alpha = 0.04f), Color.Transparent, Color.White.copy(alpha = 0.1f)),
                        Offset.Zero, Offset(size.width, size.height),
                    ),
                )
            }
            .border(1.5.dp, Grail.Ink.copy(alpha = 0.45f), shape),
        contentAlignment = Alignment.BottomCenter,
    ) {
        JCard(track, height * 0.7f, Modifier.padding(start = pad, end = pad, bottom = pad))
        // Hinge pins at the ends of the rim.
        Row(Modifier.fillMaxSize().padding(horizontal = width * 0.022f).padding(top = height * 0.035f), horizontalArrangement = Arrangement.SpaceBetween) {
            repeat(2) {
                Box(
                    Modifier.size(width * 0.028f).background(Color.White.copy(alpha = 0.35f), CircleShape)
                        .border(1.dp, Grail.Ink.copy(alpha = 0.3f), CircleShape),
                )
            }
        }
        // Two thin diagonal glints.
        Box(Modifier.fillMaxSize().clipToBounds()) {
            Box(
                Modifier.align(Alignment.Center).offset(x = -width * 0.22f).requiredSize(width * 0.05f, height * 2)
                    .rotate(28f).background(Color.White.copy(alpha = 0.3f)),
            )
            Box(
                Modifier.align(Alignment.Center).offset(x = -width * 0.15f).requiredSize(width * 0.015f, height * 2)
                    .rotate(28f).background(Color.White.copy(alpha = 0.18f)),
            )
        }
        Box(Modifier.fillMaxSize().padding(2.dp).border(1.5.dp, Color.White.copy(alpha = 0.9f), RoundedCornerShape(corner)))
    }
}

/** The card inside the case: the cover, the pink label with A and the title, the yellow stripe with the artist. */
@Composable
private fun JCard(track: Track?, height: Dp, modifier: Modifier = Modifier) {
    val round = RoundedCornerShape(height * 0.07f)
    val outline = maxOf(1.5.dp, height * 0.022f)
    val stripe = height * 0.28f
    val d = LocalDensity.current
    Row(modifier.height(height), horizontalArrangement = Arrangement.spacedBy(height * 0.05f)) {
        Box(Modifier.size(height).clip(round).border(outline, Grail.Ink, round)) {
            Cover(coverOf(track), height, corner = 0.dp)
        }
        Column(Modifier.weight(1f).height(height).clip(round).border(outline, Grail.Ink, round)) {
            Column(
                Modifier.weight(1f).fillMaxWidth().background(Grail.Pink)
                    .padding(horizontal = height * 0.08f).padding(top = height * 0.05f),
            ) {
                Text("A", style = TextStyle(fontFamily = FontFamily.Serif, fontSize = with(d) { (height * 0.14f).toSp() }, color = Grail.Ink))
                Text(
                    track?.displayTitle ?: "Grail", maxLines = 2, overflow = TextOverflow.Ellipsis,
                    style = TextStyle(fontFamily = Grail.Hand, fontSize = with(d) { (height * 0.16f).toSp() }, color = Color.Black.copy(alpha = 0.85f)),
                )
            }
            Box(
                Modifier.fillMaxWidth().height(stripe).background(Grail.Yellow).padding(horizontal = height * 0.08f),
                contentAlignment = Alignment.CenterStart,
            ) {
                Text(
                    track?.artist.orEmpty(), maxLines = 1, overflow = TextOverflow.Ellipsis,
                    style = TextStyle(fontFamily = Grail.Hand, fontSize = with(d) { (stripe * 0.5f).toSp() }, color = Grail.Ink),
                )
            }
        }
    }
}

// ── An album's cassette, in an upright box ─────────────────────────────────

private val BOX_W = 188.dp
private val BOX_RIM = 6.dp
private val BOX_LABEL = 92.dp
private val BOX_SIDE = BOX_W - BOX_RIM * 2
private val BOX_H = BOX_SIDE + BOX_LABEL + BOX_RIM * 2
private val CASSETTE_LEN = BOX_H * 0.9f
private val RESTING = 44.dp      // how much of the cassette shows at rest
private val OUT = 96.dp          // and while the album plays

/**
 * The top of an album's page: its cassette in a clear box standing upright,
 * like the ones in a shop. While the album plays the cassette slides further
 * out, its reels turn, and the tape winds over the whole album.
 */
@Composable
fun AlbumCassette(
    title: String, artist: String, coverUrl: String?, tracks: List<Track>,
    currentId: Int?, playing: Boolean, position: Double, onArtist: () -> Unit,
) {
    val index = tracks.indexOfFirst { it.id == currentId }.takeIf { it >= 0 }
    val on = playing && index != null
    val spin = rememberReelSpin(on)
    val total = tracks.sumOf { it.duration }
    val progress = if (index == null || total <= 0) 0f
    else ((tracks.take(index).sumOf { it.duration } + position) / total).toFloat().coerceIn(0f, 1f)
    val short = CASSETTE_LEN * CASSETTE_ASPECT
    val shown = RESTING + (OUT - RESTING) * spin.slide.value
    Box(
        Modifier
            .width(BOX_W + OUT).height(BOX_H)
            .offset(x = (OUT - shown) / 2),     // box and cassette stay centred together
    ) {
        // The cassette, on its side, behind the box.
        Box(
            Modifier
                .offset(x = BOX_W + shown - short)
                .size(short, CASSETTE_LEN),
            contentAlignment = Alignment.Center,
        ) {
            Cassette(
                on, progress, Modifier.wrapContentSize(unbounded = true).requiredSize(CASSETTE_LEN, short).rotate(90f),
                blank = true, angle = spin.angle,
            )
        }
        AlbumBox(title, artist, coverUrl, onArtist)
    }
}

@Composable
private fun AlbumBox(title: String, artist: String, coverUrl: String?, onArtist: () -> Unit) {
    val card = RoundedCornerShape(4.dp)
    val box = RoundedCornerShape(8.dp)
    Box(
        Modifier
            .size(BOX_W, BOX_H)
            .clip(box)
            .background(Color(0xFFE8EEEC))
            .border(2.dp, Grail.Ink, box),
    ) {
        Column(Modifier.padding(BOX_RIM).clip(card).border(1.2.dp, Grail.Ink, card)) {
            Box(Modifier.size(BOX_SIDE).background(Grail.Window)) { Cover(coverUrl, BOX_SIDE, corner = 0.dp) }
            Box(Modifier.fillMaxWidth().height(1.5.dp).background(Grail.Ink))
            Box(
                Modifier.fillMaxWidth().weight(1f).background(Grail.Pink).padding(horizontal = 10.dp),
                contentAlignment = Alignment.CenterStart,
            ) {
                Text(title, maxLines = 2, overflow = TextOverflow.Ellipsis, style = TextStyle(fontFamily = Grail.Hand, fontSize = with(LocalDensity.current) { 22.dp.toSp() }, color = Grail.Ink))
            }
            Box(Modifier.fillMaxWidth().height(1.5.dp).background(Grail.Ink))
            Row(
                Modifier.fillMaxWidth().height(30.dp).background(Grail.Yellow).clickable(onClick = onArtist).padding(horizontal = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(artist, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, fill = false),
                    style = TextStyle(fontFamily = Grail.Hand, fontSize = with(LocalDensity.current) { 15.dp.toSp() }, color = Grail.Ink))
                Icon(Icons.AutoMirrored.Filled.KeyboardArrowRight, null, Modifier.size(16.dp), tint = Grail.Ink)
                Spacer(Modifier.weight(1f, fill = false))
            }
        }
        // Two slanted streaks of light on the front.
        Box(Modifier.fillMaxSize().clipToBounds()) {
            Box(Modifier.align(Alignment.Center).offset(x = (-30).dp).requiredSize(18.dp, BOX_H * 1.4f).rotate(28f).background(Color.White.copy(alpha = 0.18f)))
            Box(Modifier.align(Alignment.Center).offset(x = (-17).dp).requiredSize(5.dp, BOX_H * 1.4f).rotate(28f).background(Color.White.copy(alpha = 0.12f)))
        }
        Box(Modifier.fillMaxSize().padding(2.2.dp).border(1.5.dp, Color.White.copy(alpha = 0.95f), RoundedCornerShape(6.dp)))
    }
}
