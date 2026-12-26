package app.grail.android.ui

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Checkbox
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.media3.common.util.UnstableApi
import app.grail.android.GrailApp
import app.grail.android.core.AdminSpeaker
import app.grail.android.core.BlockedScan
import app.grail.android.core.FoundSpeakers
import app.grail.android.core.LyricsBackfill
import app.grail.android.core.PendingSpeaker
import app.grail.android.core.Person
import app.grail.android.core.SharingStatus
import app.grail.android.core.Speaker
import app.grail.android.core.addFoundSpeaker
import app.grail.android.core.adminAddSpeaker
import app.grail.android.core.adminDeleteSpeaker
import app.grail.android.core.adminNewToken
import app.grail.android.core.adminSetMembers
import app.grail.android.core.adminSpeakers
import app.grail.android.core.answerSpeaker
import app.grail.android.core.blockedTracks
import app.grail.android.core.deleteTracks
import app.grail.android.core.foundSpeakers
import app.grail.android.core.lyricsBackfill
import app.grail.android.core.pendingSpeakers
import app.grail.android.core.searchSpeakers
import app.grail.android.core.setSharing
import app.grail.android.core.sharing
import app.grail.android.core.startLyricsBackfill
import app.grail.android.core.syncSharing
import app.grail.android.core.tr
import kotlinx.coroutines.delay

/** A section title and its contents, as the other admin sections. */
@Composable
private fun Part(title: String, content: @Composable () -> Unit) {
    Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp)) {
        Text(title, fontFamily = Grail.Hand, fontSize = 22.sp, color = LocalGrail.current.text)
        Spacer(Modifier.height(6.dp))
        content()
    }
}

@Composable
private fun Note(text: String) =
    Text(text, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = Modifier.padding(vertical = 4.dp))

/**
 * Speakers (iOS AdminSpeakersView): find them on the network, the ones asking
 * to connect, who may use each, its start command, a new token, delete, add by hand.
 */
