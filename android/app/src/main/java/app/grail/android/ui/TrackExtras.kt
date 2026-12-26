package app.grail.android.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.LinearProgressIndicator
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
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.media3.common.util.UnstableApi
import app.grail.android.GrailApp
import app.grail.android.core.Track
import app.grail.android.core.formatTime
import app.grail.android.core.tr
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/** Track info (iOS TrackInfoView): the file, where it came from, who added it, how it sounds. */
@androidx.annotation.OptIn(UnstableApi::class)
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun TrackInfoSheet(track: Track, onDismiss: () -> Unit) {
    val g = GrailApp.graph
    var info by remember(track.id) { mutableStateOf<JsonObject?>(null) }
    var error by remember(track.id) { mutableStateOf<String?>(null) }
    LaunchedEffect(track.id) {
        runCatching { g.api.trackInfo(track.id) }.onSuccess { info = it }.onFailure { error = it.message ?: tr("Track info needs the server") }
    }
    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = LocalGrail.current.paper) {
        LazyColumn(Modifier.fillMaxWidth().fillMaxHeight(0.85f).padding(horizontal = 16.dp)) {
            item {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(track.displayTitle, fontFamily = Grail.Hand, fontSize = 24.sp, color = LocalGrail.current.text,
                        modifier = Modifier.weight(1f), maxLines = 2)
                    GrailChip(tr("Done"), onDismiss)
                }
            }
            val o = info
            if (o == null && error == null) item { LinearProgressIndicator(Modifier.fillMaxWidth().padding(vertical = 16.dp)) }
            error?.let { item { Empty(tr("Can't search"), it) } }
            if (o != null) {
                fun s(k: String) = (o[k] as? JsonPrimitive)?.content?.takeIf { it.isNotEmpty() && it != "null" }
                fun n(k: String) = s(k)?.toDoubleOrNull()
                val rows = listOfNotNull(
                    s("artist")?.let { tr("Artist") to it },
                    s("album")?.let { tr("Album") to it },
                    s("year")?.takeIf { it != "0" }?.let { tr("Year") to it },
                    s("genre")?.let { tr("Genre") to it },
                    n("duration")?.let { tr("Length") to formatTime(it) },
                    s("format")?.let { f ->
                        tr("Sound") to listOfNotNull(
                            f, n("bitdepth")?.takeIf { it > 0 }?.let { "${it.toInt()}-bit" },
                            n("samplerate")?.takeIf { it > 0 }?.let { "%g kHz".format(it / 1000) },
                            n("bitRate")?.takeIf { it > 0 }?.let { "${(it / 1000).toInt()} kbps" },
                        ).joinToString(" · ")
                    },
                    s("quality_verdict")?.let { tr("Quality") to it },
                    n("size")?.let { tr("Size") to "%.1f MB".format(it / 1_048_576) },
                    s("source")?.let { tr("From") to it },
                    s("added_by")?.let { tr("Added by") to it },
                    s("file")?.let { tr("File") to it },
                )
                itemsIndexed(rows) { _, (k, v) ->
                    Row(Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
                        Text(k, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.width(110.dp))
                        Text(v, color = LocalGrail.current.text)
                    }
                }
                val sound = o["sound"] as? JsonObject
                if (sound != null) {
                    item { PageSection(tr("How it sounds")) }
                    val bars = listOf("energy" to tr("Energy"), "brightness" to tr("Brightness"), "happy" to tr("Happy"),
                        "sad" to tr("Sad"), "relaxed" to tr("Relaxed"), "aggressive" to tr("Aggressive"), "danceable" to tr("Danceable"))
                    itemsIndexed(bars.mapNotNull { (k, label) -> (sound[k] as? JsonPrimitive)?.content?.toFloatOrNull()?.let { label to it } }) { _, (label, v) ->
                        Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                            Text(label, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.width(110.dp))
                            Box(Modifier.weight(1f).height(8.dp).background(LocalGrail.current.text.copy(alpha = 0.12f), RoundedCornerShape(4.dp))) {
                                Box(Modifier.fillMaxWidth(v.coerceIn(0f, 1f)).fillMaxHeight().background(Grail.Pink, RoundedCornerShape(4.dp)))
                            }
                        }
                    }
                    val styles = (sound["styles"] as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.content }.orEmpty()
                    if (styles.isNotEmpty()) item {
                        Text(styles.joinToString(" · "), color = LocalGrail.current.text, modifier = Modifier.padding(vertical = 8.dp))
                    }
                }
            }
        }
    }
}

/** Library tracks like this one (iOS SimilarView). */
@androidx.annotation.OptIn(UnstableApi::class)
@Composable
fun SimilarScreen(id: Int, nav: Nav, padding: PaddingValues, onAddToPlaylist: (Track) -> Unit) {
    val g = GrailApp.graph
    val player by g.player.state.collectAsState()
    val seed = g.library.track(id)
    var list by remember(id) { mutableStateOf<List<Track>?>(null) }
    var error by remember(id) { mutableStateOf<String?>(null) }
    LaunchedEffect(id) {
        runCatching { g.api.similarTracks(id) }.onSuccess { r -> list = r.map { g.library.track(it.id) ?: it } }
            .onFailure { error = it.message ?: tr("Similar tracks need the server") }
    }
    val actions = nav.actions(onAddToPlaylist)
    LazyColumn(Modifier.fillMaxSize(), contentPadding = padding) {
        item { PageSection(tr("Similar tracks"), seed?.let { "${it.artist} — ${it.displayTitle}" }) }
        val l = list
        if (l == null && error == null) item { LinearProgressIndicator(Modifier.fillMaxWidth().padding(16.dp)) }
        error?.let { item { Empty(tr("Can't search"), it) } }
        if (!l.isNullOrEmpty()) {
            item { PlayButtons(l) }
            itemsIndexed(l, key = { i, t -> "$i-${t.id}" }) { i, t -> TrackRow(t, player.current?.id == t.id, actions) { g.player.play(l, i) } }
        } else if (l != null) item { Empty(tr("Nothing found"), tr("No tracks like this one in the library yet.")) }
    }
}
