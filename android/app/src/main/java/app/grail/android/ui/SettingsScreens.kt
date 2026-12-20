@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)

package app.grail.android.ui

import android.content.Intent
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.draw.clip
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import app.grail.android.BuildConfig
import app.grail.android.GrailApp
import app.grail.android.core.ApiException
import app.grail.android.core.Connectivity
import app.grail.android.core.Settings
import app.grail.android.core.Updates
import kotlinx.coroutines.launch

object About {
    const val DEVELOPER = "Grail Studio"
    const val EMAIL = "grailstudio.dev@gmail.com"
    const val COFFEE = "https://buymeacoffee.com/grailstudio"
    const val WHY = "Record collectors call the release they hunt for longest, the rare pressing or the one perfect copy, their grail. Grail is built around that hunt: it searches Soulseek for the best copy of a record, lossless when there is one, and adds it to a library that is yours and lives on your own machine. Every album you keep is a small grail you found."
    val source: String get() = "https://github.com/${BuildConfig.GRAIL_REPO}"
}

// ── First start: the server's address, then signing in ──────────────────────

@Composable
fun WelcomeScreen(state: Connectivity.State) {
    val g = GrailApp.graph
    val scope = rememberCoroutineScope()
    var address by remember { mutableStateOf(g.settings.serverUrl ?: "") }
    var username by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    val askAddress = state == Connectivity.State.NotConfigured || g.settings.serverUrl == null

    fun connect() {
        val url = Settings.normalize(address)
        if (url == null) { error = "That isn't a web address"; return }
        busy = true; error = null
        scope.launch {
            val before = g.settings.serverUrl
            g.settings.serverUrl = url
            if (before != null && before != url) {
                g.cookies.clear()
                g.forgetServerData()
            }
            if (!g.api.health(6)) {
                // Old servers have no /api/health: the sign-in tells for sure.
                runCatching { g.api.probe() }
            }
            busy = false
            g.connectivity.check()
            if (g.connectivity.state.value == Connectivity.State.Offline) {
                error = "Can't reach $url. On the same network (or VPN) as the server?"
                // Stay here: an address that never answered isn't a server yet.
                g.settings.serverUrl = before
                g.connectivity.setSignedIn(null)
            }
        }
    }

    fun signIn() {
        busy = true; error = null
        scope.launch {
            try {
                val user = g.api.login(username.trim(), password)
                g.connectivity.setSignedIn(user)
                g.library.syncInBackground()
            } catch (e: ApiException) {
                error = e.message
            } catch (e: Exception) {
                error = "Can't reach the server: ${e.message}"
            } finally {
                busy = false
            }
        }
    }

    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).imePadding().padding(24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Spacer(Modifier.height(32.dp))
        Cassette(busy, 0.3f, Modifier.fillMaxWidth(0.8f))
        Text("Grail", style = MaterialTheme.typography.displaySmall)
        if (askAddress) {
            Text("Your music, on your own server. Where is it?", style = MaterialTheme.typography.bodyMedium)
            OutlinedTextField(
                address, { address = it }, Modifier.fillMaxWidth(),
                label = { Text("Server address") }, placeholder = { Text("music.example.org or http://192.168.1.10:8088") },
                singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Go),
                keyboardActions = androidx.compose.foundation.text.KeyboardActions(onGo = { connect() }),
            )
            Button(onClick = ::connect, enabled = !busy && address.isNotBlank(), modifier = Modifier.fillMaxWidth()) { Text("Connect") }
        } else {
            Text(g.settings.serverUrl ?: "", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            OutlinedTextField(username, { username = it }, Modifier.fillMaxWidth(), label = { Text("Username") }, singleLine = true)
            OutlinedTextField(
                password, { password = it }, Modifier.fillMaxWidth(), label = { Text("Password") }, singleLine = true,
                visualTransformation = PasswordVisualTransformation(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, imeAction = ImeAction.Go),
                keyboardActions = androidx.compose.foundation.text.KeyboardActions(onGo = { signIn() }),
            )
            Button(onClick = ::signIn, enabled = !busy && username.isNotBlank() && password.isNotEmpty(), modifier = Modifier.fillMaxWidth()) {
                Text("Sign in")
            }
            TextButton(onClick = {
                g.settings.serverUrl = null
                g.connectivity.setSignedIn(null)
            }) { Text("Another server") }
        }
        if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
        error?.let { Text(it, color = Grail.Pink) }
    }
}

// ── Settings ────────────────────────────────────────────────────────────────

