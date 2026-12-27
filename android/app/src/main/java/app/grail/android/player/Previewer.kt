package app.grail.android.player

import android.media.AudioAttributes
import android.media.MediaPlayer
import app.grail.android.core.Api
import app.grail.android.core.CatalogTrack
import app.grail.android.core.tr
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

/**
 * 30-second previews from the catalog (iOS PreviewBar): one at a time, the
 * music pauses while it plays. Tap again to stop.
 */
class Previewer(private val api: Api, private val player: PlayerController, private val scope: CoroutineScope) {
    private val _playing = MutableStateFlow<String?>(null)
    /** The key of the track whose preview plays (or is loading). */
    val playing: StateFlow<String?> = _playing.asStateFlow()
    private var mp: MediaPlayer? = null
    private val _track = MutableStateFlow<CatalogTrack?>(null)
    /** What's previewing, for the bar over the deck (null: nothing). */
    val track: StateFlow<CatalogTrack?> = _track.asStateFlow()
    private val _progress = MutableStateFlow(0f)
    /** 0…1 through the preview; stays 0 while it loads. */
    val progress: StateFlow<Float> = _progress.asStateFlow()
    private val _started = MutableStateFlow(false)
    val started: StateFlow<Boolean> = _started.asStateFlow()
    private var ticker: kotlinx.coroutines.Job? = null

    fun toggle(t: CatalogTrack) {
        if (_playing.value == t.key) { stop(); return }
        stop()
        _playing.value = t.key
        _track.value = t
        scope.launch {
            val url = runCatching { api.previewUrl(t.artist, t.title) }.getOrNull()
            if (_playing.value != t.key) return@launch
            if (url == null) { _playing.value = null; player.say(tr("No preview for this one")); return@launch }
            if (player.state.value.isPlaying) player.toggle()
            runCatching {
                mp = MediaPlayer().apply {
                    setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                        .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build())
                    setDataSource(url)
                    setOnPreparedListener { it.start(); _started.value = true }
                    setOnCompletionListener { stop() }
                    setOnErrorListener { _, _, _ -> stop(); true }
                    prepareAsync()
                }
            }.onFailure { stop() }
            ticker?.cancel()
            ticker = scope.launch {
                while (true) {
                    kotlinx.coroutines.delay(250)
                    val m = mp ?: break
                    runCatching { if (m.duration > 0) _progress.value = m.currentPosition.toFloat() / m.duration }
                }
            }
        }
    }

    fun stop() {
        mp?.let { runCatching { it.stop() }; it.release() }
        mp = null
        _playing.value = null
        _track.value = null
        _progress.value = 0f
        _started.value = false
        ticker?.cancel()
    }
}
