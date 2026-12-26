package app.grail.android.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.media3.common.util.UnstableApi
import app.grail.android.GrailApp
import app.grail.android.core.Album
import app.grail.android.core.tr
import coil.compose.AsyncImage
import androidx.compose.ui.layout.ContentScale

private val shells = listOf(Grail.Shell, Grail.Pink, Grail.Yellow)

/**
 * An album as a cassette's spine on a shelf (iOS AlbumSpine): a sliver of the
 * cover, then the title, artist and year on a cream insert. The shell colour
 * is fixed per album; a yellow dot when it's all saved on the phone.
 */
@androidx.annotation.OptIn(UnstableApi::class)
@Composable
fun AlbumSpine(album: Album, onClick: () -> Unit, modifier: Modifier = Modifier) {
    val g = GrailApp.graph
    val saved by g.saves.saved.collectAsState()
    val n = album.id.fold(0) { h, c -> (h * 31 + c.code) and 0xFFFF }
    val shell = shells[n % shells.size]
    val all = album.tracks.isNotEmpty() && album.tracks.all { it.id in saved }
    val shape = RoundedCornerShape(4.dp)
    Row(
        modifier
            .fillMaxWidth()
            .height(34.dp)
            .inkShadow(4.dp, Grail.Ink)
            .clip(shape)
            .background(shell)
            .border(1.5.dp, Grail.Ink, shape)
            .clickable(onClick = onClick),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.width(26.dp).fillMaxHeight()) {
            coverOf(album.cover)?.let { AsyncImage(it, null, contentScale = ContentScale.Crop, modifier = Modifier.width(26.dp).fillMaxHeight()) }
            Box(Modifier.align(Alignment.CenterEnd).width(1.5.dp).fillMaxHeight().background(Grail.Ink))
        }
        Row(
            Modifier.weight(1f).fillMaxHeight().padding(start = 4.dp, end = 3.dp, top = 3.dp, bottom = 3.dp)
                .background(Grail.Window, RoundedCornerShape(2.dp)).padding(horizontal = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(album.title, fontFamily = Grail.Hand, fontSize = 16.sp, color = Grail.Ink, maxLines = 1,
                overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
            Text(album.artist.uppercase(), fontSize = 10.sp, fontWeight = FontWeight.SemiBold, letterSpacing = 0.3.sp,
                color = Grail.Ink.copy(alpha = 0.8f), maxLines = 1, overflow = TextOverflow.Ellipsis,
                textAlign = TextAlign.End, modifier = Modifier.widthIn(max = 120.dp))
            album.year?.takeIf { it > 0 }?.let { Text("$it", fontFamily = Grail.Hand, fontSize = 12.sp, color = Grail.Ink) }
            if (all) Box(Modifier.size(8.dp).background(Grail.Yellow, CircleShape).border(1.dp, Grail.Ink, CircleShape))
        }
    }
}

/**
 * The artist's page header as a backstage pass (iOS ArtistPass): an ink band
 * saying ARTIST, the photo (or a cover), the name on pink, a line on yellow.
 */
@Composable
fun ArtistPass(name: String, line: String, photoUrl: String?, modifier: Modifier = Modifier) {
    val shape = RoundedCornerShape(14.dp)
    Box(modifier.fillMaxWidth().padding(vertical = 10.dp), contentAlignment = Alignment.Center) {
        Column(
            Modifier.width(232.dp).inkShadow(14.dp, Grail.Ink, 3.dp).clip(shape).background(Grail.Window).border(1.5.dp, Grail.Ink, shape),
        ) {
            Row(Modifier.fillMaxWidth().height(46.dp).background(Grail.Ink), verticalAlignment = Alignment.CenterVertically) {
                Text(tr("ARTIST"), fontFamily = Grail.Hand, fontSize = 18.sp, color = Grail.Window, modifier = Modifier.padding(start = 14.dp).weight(1f))
                Box(Modifier.width(18.dp).fillMaxHeight().background(Grail.Yellow))
                Box(Modifier.width(18.dp).fillMaxHeight().background(Grail.Window))
                Box(Modifier.width(26.dp).fillMaxHeight().background(Grail.Pink))
            }
            Box(Modifier.fillMaxWidth().height(190.dp).background(Grail.Shell), contentAlignment = Alignment.Center) {
                Text(name.take(1).uppercase(), fontFamily = Grail.Hand, fontSize = 72.sp, color = Grail.Window.copy(alpha = 0.7f))
                photoUrl?.let { AsyncImage(it, null, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxWidth().height(190.dp)) }
            }
            Box(Modifier.fillMaxWidth().height(1.5.dp).background(Grail.Ink))
            Box(Modifier.fillMaxWidth().height(54.dp).background(Grail.Pink).padding(horizontal = 10.dp), contentAlignment = Alignment.Center) {
                Text(name, fontFamily = Grail.Hand, fontSize = 25.sp, color = Grail.Ink, maxLines = 2, overflow = TextOverflow.Ellipsis,
                    textAlign = TextAlign.Center, lineHeight = 24.sp)
            }
            Box(Modifier.fillMaxWidth().height(1.5.dp).background(Grail.Ink))
            Box(Modifier.fillMaxWidth().height(42.dp).background(Grail.Yellow).padding(horizontal = 14.dp), contentAlignment = Alignment.CenterStart) {
                Text(line, fontFamily = Grail.Hand, fontSize = 15.sp, color = Grail.Ink, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
    }
}
