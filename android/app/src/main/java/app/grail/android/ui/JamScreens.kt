package app.grail.android.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Groups
import androidx.compose.material.icons.filled.Person
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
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
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.media3.common.util.UnstableApi
import app.grail.android.GrailApp
import app.grail.android.core.JamState
import app.grail.android.core.tr
import kotlinx.coroutines.launch

/** The jam key: pink while there is a jam (yours with guests in, or someone's you're in). */
@androidx.annotation.OptIn(UnstableApi::class)
@Composable
fun JamChip() {
    val g = GrailApp.graph
    val jam by g.jam.state.collectAsState()
    val st by g.player.state.collectAsState()
    var open by remember { mutableStateOf(false) }
    GrailChip(Icons.Filled.Groups, tr("Jam"), { open = true }, active = st.jamRoom != null || jam.guests.any { it.joined })
    if (open) JamSheet { open = false }
}

/**
 * The jam, as on iOS (JamViews.swift): the one you're in (leave it), or your
 * own (guests, invite people, who may choose the speaker, hand it over, end it),
 * and invitations to others'.
 */
@androidx.annotation.OptIn(UnstableApi::class)
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun JamSheet(onDismiss: () -> Unit) {
    val g = GrailApp.graph
    val jam by g.jam.state.collectAsState()
    val st by g.player.state.collectAsState()
    var handOver by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) { g.jam.refresh() }
    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = LocalGrail.current.paper) {
        LazyColumn(Modifier.fillMaxWidth().fillMaxHeight(0.85f)) {
            item {
                Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text(tr("Jam"), fontFamily = Grail.Hand, fontSize = 24.sp, color = LocalGrail.current.text, modifier = Modifier.weight(1f))
                    GrailChip(tr("Done"), onDismiss)
                }
            }
            val joined = jam.joined
            if (joined != null && st.jamRoom != null) {
                item {
                    PageSection(tr("You're in {0}'s jam", joined.hostName), tr("What you pick plays next for everyone."))
                    GrailButton(tr("Leave the jam"), { g.jam.leave(); onDismiss() }, Modifier.fillMaxWidth().padding(16.dp))
                }
            } else {
                if (joined != null) item {
                    // The server has us in a jam, this phone isn't following it (it slept, or music started here).
                    PageSection(tr("You're in {0}'s jam", joined.hostName))
                    Row(Modifier.padding(horizontal = 16.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        GrailButton(tr("Control it from this phone"), { g.scope.launch { g.player.joinJam(joined.hostId, joined.hostName) }; onDismiss() },
                            Modifier.weight(1f), prominent = true)
                        GrailButton(tr("Leave the jam"), { g.jam.leave() }, Modifier.weight(1f))
                    }
                }
                if (jam.invites.isNotEmpty()) {
                    item { PageSection(tr("Invitations")) }
                    items(jam.invites, key = { "i${it.hostId}" }) { inv ->
                        Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Text(tr("{0} invites you", inv.hostName), color = LocalGrail.current.text, modifier = Modifier.weight(1f))
                            GrailChip(tr("Join"), { g.jam.join(inv); onDismiss() }, active = true)
                            GrailChip(tr("Decline"), { g.jam.decline(inv) })
                        }
                    }
                }
                item {
                    PageSection(tr("Your jam"),
                        tr("Invite people below. They see your queue and add to it from their phone or browser; the music plays where you play it."))
                }
                items(jam.guests, key = { "g${it.id}" }) { guest -> GuestRow(guest) }
                if (jam.guests.isNotEmpty()) item {
                    Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(tr("Guests can choose the speaker"), color = LocalGrail.current.text)
                            Text(tr("They see your speakers and theirs, only while they're in the jam."),
                                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        Switch(jam.guestsCanPick, { g.jam.setGuestsCanPick(it) },
                            colors = SwitchDefaults.colors(checkedTrackColor = Grail.Pink, checkedThumbColor = Grail.Window))
                    }
                }
                val invitable = g.jam.invitable
                if (invitable.isNotEmpty()) {
                    item { PageSection(tr("Invite")) }
                    items(invitable, key = { "u${it.id}" }) { u ->
                        Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                            Icon(Icons.Filled.Person, null, tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(20.dp))
                            Text(u.username, color = LocalGrail.current.text, modifier = Modifier.weight(1f).padding(start = 10.dp))
                            GrailChip(tr("Invite"), { g.jam.invite(u) })
                        }
                    }
                }
                if (g.jam.joinedGuests.isNotEmpty()) item {
                    Text(tr("Your guests add to your player on the server, not to this phone. Play it on a speaker or a browser so everyone hears it all."),
                        style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(16.dp))
                    Row(Modifier.padding(horizontal = 16.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        GrailButton(tr("Leave, keep it playing"), { handOver = true }, Modifier.weight(1f))
                        GrailButton(tr("End the jam"), { g.jam.end() }, Modifier.weight(1f))
                    }
                }
            }
        }
    }
    if (handOver) {
        ChoiceSheet(tr("Who keeps the music?"), tr("The speaker plays on and they run the jam. This queue replaces their own."),
            g.jam.joinedGuests.map { guest -> Choice(guest.username) { g.jam.handOver(guest) } }) { handOver = false }
    }
}

@androidx.annotation.OptIn(UnstableApi::class)
@Composable
private fun GuestRow(guest: JamState.Guest) {
    val g = GrailApp.graph
    Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        Icon(Icons.Filled.Person, null, tint = if (guest.joined) Grail.Pink else MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.size(20.dp))
        Column(Modifier.weight(1f).padding(start = 10.dp)) {
            Text(guest.username, color = LocalGrail.current.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(if (guest.joined) tr("In") else tr("Invited"), style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        GrailChip(if (guest.joined) tr("Remove") else tr("Withdraw"), { g.jam.removeGuest(guest) })
    }
}

/** An invitation arrived: ask once (iOS invite alert). */
@androidx.annotation.OptIn(UnstableApi::class)
@Composable
fun JamInvitePrompt() {
    val g = GrailApp.graph
    val invite by g.jam.pendingInvite.collectAsState()
    val inv = invite ?: return
    val mine = g.jam.joinedGuests.isNotEmpty()
    ChoiceSheet(
        tr("{0} invites you to a jam", inv.hostName),
        tr("You'll control {0}'s player from this phone and add to their queue. Your own music pauses until you leave.{1}",
            inv.hostName, if (mine) tr(" Your own jam ends: one jam at a time.") else ""),
        listOf(
            Choice(tr("Join")) { g.jam.join(inv) },
            Choice(tr("Decline"), destructive = true) { g.jam.decline(inv) },
        ),
    ) { g.jam.pendingInvite.value = null }
}

