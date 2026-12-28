package app.grail.android.ui

import android.Manifest
import android.content.pm.PackageManager
import android.media.MediaRecorder
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.media3.common.util.UnstableApi
import app.grail.android.GrailApp
import app.grail.android.core.Track
import app.grail.android.core.tr
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import java.io.File

private enum class HumStage { Ready, Recording, Searching, Found, Nothing, Failed }

private const val HUM_SECONDS = 12

/** The key beside Discover's search: hum a tune, Grail finds it in the library (server hum.py). */
@Composable
fun HumChip(actions: TrackActions) {
    var open by remember { mutableStateOf(false) }
    GrailChip(Icons.Filled.Mic, tr("Hum a song"), { open = true })
    if (open) HumSheet(actions) { open = false }
}

@androidx.annotation.OptIn(UnstableApi::class)
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HumSheet(actions: TrackActions, onDismiss: () -> Unit) {
    val g = GrailApp.graph
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val conn by g.connectivity.state.collectAsState()
    val online = conn == app.grail.android.core.Connectivity.State.Online
    val player by g.player.state.collectAsState()
    var stage by remember { mutableStateOf(HumStage.Ready) }
    var failure by remember { mutableStateOf("") }
    var progress by remember { mutableFloatStateOf(0f) }
    var tracks by remember { mutableStateOf<List<Track>>(emptyList()) }
    var queryId by remember { mutableStateOf<String?>(null) }
    var recorder by remember { mutableStateOf<MediaRecorder?>(null) }
    var startedAt by remember { mutableStateOf(0L) }
    val file = remember { File(context.cacheDir, "hum.m4a") }

    fun search() {
        stage = HumStage.Searching
        scope.launch {
            runCatching { g.api.hum(file.readBytes()) }
                .onSuccess { a ->
                    queryId = a.id
                    tracks = a.tracks.mapNotNull { g.library.track(it) }
                    stage = if (tracks.isEmpty()) HumStage.Nothing else HumStage.Found
                }
                .onFailure { failure = tr("Couldn't hear the recording"); stage = HumStage.Failed }
        }
    }

    fun stop(send: Boolean) {
        val r = recorder ?: return
        recorder = null
        val heard = (System.currentTimeMillis() - startedAt) / 1000.0
        runCatching { r.stop() }
        r.release()
        progress = 0f
        if (!send) return
        if (heard < 2) { stage = HumStage.Ready; return }
        search()
    }

    fun start() {
        if (g.player.state.value.isPlaying && !g.player.isRemote) g.player.toggle()
        val r = if (Build.VERSION.SDK_INT >= 31) MediaRecorder(context) else @Suppress("DEPRECATION") MediaRecorder()
        try {
            r.setAudioSource(MediaRecorder.AudioSource.MIC)
            r.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
            r.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
            r.setAudioChannels(1)
            r.setAudioSamplingRate(22050)
            r.setAudioEncodingBitRate(64000)
            r.setMaxDuration(HUM_SECONDS * 1000)
            r.setOutputFile(file.absolutePath)
            r.setOnInfoListener { _, what, _ -> if (what == MediaRecorder.MEDIA_RECORDER_INFO_MAX_DURATION_REACHED) stop(true) }
            r.prepare()
            r.start()
        } catch (e: Exception) {
            r.release()
            failure = tr("Couldn't start recording"); stage = HumStage.Failed
            return
        }
        recorder = r
        startedAt = System.currentTimeMillis()
        stage = HumStage.Recording
    }

    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok ->
        if (ok) start() else { failure = tr("Grail may not use the microphone. Allow it in the phone's settings."); stage = HumStage.Failed }
    }

    LaunchedEffect(stage) {
        while (stage == HumStage.Recording) {
            progress = ((System.currentTimeMillis() - startedAt) / 1000f / HUM_SECONDS).coerceAtMost(1f)
            delay(100)
        }
    }
    DisposableEffect(Unit) { onDispose { stop(false) } }

    ModalBottomSheet(onDismissRequest = onDismiss, containerColor = LocalGrail.current.paper) {
        LazyColumn(Modifier.fillMaxWidth().padding(bottom = 24.dp)) {
            item {
                Column(Modifier.fillMaxWidth().padding(horizontal = 20.dp), horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Text(tr("Hum a song"), fontFamily = Grail.Hand, fontSize = 26.sp, color = LocalGrail.current.text)
                    Text(tr("Hum, sing or whistle a bit of the tune. Grail looks for it among your tracks."),
                        style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                        textAlign = TextAlign.Center)
                    Box(Modifier.size(96.dp)) {
                        Box(Modifier.size(96.dp).offset(3.dp, 3.dp).background(Grail.Ink, CircleShape))
                        Box(
                            Modifier.size(96.dp)
                                .background(if (stage == HumStage.Recording) Grail.Pink else Grail.Window, CircleShape)
                                .border(2.dp, Grail.Ink, CircleShape)
                                .clickable(enabled = online && stage != HumStage.Searching) {
                                    when {
                                        stage == HumStage.Recording -> stop(true)
                                        ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) ==
                                            PackageManager.PERMISSION_GRANTED -> start()
                                        else -> permission.launch(Manifest.permission.RECORD_AUDIO)
                                    }
                                },
                            contentAlignment = Alignment.Center,
                        ) {
                            when (stage) {
                                HumStage.Searching -> CircularProgressIndicator(color = Grail.Ink)
                                HumStage.Recording -> {
                                    CircularProgressIndicator(progress = { progress }, Modifier.size(82.dp), color = Grail.Ink, strokeWidth = 4.dp)
                                    Icon(Icons.Filled.Stop, tr("Stop"), Modifier.size(32.dp), tint = Grail.Ink)
                                }
                                else -> Icon(Icons.Filled.Mic, tr("Hum a song"), Modifier.size(32.dp), tint = Grail.Ink)
                            }
                        }
                    }
                    Text(
                        when (stage) {
                            HumStage.Ready -> if (online) tr("Tap and hum") else tr("Search needs the server")
                            HumStage.Recording -> tr("Listening… tap to stop")
                            HumStage.Searching -> tr("Looking for the tune…")
                            HumStage.Found -> tr("Is it one of these?")
                            HumStage.Nothing -> tr("Couldn't find that tune. Try a part with singing, a bit longer.")
                            HumStage.Failed -> failure
                        },
                        style = MaterialTheme.typography.bodyMedium, color = LocalGrail.current.text, textAlign = TextAlign.Center,
                    )
                }
            }
            if (stage == HumStage.Found) itemsIndexed(tracks, key = { _, t -> t.id }) { i, t ->
                TrackRow(t, player.current?.id == t.id, actions) {
                    g.player.play(tracks, i)
                    queryId?.let { q -> scope.launch { runCatching { g.api.humPicked(q, t.id) } } }
                }
            }
        }
    }
}
