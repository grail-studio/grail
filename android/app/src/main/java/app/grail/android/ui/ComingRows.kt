package app.grail.android.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowDownward
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.VolumeUp
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.grail.android.GrailApp
import app.grail.android.core.DownloadItem
import app.grail.android.core.tr

/**
 * Tracks still downloading, at the top of Tracks: how far each got, and Play
 * as soon as the rest will arrive before the music gets there (server
 * downloader/live.py). As ios/Grail/UI/ComingViews.swift.
 */
fun LazyListScope.comingRows(queue: List<DownloadItem>) {
    val coming = queue.filter { it.status == "downloading" }
    if (coming.isEmpty()) return
    item {
        PageSection(tr("Downloading now"), tr("Play one as soon as it says so: the rest comes before the music gets there"))
    }
    items(coming, key = { "coming${it.id}" }) { ComingRow(it) }
}

@Composable
private fun ComingRow(d: DownloadItem) {
    val g = GrailApp.graph
    val player by g.player.state.collectAsState()
    val ready = d.listen?.ready == true
    val playing = player.current?.id == -d.id
    val shape = RoundedCornerShape(6.dp)
    Row(
        Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Box(
            Modifier.size(48.dp).inkShadow(6.dp, Grail.Ink).background(Grail.Window, shape).border(1.5.dp, Grail.Ink, shape),
            contentAlignment = Alignment.Center,
        ) { Icon(Icons.Filled.ArrowDownward, null, tint = Grail.Ink) }
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
            Text(d.title ?: d.wantedTitle.orEmpty(), fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis,
                color = if (playing) Grail.Pink else LocalGrail.current.text)
            Text(d.artist ?: d.wantedArtist.orEmpty(), style = MaterialTheme.typography.bodySmall, maxLines = 1,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
            Box(Modifier.fillMaxWidth().height(4.dp).background(Grail.Ink.copy(alpha = 0.15f), CircleShape)) {
                Box(Modifier.fillMaxWidth(((d.progress ?: 0.0) / 100).toFloat().coerceIn(0f, 1f)).height(4.dp)
                    .background(if (ready) Grail.Pink else Grail.Ink, CircleShape))
            }
            Text(status(d), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        if (ready) {
            GrailChip(if (playing) Icons.Filled.VolumeUp else Icons.Filled.PlayArrow, tr("Play"), {
                if (player.remote != null) g.player.say(tr("Listening while it downloads plays on this phone only"))
                else g.player.play(listOf(d.comingTrack()), 0)
            }, active = true)
        }
    }
}

private fun status(d: DownloadItem): String {
    val l = d.listen
    if (l != null) {
        if (l.ready) return tr("Ready to play")
        l.wait?.let { w -> return if (w >= 90) tr("Playable in about {0} min", (w + 30) / 60) else tr("Playable in about {0} s", w) }
    }
    return if ((d.progress ?: 0.0) > 0) tr("Measuring the speed…") else tr("Waiting for the peer")
}