@androidx.annotation.OptIn(UnstableApi::class)
@Composable
fun AdminSpeakers(people: List<Person>, busy: Boolean, act: (String?, suspend () -> Unit) -> Unit) {
    val g = GrailApp.graph
    val context = LocalContext.current
    var speakers by remember { mutableStateOf<List<AdminSpeaker>>(emptyList()) }
    var live by remember { mutableStateOf<Map<String, Speaker>>(emptyMap()) }
    var pending by remember { mutableStateOf<List<PendingSpeaker>>(emptyList()) }
    var found by remember { mutableStateOf<FoundSpeakers?>(null) }
    var searching by remember { mutableStateOf(false) }
    var name by remember { mutableStateOf("") }
    var adding by remember { mutableStateOf<FoundSpeakers.Item?>(null) }
    var addingName by remember { mutableStateOf("") }
    var renewing by remember { mutableStateOf<AdminSpeaker?>(null) }
    var deleting by remember { mutableStateOf<AdminSpeaker?>(null) }
    var openMembers by remember { mutableStateOf<String?>(null) }
    var reload by remember { mutableStateOf(0) }

    LaunchedEffect(reload) {
        speakers = runCatching { g.api.adminSpeakers() }.getOrDefault(speakers)
        live = runCatching { g.api.speakers() }.getOrDefault(emptyList()).associateBy { it.id }
        pending = runCatching { g.api.pendingSpeakers() }.getOrDefault(emptyList())
    }
    LaunchedEffect(searching) {
        if (!searching) return@LaunchedEffect
        runCatching { g.api.searchSpeakers() }
        repeat(18) {
            delay(2000)
            found = runCatching { g.api.foundSpeakers() }.getOrNull() ?: found
            if (found?.finder == false) { searching = false; return@LaunchedEffect }
        }
        searching = false
    }
    fun run(note: String?, work: suspend () -> Unit) = act(note) { work(); reload++ }

    Part(tr("Speakers")) {
        GrailButton(if (searching) tr("Searching…") else tr("Search for speakers"), { searching = true },
            Modifier.fillMaxWidth(), enabled = !searching)
        val fresh = found?.speakers.orEmpty().filter { !it.added }
        fresh.forEach { item ->
            Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(item.name, color = LocalGrail.current.text)
                    Text("${item.place} · ${item.detail}", style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                GrailChip(tr("Add"), { addingName = item.name; adding = item }, active = true)
            }
        }
        found?.let { f ->
            if (!searching && !f.finder) Note(tr("The speaker finder isn't running on the server. Run the installer once more in Grail's folder: it brings the setup up to date and keeps your music."))
            else if (!searching && fresh.isEmpty()) Note(tr("Nothing new found. The speaker has to be on and in the same network as the server; a Bluetooth one in pairing mode and near the server."))
        }
        if (pending.isNotEmpty()) {
            Text(tr("Wants to connect"), fontWeight = FontWeight.SemiBold, color = LocalGrail.current.text, modifier = Modifier.padding(top = 10.dp))
            pending.forEach { p ->
                Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Column(Modifier.weight(1f)) {
                        Text(p.name, color = LocalGrail.current.text)
                        Text(tr("Code {0}", p.code), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    GrailChip(tr("Dismiss"), { run(null) { g.api.answerSpeaker(p.code, false) } })
                    GrailChip(tr("Add"), { run(tr("{0} connects in a few seconds", p.name)) { g.api.answerSpeaker(p.code, true) } }, active = true)
                }
            }
        }
        speakers.forEach { sp ->
            val l = live[sp.id]
            val status = if (l == null || !l.online) tr("Offline") else l.playingFor?.let { tr("For {0}", it) } ?: tr("Online")
            Column(Modifier.fillMaxWidth().padding(top = 12.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(sp.name, fontFamily = Grail.Hand, fontSize = 19.sp, color = LocalGrail.current.text, modifier = Modifier.weight(1f))
                    Text(status, style = MaterialTheme.typography.bodySmall, color = if (l?.online == true) Grail.Pink else MaterialTheme.colorScheme.onSurfaceVariant)
                }
                Row(Modifier.padding(top = 6.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    GrailChip(tr("Who may use it"), { openMembers = if (openMembers == sp.id) null else sp.id }, active = openMembers == sp.id)
                    val server = g.settings.serverUrl
                    if (sp.token != null && !server.isNullOrBlank()) GrailChip(tr("Copy the start command"), {
                        val n = sp.name.replace("'", "'\\''")
                        val line = "python -m player.cast_client --server $server --name '$n' --token ${sp.token}"
                        (context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager)
                            .setPrimaryClip(ClipData.newPlainText("Grail speaker", line))
                        g.player.say(tr("Copied"))
                    })
                }
                if (openMembers == sp.id) people.forEach { u ->
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(u.isAdmin || u.id in sp.members, { on ->
                            val m = if (on) sp.members + u.id else sp.members - u.id
                            run(null) { g.api.adminSetMembers(sp.id, m) }
                        }, enabled = !busy && !u.isAdmin)
                        Text(u.username, color = LocalGrail.current.text)
                    }
                }
                Row(Modifier.padding(top = 6.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    GrailChip(tr("New token…"), { renewing = sp })
                    GrailChip(tr("Delete {0}", sp.name), { deleting = sp })
                }
            }
        }
        Text(tr("Add by hand"), fontWeight = FontWeight.SemiBold, color = LocalGrail.current.text, modifier = Modifier.padding(top = 14.dp))
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedTextField(name, { name = it }, Modifier.weight(1f), label = { Text(tr("Name, e.g. Kitchen")) }, singleLine = true)
            GrailChip(tr("Add"), {
                val text = name.trim()
                if (text.isNotEmpty()) run(tr("Added. Start it with its command")) { g.api.adminAddSpeaker(text); name = "" }
            })
        }
        Note(tr("Easier: start the speaker with only the server's address. It shows a code and appears at the top of this page. Admins may use every speaker."))
    }

    adding?.let { item ->
        androidx.compose.material3.AlertDialog(
            onDismissRequest = { adding = null },
            containerColor = LocalGrail.current.paper,
            title = { Text(tr("Name in the app")) },
            text = { OutlinedTextField(addingName, { addingName = it }, label = { Text(tr("Name")) }, singleLine = true) },
            confirmButton = {
                GrailChip(tr("Add"), {
                    adding = null
                    act(tr("Added. It connects in a few seconds")) {
                        g.api.addFoundSpeaker(item.uid, addingName)
                        found = runCatching { g.api.foundSpeakers() }.getOrNull()
                        reload++
                    }
                }, active = true)
            },
            dismissButton = { GrailChip(tr("Cancel"), { adding = null }) },
        )
    }
    renewing?.let { sp ->
        ChoiceSheet(tr("New token for {0}?", sp.name), tr("The speaker stops working until it is started with the new one."),
            listOf(Choice(tr("Issue a new token"), destructive = true) { run(tr("Start the speaker with its new command")) { g.api.adminNewToken(sp.id) } })) { renewing = null }
    }
    deleting?.let { sp ->
        ChoiceSheet(tr("Delete {0}?", sp.name), null,
            listOf(Choice(tr("Delete {0}", sp.name), destructive = true) { run(null) { g.api.adminDeleteSpeaker(sp.id) } })) { deleting = null }
    }
}

/** Sharing on Soulseek: only the playlist "Shared". */
@androidx.annotation.OptIn(UnstableApi::class)
@Composable
fun AdminSharing(busy: Boolean, act: (String?, suspend () -> Unit) -> Unit) {
    val g = GrailApp.graph
    var status by remember { mutableStateOf<SharingStatus?>(null) }
    LaunchedEffect(Unit) { status = runCatching { g.api.sharing() }.getOrNull() }
    val s = status ?: return
    Part(tr("Sharing")) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(tr("Share on Soulseek"), color = LocalGrail.current.text)
                Text(tr("Files shared") + ": ${s.fileCount}", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Switch(s.enabled, { on -> act(null) { status = g.api.setSharing(on) } }, enabled = !busy,
                colors = SwitchDefaults.colors(checkedTrackColor = Grail.Pink, checkedThumbColor = Grail.Window))
        }
        if (s.enabled) GrailButton(tr("Update from the playlist"), { act(tr("Updated")) { status = g.api.syncSharing() } },
            Modifier.fillMaxWidth().padding(top = 8.dp), enabled = !busy)
        Note(tr("Only the tracks in the playlist “Shared” are offered to other people, never the whole library. Off removes them all from sharing."))
    }
}

