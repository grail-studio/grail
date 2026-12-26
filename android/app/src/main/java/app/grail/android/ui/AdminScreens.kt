@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)

package app.grail.android.ui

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
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import app.grail.android.GrailApp
import app.grail.android.core.NewSoulseekAccount
import app.grail.android.core.Person
import app.grail.android.core.ServerSettings
import app.grail.android.core.Sources
import app.grail.android.core.UpdateStatus
import app.grail.android.core.startUpdate
import app.grail.android.core.updateStatus
import app.grail.android.core.addPerson
import app.grail.android.core.deletePerson
import app.grail.android.core.people
import app.grail.android.core.saveServerSettings
import app.grail.android.core.scanLibrary
import app.grail.android.core.serverSettingsOrNull
import app.grail.android.core.setAdmin
import app.grail.android.core.setSource
import app.grail.android.core.soulseekLogin
import app.grail.android.core.soulseekNewAccount
import app.grail.android.core.sources
import kotlinx.coroutines.launch
import app.grail.android.core.tr

/**
 * Settings → Server admin (admins only): download sources, the Soulseek
 * account, the server's settings, people, and a scan of the music folder.
 * What the server doesn't offer (an older one) isn't shown.
 */
@Composable
fun AdminScreen(padding: PaddingValues) {
    val g = GrailApp.graph
    val scope = rememberCoroutineScope()
    val me by g.connectivity.user.collectAsState()

    var loading by remember { mutableStateOf(true) }
    var busy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<String?>(null) }
    var failed by remember { mutableStateOf(false) }

    var sources by remember { mutableStateOf<Sources?>(null) }
    var update by remember { mutableStateOf<UpdateStatus?>(null) }
    var askUpdate by remember { mutableStateOf(false) }
    var updating by remember { mutableStateOf(false) }
    var settings by remember { mutableStateOf<ServerSettings?>(null) }
    var people by remember { mutableStateOf<List<Person>>(emptyList()) }
    val edited = remember { mutableStateMapOf<String, String>() }

    var slUser by remember { mutableStateOf("") }
    var slPass by remember { mutableStateOf("") }
    var askNew by remember { mutableStateOf(false) }
    var created by remember { mutableStateOf<NewSoulseekAccount?>(null) }

    var newName by remember { mutableStateOf("") }
    var newPass by remember { mutableStateOf("") }
    var newAdmin by remember { mutableStateOf(false) }
    var toDelete by remember { mutableStateOf<Person?>(null) }
    var scanning by remember { mutableStateOf(false) }

    suspend fun load() {
        sources = runCatching { g.api.sources() }.getOrNull()
        update = runCatching { g.api.updateStatus() }.getOrNull()
        settings = runCatching { g.api.serverSettingsOrNull() }.getOrNull()
        people = runCatching { g.api.people() }.getOrDefault(people)
        if (slUser.isBlank()) slUser = settings?.item("soulseek_username")?.value.orEmpty()
    }

    /** One call at a time; its error (or [done]) shows under the title. */
    fun act(done: String? = null, work: suspend () -> Unit) {
        if (busy) return
        busy = true
        message = null
        scope.launch {
            try {
                work()
                // Not over what the work itself said (a scan's result).
                if (done != null) message = done
                failed = false
            } catch (e: Exception) {
                message = e.message ?: tr("Something went wrong")
                failed = true
            }
            runCatching { load() }
            busy = false
            scanning = false
        }
    }

    LaunchedEffect(Unit) {
        load()
        loading = false
    }

    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(padding).imePadding()) {
        ScreenTitle(tr("Server admin"))
        if (loading || busy) LinearProgressIndicator(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp))
        message?.let {
            Text(it, color = if (failed) Grail.Pink else MaterialTheme.colorScheme.primary,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp))
        }

        update?.let { u ->
            AdminGroup(tr("Updates")) {
                val ver = when (u.version) { "dev" -> tr("built from source"); "unknown" -> tr("an older version"); else -> u.version }
                Text(when {
                    updating || u.updating -> tr("Updating… the server is back in a minute or two.")
                    u.available -> tr("{0} is out (this server runs {1}).", u.latest.ifBlank { tr("A new version") }, ver)
                    else -> tr("Up to date: {0}", ver)
                })
                if (u.canUpdate) {
                    if (u.available && !(updating || u.updating)) {
                        Button(onClick = { askUpdate = true }, enabled = !busy,
                            modifier = Modifier.padding(top = 6.dp)) { Text(tr("Update now")) }
                    }
                    SwitchLine(tr("Update by itself"), tr("A new release is installed at night, between 4 and 5."), u.auto, !busy) { on ->
                        act { g.api.saveServerSettings(mapOf("auto_update" to if (on) "true" else "false")) }
                    }
                } else {
                    Hint(tr("To update, in Grail's folder on the server:"))
                    SelectionContainer { Text(u.manual, style = MaterialTheme.typography.bodySmall) }
                    Hint(tr("Running the installer again once adds the Update key here."))
                }
                if (u.releaseUrl.isNotBlank()) {
                    val uri = androidx.compose.ui.platform.LocalUriHandler.current
                    TextButton(onClick = { uri.openUri(u.releaseUrl) }) { Text(tr("What's new")) }
                }
            }
        }

        // Sources: the same switches as the web's Settings → Sources.
        sources?.let { s ->
            AdminGroup(tr("Sources")) {
                SwitchLine("Soulseek",
                    if (s.soulseek.connected) tr("Connected as {0}", s.soulseek.user.orEmpty()) else tr("Not connected"),
                    s.sources["soulseek"] ?: false, !busy) { on -> act { sources = g.api.setSource("soulseek", on) } }
                SwitchLine("YouTube", tr("Only when you choose it: lossy, as a fallback."),
                    s.sources["youtube"] ?: false, !busy) { on -> act { sources = g.api.setSource("youtube", on) } }
                Hint(tr("Off: Grail doesn't search or download there, for everyone on this server."))
            }
        }

        settings?.let { st ->
            val locked = st.item("soulseek_username")?.fromEnv == true
            AdminGroup(tr("Soulseek account")) {
                Text(st.soulseek.status, style = MaterialTheme.typography.bodySmall)
                if (locked) {
                    Hint(tr("Set by the server's environment; change it there."))
                } else {
                    OutlinedTextField(slUser, { slUser = it }, Modifier.fillMaxWidth(), label = { Text(tr("Username")) }, singleLine = true)
                    OutlinedTextField(slPass, { slPass = it }, Modifier.fillMaxWidth(), singleLine = true,
                        label = { Text(if (st.item("soulseek_password")?.isSet == true) tr("Password (saved; leave empty to keep)") else tr("Password")) },
                        visualTransformation = PasswordVisualTransformation())
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 6.dp)) {
                        Button(onClick = {
                            act(tr("Connected")) { g.api.soulseekLogin(slUser.trim(), slPass); slPass = "" }
                        }, enabled = !busy && slUser.isNotBlank()) { Text(tr("Save and connect")) }
                        OutlinedButton(onClick = { askNew = true }, enabled = !busy) { Text(tr("New account")) }
                    }
                    Hint(tr("A name nobody has yet creates a new account on first login."))
                    created?.let { acc ->
                        SelectionContainer {
                            Column(Modifier.padding(top = 6.dp)) {
                                Text(tr("Username: {0}", acc.username))
                                Text(tr("Password: {0}", acc.password))
                            }
                        }
                        Hint(tr("Note the password down: it isn't shown again."))
                    }
                }
            }

            val groups = st.settings.filter { it.group != "soulseek" && it.group != "updates" }.groupBy { it.groupLabel.ifBlank { it.group } }
            groups.forEach { (label, items) ->
                AdminGroup(label) {
                    items.forEach { item -> SettingField(item, edited, enabled = !busy) }
                }
            }
            if (groups.isNotEmpty()) {
                Row(Modifier.padding(horizontal = 16.dp, vertical = 8.dp)) {
                    Button(onClick = {
                        act(tr("Saved")) {
                            settings = g.api.saveServerSettings(edited.toMap())
                            edited.clear()
                        }
                    }, enabled = !busy && edited.isNotEmpty()) { Text(tr("Save settings")) }
                }
            }
        }

        AdminGroup(tr("People")) {
            people.forEach { p ->
                Row(Modifier.fillMaxWidth().padding(vertical = 2.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text(p.username + if (p.id == me?.id) tr(" (you)") else "", Modifier.weight(1f))
                    Text(tr("Admin"), style = MaterialTheme.typography.bodySmall)
                    Checkbox(p.isAdmin, { on -> act { g.api.setAdmin(p.id, on) } }, enabled = !busy && p.id != me?.id)
                    TextButton(onClick = { toDelete = p }, enabled = !busy && p.id != me?.id) { Text(tr("Remove"), color = Grail.Pink) }
                }
            }
            Spacer(Modifier.height(6.dp))
            OutlinedTextField(newName, { newName = it }, Modifier.fillMaxWidth(), label = { Text(tr("New person's username")) }, singleLine = true)
            OutlinedTextField(newPass, { newPass = it }, Modifier.fillMaxWidth(), label = { Text(tr("Their password")) }, singleLine = true,
                visualTransformation = PasswordVisualTransformation())
            Row(verticalAlignment = Alignment.CenterVertically) {
                Checkbox(newAdmin, { newAdmin = it })
                Text(tr("Admin"))
                Spacer(Modifier.weight(1f))
                Button(onClick = {
                    act(tr("Added {0}", newName.trim())) {
                        g.api.addPerson(newName.trim(), newPass, newAdmin)
                        newName = ""; newPass = ""; newAdmin = false
                    }
                }, enabled = !busy && newName.isNotBlank() && newPass.isNotEmpty()) { Text(tr("Add")) }
            }
        }

        AdminSpeakers(people, busy) { d, w -> act(d, w) }
        AdminSharing(busy) { d, w -> act(d, w) }
        AdminLyrics(busy) { d, w -> act(d, w) }
        AdminBlocked(busy) { d, w -> act(d, w) }

        if (settings != null) {
            AdminGroup(tr("Music folder")) {
                Hint(tr("Adds music copied into the library folder by hand. Nothing is moved or renamed."))
                OutlinedButton(onClick = {
                    scanning = true
                    act {
                        val r = g.api.scanLibrary()
                        scanning = false
                        message = when {
                            r.running -> tr("Still scanning on the server")
                            r.added == null -> tr("Scan failed (see the server's log)")
                            r.added == 0 -> tr("Nothing new")
                            else -> tr("Added {0} tracks", r.added)
                        }
                        if (r.added != null && r.added > 0) g.library.sync()
                    }
                }, enabled = !busy) { Text(if (scanning) tr("Scanning…") else tr("Scan the music folder")) }
            }
        }
        Spacer(Modifier.height(24.dp))
    }

    if (askNew) {
        AlertDialog(
            onDismissRequest = { askNew = false },
            title = { Text(tr("Make a new Soulseek account?")) },
            text = { Text(tr("Grail picks a free name and a password and switches to them. The current login is replaced.")) },
            confirmButton = {
                TextButton(onClick = {
                    askNew = false
                    act(tr("Connected")) {
                        val acc = g.api.soulseekNewAccount()
                        created = acc
                        slUser = acc.username
                        slPass = ""
                    }
                }) { Text(tr("Make it")) }
            },
            dismissButton = { TextButton(onClick = { askNew = false }) { Text(tr("Cancel")) } },
        )
    }
    if (askUpdate) {
        AlertDialog(
            onDismissRequest = { askUpdate = false },
            title = { Text(tr("Update Grail now?")) },
            text = { Text(tr("The server restarts: music stops for a minute or two.")) },
            confirmButton = {
                TextButton(onClick = {
                    askUpdate = false
                    act { g.api.startUpdate(); updating = true }
                }) { Text(tr("Update now")) }
            },
            dismissButton = { TextButton(onClick = { askUpdate = false }) { Text(tr("Cancel")) } },
        )
    }
    toDelete?.let { p ->
        AlertDialog(
            onDismissRequest = { toDelete = null },
            title = { Text(tr("Remove {0}?", p.username)) },
            text = { Text(tr("Their playlists and likes are removed. Tracks they downloaded stay in the library.")) },
            confirmButton = {
                TextButton(onClick = { toDelete = null; act(tr("Removed")) { g.api.deletePerson(p.id) } }) { Text(tr("Remove"), color = Grail.Pink) }
            },
            dismissButton = { TextButton(onClick = { toDelete = null }) { Text(tr("Cancel")) } },
        )
    }
}