@Composable
fun SettingsScreen(padding: PaddingValues, theme: String, onTheme: (String) -> Unit, onAdmin: () -> Unit = {}) {
    val g = GrailApp.graph
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val state by g.connectivity.state.collectAsState()
    val user by g.connectivity.user.collectAsState()
    val note by g.connectivity.serverNote.collectAsState()
    val saved by g.saves.saved.collectAsState()
    val syncing by g.library.syncing.collectAsState()
    val update by g.updates.state.collectAsState()
    var confirmRemove by remember { mutableStateOf(false) }
    var confirmSignOut by remember { mutableStateOf(false) }
    fun open(url: String) = runCatching { context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))) }

    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(padding)) {
        ScreenTitle("Settings")

        Group("Server") {
            Line(g.settings.serverUrl ?: "Not set", when (state) {
                Connectivity.State.Online -> "Connected" + (user?.let { " as ${it.username}" } ?: "")
                Connectivity.State.Offline -> "Not reachable: playing what is saved on this phone"
                Connectivity.State.SignedOut -> "Signed out"
                Connectivity.State.Checking -> "Checking…"
                Connectivity.State.NotConfigured -> "No server"
            })
            note?.let { Text(it, color = Grail.Pink, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(vertical = 4.dp)) }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = {
                    scope.launch {
                        g.connectivity.check()
                        runCatching { g.library.sync() }.onFailure { g.player.say(it.message ?: "Couldn't sync") }
                        runCatching { g.playlists.sync() }
                    }
                }, enabled = !syncing) { Text(if (syncing) "Syncing…" else "Sync now") }
                OutlinedButton(onClick = { confirmSignOut = true }) { Text("Sign out") }
            }
        }

        if (state == Connectivity.State.Online && user?.isAdmin == true) {
            Group("Server admin") {
                Link("Open server admin", "Sources, the Soulseek account, settings, people") { onAdmin() }
            }
        }

        Group("Theme") {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                listOf("System", "Light", "Dark").forEach { t ->
                    FilterChip(theme.equals(t, ignoreCase = true), { onTheme(t.lowercase()) }, label = { Text(t) })
                }
            }
        }

        Group("On this phone") {
            Line("${saved.size} tracks saved", formatBytes(saved.values.sum()))
            TextButton(onClick = { confirmRemove = true }, enabled = saved.isNotEmpty()) { Text("Remove all") }
        }

        if (state == Connectivity.State.Online) AddMusic()

        Group("Updates") {
            Line("Grail ${g.updates.currentVersion} (${BuildConfig.VERSION_CODE})", "From github.com/${g.updates.repo}")
            when (val u = update) {
                is Updates.State.Available -> {
                    Text("Version ${u.release.version} is out.", color = Grail.Pink)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(onClick = { scope.launch { g.updates.install(u.release) } }) { Text("Install") }
                        TextButton(onClick = { g.updates.skip(u.release) }) { Text("Skip") }
                    }
                }
                is Updates.State.Downloading -> LinearProgressIndicator(progress = { u.progress }, modifier = Modifier.fillMaxWidth())
                is Updates.State.Failed -> Text(u.message, color = Grail.Pink)
                Updates.State.Idle -> OutlinedButton(onClick = {
                    scope.launch { if (g.updates.check(force = true) == null) g.player.say("You have the latest version") }
                }) { Text("Check for updates") }
            }
        }

        Group("About") {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Line("Made by ${About.DEVELOPER}", "Grail is free and open source.")
                Spacer(Modifier.width(10.dp))
                UkraineFlag()
            }
            Line("Why “Grail”?", About.WHY)
            Link("Write to us", About.EMAIL) {
                runCatching {
                    context.startActivity(Intent(Intent.ACTION_SENDTO, Uri.parse("mailto:${About.EMAIL}?subject=Grail")))
                }
            }
            Link("Buy me a coffee", "buymeacoffee.com/grailstudio") { open(About.COFFEE) }
            Link("Source code", About.source.removePrefix("https://")) { open(About.source) }
        }
        Spacer(Modifier.height(24.dp))
    }

    if (confirmRemove) {
        AlertDialog(
            onDismissRequest = { confirmRemove = false },
            title = { Text("Remove all saved music?") },
            text = { Text("It stays on your server; only this phone's copies go.") },
            confirmButton = { TextButton(onClick = { confirmRemove = false; g.saves.removeAll() }) { Text("Remove") } },
            dismissButton = { TextButton(onClick = { confirmRemove = false }) { Text("Cancel") } },
        )
    }
    if (confirmSignOut) {
        AlertDialog(
            onDismissRequest = { confirmSignOut = false },
            title = { Text("Sign out?") },
            text = { Text("Music saved on this phone stays until you remove it.") },
            confirmButton = {
                TextButton(onClick = {
                    confirmSignOut = false
                    scope.launch {
                        g.api.logout()
                        g.forgetServerData()
                        g.connectivity.setSignedIn(null)
                    }
                }) { Text("Sign out") }
            },
            dismissButton = { TextButton(onClick = { confirmSignOut = false }) { Text("Cancel") } },
        )
    }
}

