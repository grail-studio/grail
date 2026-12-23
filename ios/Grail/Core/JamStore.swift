import Foundation

/// /api/jam: the jam on your own player (guests), invitations to other
/// people's jams, and the one you're in (player/routes.py, accounts.jam_state).
struct JamState: Decodable {
    struct Guest: Decodable, Identifiable, Hashable {
        let id: Int
        let username: String
        let status: String          // "invited" or "joined"
        var joined: Bool { status == "joined" }
    }
    struct Invite: Decodable, Identifiable, Hashable {
        let hostID: Int
        let hostName: String
        var id: Int { hostID }
        enum CodingKeys: String, CodingKey { case hostID = "host_id", hostName = "host_name" }
    }
    struct Joined: Decodable, Hashable {
        let hostID: Int
        let hostName: String
        /// The host lets guests choose the speaker.
        let canPick: Bool?
        enum CodingKeys: String, CodingKey { case hostID = "host_id", hostName = "host_name", canPick = "can_pick" }
    }
    struct User: Decodable, Identifiable, Hashable {
        let id: Int
        let username: String
    }

    var guests: [Guest] = []
    var invites: [Invite] = []
    var joined: Joined?
    /// Everyone who could be invited (only in GET /api/jam).
    var users: [User]?

    /// The same permission, as given to your own guests.
    var guestsCanPick = true

    enum CodingKeys: String, CodingKey { case guests, invites, joined, users, guestsCanPick = "guests_can_pick" }

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        guests = (try? c.decode([Guest].self, forKey: .guests)) ?? []
        invites = (try? c.decode([Invite].self, forKey: .invites)) ?? []
        joined = try? c.decodeIfPresent(Joined.self, forKey: .joined)
        users = try? c.decodeIfPresent([User].self, forKey: .users)
        guestsCanPick = (try? c.decode(Bool.self, forKey: .guestsCanPick)) ?? true
    }
}

/// Jams on the phone. As a guest the phone is a remote for the host's player
/// (LocalPlayer.joinJam): the music sounds wherever the host plays it. As a
/// host, guests add to your player on the server, so it should play on a
/// speaker or a browser for everyone to hear it.
///
/// Checked when the app comes online and every 20 s while it is: that is how
/// an invitation shows up, and how a guest notices the host ended the jam.
@MainActor
final class JamStore: ObservableObject {
    @Published private(set) var state = JamState()
    /// An invitation not answered yet, for the alert (the newest one).
    @Published var pendingInvite: JamState.Invite?
    @Published var error: String?

    private let player: LocalPlayer
    private let connectivity: Connectivity
    private var users: [JamState.User] = []
    private var seenInvites = Set<Int>()
    /// The jam's guests are known, so a new one is news.
    private var loaded = false
    /// Just started or back online: if the server has us in a jam, go back in.
    private var returning = false
    /// Counts joins, leaves and so on: a check that began before one is stale.
    private var changes = 0
    private var poll: Task<Void, Never>?

    init(player: LocalPlayer, connectivity: Connectivity) {
        self.player = player
        self.connectivity = connectivity
        player.jamLostSpeaker = { [weak self] in Task { await self?.refresh() } }
    }

    var invitable: [JamState.User] {
        let taken = Set(state.guests.map(\.id))
        return users.filter { !taken.contains($0.id) }
    }
    var joinedGuests: [JamState.Guest] { state.guests.filter(\.joined) }
    /// Hosting with at least one guest in.
    var hosting: Bool { !joinedGuests.isEmpty }

    func startPolling() {
        poll?.cancel()
        returning = true
        poll = Task { [weak self] in
            while !Task.isCancelled {
                await self?.refresh()
                try? await Task.sleep(nanoseconds: 20_000_000_000)
            }
        }
    }

    func stopPolling() {
        poll?.cancel()
        poll = nil
    }

