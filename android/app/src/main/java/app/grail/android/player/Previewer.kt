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

    fun toggle(t: CatalogTrack) {
        if (_playing.value == t.key) { stop(); return }
        stop()
        _playing.value = t.key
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
                    setOnPreparedListener { it.start() }
                    setOnCompletionListener { stop() }
                    setOnErrorListener { _, _, _ -> stop(); true }
                    prepareAsync()
                }
            }.onFailure { stop() }
        }
    }

    fun stop() {
        mp?.let { runCatching { it.stop() }; it.release() }
        mp = null
        _playing.value = null
    }
}
