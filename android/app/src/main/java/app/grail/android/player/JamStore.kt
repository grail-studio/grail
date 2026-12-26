package app.grail.android.player

import app.grail.android.core.Api
import app.grail.android.core.Connectivity
import app.grail.android.core.JamState
import app.grail.android.core.Speaker
import app.grail.android.core.tr
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * Jams on the phone, as on iOS (JamStore.swift). As a guest the phone is a
 * remote for the host's player; as a host, guests add to your player on the
 * server. Checked every 20 s while online: that is how an invitation shows
 * up, and how a guest notices the host ended the jam.
 */
class JamStore(
    private val api: Api,
    private val player: PlayerController,
    private val connectivity: Connectivity,
    private val scope: CoroutineScope,
) {
    private val _state = MutableStateFlow(JamState())
    val state: StateFlow<JamState> = _state.asStateFlow()
    /** An invitation not answered yet (the newest). */
    val pendingInvite = MutableStateFlow<JamState.Invite?>(null)
    private var users: List<JamState.User> = emptyList()
    private val seenInvites = mutableSetOf<Int>()
    private var loaded = false
    private var returning = false
    private var changes = 0
    private var poll: Job? = null

    val invitable: List<JamState.User> get() {
        val taken = _state.value.guests.map { it.id }.toSet()
        return users.filter { it.id !in taken }
    }
    val joinedGuests: List<JamState.Guest> get() = _state.value.guests.filter { it.joined }

    fun startPolling() {
        poll?.cancel()
        returning = true
        poll = scope.launch {
            while (isActive) {
                refresh()
                delay(20_000)
            }
        }
    }

    fun stopPolling() {
        poll?.cancel()
        poll = null
    }

    suspend fun refresh() {
        if (!connectivity.isOnline) return
        val asked = changes
        val fresh = runCatching { api.jamState() }.getOrNull() ?: return
        if (asked != changes) return
        val was = player.jamHostId
        apply(fresh)
        if (was != null && fresh.joined?.hostId != was) follow(fresh)
        if (!returning) return
        returning = false
        val j = fresh.joined
        if (j != null && player.jamHostId == null && !player.state.value.isPlaying) player.joinJam(j.hostId, j.hostName)
    }

    /** The jam I was in isn't that host's any more: they may have left it to someone else, or to me. */
    private suspend fun follow(fresh: JamState) {
        val next = fresh.joined
        if (next != null) player.joinJam(next.hostId, next.hostName)
        else {
            player.leaveJam(tr("The jam ended"))
            player.reattachToPlayingSpeaker()
        }
    }

    fun invite(u: JamState.User) = act({ api.jamInvite(u.id) })
    fun removeGuest(g: JamState.Guest) = act({ api.jamLeave(userId = g.id) })
    fun setGuestsCanPick(allowed: Boolean) {
        _state.value = _state.value.copy(guestsCanPick = allowed)
        act({ api.jamSettings(allowed) })
    }
    fun end() = act({ api.jamEnd() })

    /** The host leaves and the music stays: [g] gets the queue and the speaker. */
    fun handOver(g: JamState.Guest) = act({ api.jamHandOver(g.id) }) {
        player.endRemote(tr("{0} has the jam now", g.username))
    }

    fun join(invite: JamState.Invite) = act({ api.jamRespond(invite.hostId, true) }) {
        pendingInvite.value = null
        if (_state.value.joined?.hostId == invite.hostId) player.joinJam(invite.hostId, invite.hostName)
    }

    /** Join whoever is listening on a speaker everyone here may use. */
    fun join(speaker: Speaker) = act({ api.jamJoin(speaker.id) }) {
        _state.value.joined?.let { player.joinJam(it.hostId, it.hostName) }
    }

    fun decline(invite: JamState.Invite) = act({ api.jamRespond(invite.hostId, false) }) { pendingInvite.value = null }

    fun leave() {
        val j = _state.value.joined
        if (j == null) { player.leaveJam(null); return }
        act({ api.jamLeave(hostId = j.hostId) }) { player.leaveJam(tr("You left {0}'s jam", j.hostName)) }
    }

    private fun act(call: suspend () -> JamState, then: (suspend () -> Unit)? = null) {
        scope.launch {
            changes++
            try {
                apply(call())
                then?.invoke()
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                player.say(e.message ?: tr("Couldn't ask the server"))
            } finally {
                changes++
            }
        }
    }

    private fun apply(f: JamState) {
        val fresh = if (f.users != null) { users = f.users; f } else f.copy(users = users)
        if (loaded) {
            val before = joinedGuests.map { it.id }.toSet()
            val new = fresh.guests.filter { it.joined && it.id !in before }.map { it.username }
            if (new.isNotEmpty()) player.say(tr("{0} joined your jam", new.joinToString(", ")))
        }
        loaded = true
        _state.value = fresh
        fresh.invites.lastOrNull { it.hostId !in seenInvites }?.let { pendingInvite.value = it }
        seenInvites += fresh.invites.map { it.hostId }
    }
}