    func refresh() async {
        guard connectivity.isOnline else { return }
        let asked = changes
        guard let fresh = try? await APIClient.shared.jamState(), asked == changes else { return }
        let was = player.jamHostID
        apply(fresh, following: true)
        if let was, fresh.joined?.hostID != was { await follow(fresh) }
        // The phone slept or lost the VPN and dropped the remote; the server
        // still counts us in. Not over music started here meanwhile: then the
        // Jam sheet has the way back.
        guard returning else { return }
        returning = false
        if let joined = fresh.joined, player.jamHostID == nil, !player.isPlaying {
            await player.joinJam(hostID: joined.hostID, hostName: joined.hostName)
        }
    }

    func invite(_ user: JamState.User) async {
        await run { try await APIClient.shared.jamInvite(user.id) }
    }

    func removeGuest(_ guest: JamState.Guest) async {
        await run { try await APIClient.shared.jamLeave(userID: guest.id) }
    }

    func setGuestsCanPick(_ allowed: Bool) async {
        state.guestsCanPick = allowed
        await run { try await APIClient.shared.jamSettings(guestsCanPick: allowed) }
        if error != nil { await refresh() }
    }

    /// The jam I was a guest in isn't that host's any more. They may have left
    /// it to another guest, or to me: stay with the music.
    private func follow(_ fresh: JamState) async {
        if let next = fresh.joined {
            await player.joinJam(hostID: next.hostID, hostName: next.hostName)
        } else {
            player.leaveJam(reason: L("The jam ended"))
            if await player.reattachToPlayingSpeaker() { player.message = L("The jam is yours now") }
        }
    }

    /// The host leaves and the music stays: `guest` gets the queue and the
    /// speaker. This phone keeps its queue, paused, for listening here.
    func handOver(to guest: JamState.Guest) async {
        await run { try await APIClient.shared.jamHandOver(userID: guest.id) }
        guard error == nil else { return }
        player.endRemote(reason: nil)
        player.message = L("{0} has the jam now", guest.username)
    }

    func end() async {
        await run { try await APIClient.shared.jamEnd() }
    }

    func join(_ invite: JamState.Invite) async {
        await run { try await APIClient.shared.jamRespond(hostID: invite.hostID, accept: true) }
        pendingInvite = nil
        if let error {
            player.message = error
        } else if state.joined?.hostID == invite.hostID {
            await player.joinJam(hostID: invite.hostID, hostName: invite.hostName)
        }
    }

    /// Join whoever is listening on a speaker everyone here may use.
    func join(speaker: Speaker) async {
        await run { try await APIClient.shared.jamJoin(speakerID: speaker.id) }
        if let error {
            player.message = error
        } else if let joined = state.joined {
            await player.joinJam(hostID: joined.hostID, hostName: joined.hostName)
        }
    }

    func decline(_ invite: JamState.Invite) async {
        await run { try await APIClient.shared.jamRespond(hostID: invite.hostID, accept: false) }
        pendingInvite = nil
    }

    func leave() async {
        guard let joined = state.joined else {
            player.leaveJam(reason: nil)
            return
        }
        await run { try await APIClient.shared.jamLeave(hostID: joined.hostID) }
        player.leaveJam(reason: L("You left {0}'s jam", joined.hostName))
    }

    private func run(_ call: () async throws -> JamState) async {
        changes += 1
        defer { changes += 1 }
        do {
            apply(try await call())
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    /// `following`: the caller sees to a jam that went to someone else.
    private func apply(_ fresh: JamState, following: Bool = false) {
        var fresh = fresh
        if let list = fresh.users { users = list } else { fresh.users = users }
        // Someone came into your jam (they may join from a shared speaker
        // without an invitation): say so.
        if loaded {
            let before = Set(joinedGuests.map(\.id))
            let new = fresh.guests.filter { $0.joined && !before.contains($0.id) }.map(\.username)
            if !new.isEmpty { player.message = L("{0} joined your jam", new.joined(separator: ", ")) }
        }
        loaded = true
        state = fresh
        // A new invitation: ask once.
        if let new = fresh.invites.last(where: { !seenInvites.contains($0.hostID) }) {
            pendingInvite = new
        }
        seenInvites = Set(fresh.invites.map(\.hostID))
        // Guest of a jam that's gone (the host ended it or took us out).
        if !following, let host = player.jamHostID, fresh.joined?.hostID != host {
            player.leaveJam(reason: L("The jam ended"))
        }
    }
}
