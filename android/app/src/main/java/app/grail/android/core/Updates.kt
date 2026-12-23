package app.grail.android.core

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings as AndroidSettings
import androidx.core.content.FileProvider
import app.grail.android.BuildConfig
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.withContext
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File

/**
 * Updates come from the public repository's GitHub Releases (the
 * GRAIL_REPO build constant), never from anyone's own server: every person
 * runs their own, and the app is the same for all of them.
 */
class Updates(private val context: Context, http: OkHttpClient, private val settings: Settings) {
    @Serializable
    data class Asset(val name: String = "", @SerialName("browser_download_url") val url: String = "", val size: Long = 0)

    @Serializable
    data class Release(
        @SerialName("tag_name") val tag: String = "",
        val name: String? = null,
        val body: String? = null,
        @SerialName("html_url") val page: String = "",
        val draft: Boolean = false,
        val prerelease: Boolean = false,
        val assets: List<Asset> = emptyList(),
    ) {
        val apk: Asset? get() = assets.firstOrNull { it.name.endsWith(".apk") && !it.name.contains("debug") }
            ?: assets.firstOrNull { it.name.endsWith(".apk") }
        val version: String get() = tag.removePrefix("v")
    }

    sealed interface State {
        object Idle : State
        data class Available(val release: Release) : State
        data class Downloading(val release: Release, val progress: Float) : State
        data class Failed(val message: String) : State
    }

    private val client = http.newBuilder().cookieJar(okhttp3.CookieJar.NO_COOKIES).build()
    private val _state = MutableStateFlow<State>(State.Idle)
    val state: StateFlow<State> = _state.asStateFlow()

    val repo: String get() = BuildConfig.GRAIL_REPO
    val currentVersion: String get() = BuildConfig.VERSION_NAME

    /** At most once a day unless [force]. Quiet on any failure. */
    suspend fun check(force: Boolean = false): Release? = withContext(Dispatchers.IO) {
        val now = System.currentTimeMillis()
        if (!force && now - settings.lastUpdateCheck < 24 * 3600_000L) return@withContext null
        // GitHub, else the same repository on Codeberg (releases are copied
        // there too), so a blocked GitHub doesn't cut off updates.
        val release = listOf(
            "https://api.github.com/repos/$repo/releases/latest",
            "https://codeberg.org/api/v1/repos/$repo/releases/latest",
        ).firstNotNullOfOrNull { url ->
            runCatching {
                val req = Request.Builder()
                    .url(url)
                    .header("Accept", "application/json")
                    .header("User-Agent", "Grail-Android")
                    .build()
                client.newCall(req).execute().use { resp ->
                    if (!resp.isSuccessful) return@runCatching null
                    GrailJson.decodeFromString(Release.serializer(), resp.body!!.string())
                        .takeIf { it.tag.isNotEmpty() }
                }
            }.getOrNull()
        }
        settings.lastUpdateCheck = now
        if (release != null && !release.draft && release.apk != null && isNewer(release.version, currentVersion) &&
            (force || settings.skippedUpdate != release.tag)
        ) {
            _state.value = State.Available(release)
            release
        } else {
            if (force && _state.value !is State.Downloading) _state.value = State.Idle
            null
        }
    }

    fun skip(release: Release) {
        settings.skippedUpdate = release.tag
        _state.value = State.Idle
    }

    /** Download the APK and hand it to the system installer. */
    suspend fun install(release: Release) {
        val asset = release.apk ?: return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && !context.packageManager.canRequestPackageInstalls()) {
            context.startActivity(
                Intent(AndroidSettings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${context.packageName}"))
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            )
            return
        }
        _state.value = State.Downloading(release, 0f)
        val file = runCatching { download(asset, release) }.getOrElse {
            _state.value = State.Failed(tr("Couldn't download the update: {0}", it.message))
            return
        }
        val uri = FileProvider.getUriForFile(context, "${context.packageName}.files", file)
        context.startActivity(
            Intent(Intent.ACTION_VIEW)
                .setDataAndType(uri, "application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK),
        )
        _state.value = State.Available(release)
    }

    private suspend fun download(asset: Asset, release: Release): File = withContext(Dispatchers.IO) {
        val dir = File(context.cacheDir, "updates").apply { mkdirs() }
        dir.listFiles()?.forEach { it.delete() }
        val out = File(dir, "grail-${release.version}.apk")
        val req = Request.Builder().url(asset.url).header("User-Agent", "Grail-Android").build()
        client.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) error("HTTP ${resp.code}")
            val body = resp.body ?: error("empty answer")
            val total = body.contentLength().takeIf { it > 0 } ?: asset.size
            body.byteStream().use { input ->
                out.outputStream().use { output ->
                    val buf = ByteArray(64 * 1024)
                    var done = 0L
                    while (true) {
                        val n = input.read(buf)
                        if (n < 0) break
                        output.write(buf, 0, n)
                        done += n
                        if (total > 0) _state.value = State.Downloading(release, done.toFloat() / total)
                    }
                }
            }
        }
        out
    }

    companion object {
        /** "0.10.1" > "0.9"; anything after a dash ("-beta") counts as older than the bare version. */
        fun isNewer(candidate: String, current: String): Boolean {
            fun parts(v: String) = v.substringBefore('-').split('.').map { it.toIntOrNull() ?: 0 }
            val a = parts(candidate)
            val b = parts(current)
            for (i in 0 until maxOf(a.size, b.size)) {
                val x = a.getOrElse(i) { 0 }
                val y = b.getOrElse(i) { 0 }
                if (x != y) return x > y
            }
            return candidate.contains('-').not() && current.contains('-')
        }
    }
}