@Composable
private fun SettingField(s: ServerSettings.Item, edited: MutableMap<String, String>, enabled: Boolean) {
    val value = edited[s.key] ?: s.value
    fun set(v: String) { if (v == s.value) edited.remove(s.key) else edited[s.key] = v }
    val on = enabled && !s.fromEnv
    Column(Modifier.padding(vertical = 4.dp)) {
        when (s.kind) {
            "bool" -> SwitchLine(s.label, null, value == "true", on) { set(if (it) "true" else "false") }
            "choice" -> {
                Text(s.label)
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    s.choices.forEachIndexed { i, c ->
                        FilterChip(value == c, { set(c) }, label = { Text(s.choiceLabels.getOrNull(i) ?: c) }, enabled = on)
                    }
                }
            }
            else -> OutlinedTextField(
                value, ::set, Modifier.fillMaxWidth(), enabled = on,
                label = { Text(s.label) },
                placeholder = { Text(if (s.secret && s.isSet) tr("Saved; leave empty to keep") else tr("Not set")) },
                singleLine = s.kind != "textarea",
                visualTransformation = if (s.secret) PasswordVisualTransformation() else androidx.compose.ui.text.input.VisualTransformation.None,
            )
        }
        val note = if (s.fromEnv) tr("Set by the server's environment ({0})", s.env.orEmpty()) else s.help
        if (note.isNotBlank()) Hint(note)
    }
}

@Composable
private fun SwitchLine(title: String, subtitle: String?, checked: Boolean, enabled: Boolean, onChange: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(title)
            subtitle?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
        }
        Switch(checked, onChange, enabled = enabled)
    }
}

@Composable
private fun Hint(text: String) {
    Text(text, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = Modifier.padding(vertical = 2.dp))
}

@Composable
private fun AdminGroup(title: String, content: @Composable () -> Unit) {
    Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp)) {
        Text(title, style = MaterialTheme.typography.titleMedium, color = Grail.Pink)
        Spacer(Modifier.height(4.dp))
        content()
    }
    HorizontalDivider(Modifier.padding(horizontal = 16.dp), color = MaterialTheme.colorScheme.outline.copy(alpha = 0.3f))
}