/** Find the missing lyrics for the whole library, on the server. */
@androidx.annotation.OptIn(UnstableApi::class)
@Composable
fun AdminLyrics(busy: Boolean, act: (String?, suspend () -> Unit) -> Unit) {
    val g = GrailApp.graph
    var state by remember { mutableStateOf<LyricsBackfill?>(null) }
    var soulseek by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) {
        while (true) {
            state = runCatching { g.api.lyricsBackfill() }.getOrNull() ?: state
            delay(if (state?.running == true) 3000 else 30_000)
        }
    }
    val st = state ?: return
    Part(tr("Lyrics")) {
        if (st.running) {
            Text(tr("Looking: {0} of {1}", st.done ?: 0, st.total ?: 0), color = LocalGrail.current.text)
        } else {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Checkbox(soulseek, { soulseek = it })
                Text(tr("Look on Soulseek too"), color = LocalGrail.current.text)
            }
            GrailButton(tr("Find the missing lyrics"), { act(null) { state = g.api.startLyricsBackfill(soulseek) } },
                Modifier.fillMaxWidth(), enabled = !busy)
        }
        Note(tr("Goes through the library's tracks without lyrics. It runs on the server: you can close the app. With Soulseek it takes much longer."))
    }
}

/** Artists from a blocked country already in the library: find them and delete their tracks. */
@androidx.annotation.OptIn(UnstableApi::class)
@Composable
fun AdminBlocked(busy: Boolean, act: (String?, suspend () -> Unit) -> Unit) {
    val g = GrailApp.graph
    var scan by remember { mutableStateOf<BlockedScan?>(null) }
    var checking by remember { mutableStateOf(false) }
    val picked = remember { mutableStateListOf<Int>() }
    var confirm by remember { mutableStateOf(false) }
    Part(tr("Blocked artists")) {
        Note(tr("New downloads by artists from a blocked country are refused. This finds what got into the library earlier."))
        GrailButton(if (checking) tr("Checking artists") else tr("Check the library"), {
            checking = true
            act(null) {
                try {
                    val s = g.api.blockedTracks()
                    scan = s
                    picked.clear(); picked.addAll(s.artists.flatMap { a -> a.tracks.map { it.id } })
                } finally { checking = false }
            }
        }, Modifier.fillMaxWidth(), enabled = !busy && !checking)
        scan?.let { s ->
            if (s.unchecked > 0) Note(tr("{0} of {1} checked", s.checked, s.total))
            if (s.artists.isEmpty()) Note(tr("Nothing found"))
            s.artists.forEach { a ->
                Text(a.name, fontWeight = FontWeight.SemiBold, color = LocalGrail.current.text, modifier = Modifier.padding(top = 8.dp))
                a.tracks.forEach { t ->
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(t.id in picked, { on -> if (on) picked += t.id else picked -= t.id })
                        Text(listOfNotNull(t.title, t.album).joinToString(" · "), color = LocalGrail.current.text, maxLines = 1)
                    }
                }
            }
            if (picked.isNotEmpty()) GrailButton(tr("Delete {0} tracks from the server…", picked.size), { confirm = true },
                Modifier.fillMaxWidth().padding(top = 8.dp), enabled = !busy)
        }
    }
    if (confirm) {
        val ids = picked.toList()
        ChoiceSheet(tr("Delete {0} tracks for good?", ids.size), tr("The files are removed from the server's disk for everyone."),
            listOf(Choice(tr("Delete {0} tracks", ids.size), destructive = true) {
                act(null) {
                    val (deleted, errors) = g.api.deleteTracks(ids)
                    g.player.say(tr("Deleted {0} tracks", deleted.size))
                    if (errors.isNotEmpty()) throw Exception(tr("{0} could not be deleted: {1}", errors.size, errors[0]))
                    scan = g.api.blockedTracks(); picked.clear()
                    g.library.syncInBackground()
                }
            })) { confirm = false }
    }
}