/** Settings → Add music: files or a folder from the phone go to the server's inbox. */
@Composable
private fun AddMusic() {
    val g = GrailApp.graph
    val progress by g.uploads.progress.collectAsState()
    val status by g.uploads.status.collectAsState()
    val files = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        if (uris.isNotEmpty()) g.uploads.sendFiles(uris)
    }
    val folder = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
        if (uri != null) g.uploads.sendFolder(uri)
    }
    LaunchedEffect(Unit) { g.uploads.refresh() }
    Group("Add music") {
        Text(
            "Music files or whole folders from this phone go to your server. Grail tags them and files them into the library.",
            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(vertical = 6.dp)) {
            OutlinedButton(onClick = { files.launch(arrayOf("audio/*", "application/octet-stream")) }, enabled = !progress.sending) { Text("Choose files") }
            OutlinedButton(onClick = { folder.launch(null) }, enabled = !progress.sending) { Text("Choose a folder") }
        }
        if (progress.sending) {
            Text(
                "Sending ${minOf(progress.done + progress.failed + 1, progress.total)} of ${progress.total} · " +
                    "${formatBytes(progress.bytesSent)} of ${formatBytes(progress.bytesTotal)}",
                style = MaterialTheme.typography.bodySmall,
            )
            LinearProgressIndicator(progress = { progress.fraction }, modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp))
            Text("Keep Grail open while it sends.", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        progress.message?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
        status?.current?.let { Text("Filing: ${it.substringAfterLast('/')}", style = MaterialTheme.typography.bodySmall) }
        status?.log?.take(6)?.forEach { e ->
            Row(Modifier.fillMaxWidth().padding(vertical = 2.dp)) {
                Text(e.label, color = tint(e.status), style = MaterialTheme.typography.bodySmall, modifier = Modifier.width(84.dp))
                Column(Modifier.weight(1f)) {
                    Text(e.name, style = MaterialTheme.typography.bodySmall, maxLines = 1)
                    (e.message ?: e.album)?.let { Text(it, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 2) }
                }
            }
        }
    }
}

private fun tint(status: String): Color = when (status) {
    "added" -> Color(0xFF3A8F5C)
    "duplicate" -> Grail.Shell
    else -> Grail.Pink
}

@Composable
private fun Group(title: String, content: @Composable () -> Unit) {
    Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp)) {
        Text(title, style = MaterialTheme.typography.titleMedium, color = Grail.Pink)
        Spacer(Modifier.height(4.dp))
        content()
    }
    HorizontalDivider(Modifier.padding(horizontal = 16.dp), color = MaterialTheme.colorScheme.outline.copy(alpha = 0.3f))
}

@Composable
private fun Line(title: String, subtitle: String?) {
    Column(Modifier.padding(vertical = 4.dp)) {
        Text(title)
        subtitle?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
    }
}

@Composable
private fun Link(title: String, subtitle: String, onClick: () -> Unit) {
    Column(Modifier.fillMaxWidth().clickable(onClick = onClick).padding(vertical = 8.dp)) {
        Text(title, color = Grail.Pink)
        Text(subtitle, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

fun formatBytes(b: Long): String = when {
    b >= 1L shl 30 -> String.format(java.util.Locale.ROOT, "%.1f GB", b / (1L shl 30).toDouble())
    b >= 1L shl 20 -> "${b / (1L shl 20)} MB"
    b >= 1L shl 10 -> "${b / (1L shl 10)} KB"
    else -> "$b B"
}

/** A flat flag of Ukraine. */
@Composable
private fun UkraineFlag() {
    Column(Modifier.size(24.dp, 16.dp).clip(RoundedCornerShape(2.dp))) {
        Box(Modifier.fillMaxWidth().weight(1f).background(Color(0xFF0057B7)))
        Box(Modifier.fillMaxWidth().weight(1f).background(Color(0xFFFFD700)))
    }
}
