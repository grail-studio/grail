package app.grail.android.core

import android.content.Context
import android.content.SharedPreferences
import androidx.core.content.edit
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import java.util.UUID

/** What the app remembers between launches (not the library: see [LibraryStore]). */
class Settings(context: Context) {
    private val prefs: SharedPreferences = context.getSharedPreferences("grail", Context.MODE_PRIVATE)

    /** The person's own server, as they typed it (normalised). Null until set. */
    var serverUrl: String?
        get() = prefs.getString(KEY_SERVER, null)
        set(value) = prefs.edit { putString(KEY_SERVER, value) }

    /** This phone in the server's eyes (device_id in player commands). */
    val deviceId: String
        get() = prefs.getString(KEY_DEVICE, null) ?: ("android-" + UUID.randomUUID().toString().take(12)).also {
            prefs.edit { putString(KEY_DEVICE, it) }
        }

    /** "system" | "light" | "dark" */
    var theme: String
        get() = prefs.getString(KEY_THEME, "system") ?: "system"
        set(value) = prefs.edit { putString(KEY_THEME, value) }

    /** Turn loud masters down so tracks sound equally loud (on by default). */
    var levelLoudness: Boolean
        get() = prefs.getBoolean("level_loudness", true)
        set(value) = prefs.edit { putBoolean("level_loudness", value) }

    var lastUpdateCheck: Long
        get() = prefs.getLong(KEY_UPDATE_CHECK, 0)
        set(value) = prefs.edit { putLong(KEY_UPDATE_CHECK, value) }

    /** A release the person said "not now" to. */
    var skippedUpdate: String?
        get() = prefs.getString(KEY_UPDATE_SKIP, null)
        set(value) = prefs.edit { putString(KEY_UPDATE_SKIP, value) }

    var repeatMode: Int
        get() = prefs.getInt(KEY_REPEAT, 0)
        set(value) = prefs.edit { putInt(KEY_REPEAT, value) }

    /** The player's queue and place, restored paused after a restart. */
    var playerState: String?
        get() = prefs.getString(KEY_PLAYER, null)
        set(value) = prefs.edit { putString(KEY_PLAYER, value) }

    companion object {
        private const val KEY_SERVER = "server_url"
        private const val KEY_DEVICE = "device_id"
        private const val KEY_THEME = "theme"
        private const val KEY_UPDATE_CHECK = "update_checked_at"
        private const val KEY_UPDATE_SKIP = "update_skipped"
        private const val KEY_REPEAT = "player_repeat"
        private const val KEY_PLAYER = "player_state"

        /**
         * "music.example.org" → https://music.example.org. A LAN server
         * without TLS needs http:// typed out (it is allowed). Null if it
         * isn't an address at all.
         */
        fun normalize(text: String): String? {
            var s = text.trim()
            if (s.isEmpty()) return null
            if (!s.contains("://")) s = "https://$s"
            s = s.trimEnd('/')
            val url = s.toHttpUrlOrNull() ?: return null
            if (url.host.isEmpty()) return null
            return s
        }
    }
}
