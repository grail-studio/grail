import Foundation

/// One of the signed-in person's playlists (playlists are private on the
/// server). Only track ids are kept: the tracks themselves come from the
/// library cache, so a playlist is browsable and playable offline.
struct Playlist: Codable, Identifiable, Hashable {
    let id: Int
    var name: String
    var trackIDs: [Int]
}

private let playlistsFile = "playlists.json"

/// Playlists as last seen on the server. Changing them needs the server
/// (the same as likes); offline they are read-only.
@MainActor
final class PlaylistStore: ObservableObject {
    @Published private(set) var playlists: [Playlist] = []
    @Published private(set) var syncing = false

    /// Where short confirmations and errors go (the player's banner).
    var notify: @MainActor (String) -> Void = { _ in }

    init() {
        playlists = Storage.readJSON(playlistsFile, as: [Playlist].self) ?? []
    }

    func playlist(_ id: Int) -> Playlist? { playlists.first { $0.id == id } }

    /// The whole list and every playlist's tracks. The server's updated_at
    /// isn't bumped on remove or reorder, so every playlist is fetched; there
    /// are only a few.
    func sync() async {
        if syncing { return }
        syncing = true
        defer { syncing = false }
        do {
            var out: [Playlist] = []
            for summary in try await APIClient.shared.playlists() {
                let ids = try await APIClient.shared.playlistTrackIDs(summary.id)
                out.append(Playlist(id: summary.id, name: summary.name, trackIDs: ids))
            }
            playlists = out
            persist()
        } catch {
            // Keep the cached copy; the next sync tries again.
        }
    }

    // MARK: Changes (online)

    @discardableResult
    func create(_ name: String) async -> Int? {
        let name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else { return nil }
        do {
            let id = try await APIClient.shared.createPlaylist(name)
            playlists.append(Playlist(id: id, name: name, trackIDs: []))
            sortAndPersist()
            return id
        } catch {
            notify(error.localizedDescription)
            return nil
        }
    }

    func rename(_ id: Int, to name: String) async {
        let name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, let i = index(id) else { return }
        do {
            try await APIClient.shared.renamePlaylist(id, name: name)
            playlists[i].name = name
            sortAndPersist()
        } catch {
            notify(error.localizedDescription)
        }
    }

    func delete(_ id: Int) async {
        do {
            try await APIClient.shared.deletePlaylist(id)
            playlists.removeAll { $0.id == id }
            persist()
        } catch {
            notify(error.localizedDescription)
        }
    }

    func add(_ tracks: [Track], to id: Int) async {
        guard let i = index(id), !tracks.isEmpty else { return }
        let name = playlists[i].name
        do {
            try await APIClient.shared.addToPlaylist(id, trackIDs: tracks.map(\.id))
            if let i = index(id) { playlists[i].trackIDs += tracks.map(\.id) }
            persist()
            notify(tracks.count == 1 ? L("Added to {0}", name) : L("Added {0} tracks to {1}", tracks.count, name))
        } catch {
            notify(error.localizedDescription)
        }
    }

    /// The server removes every copy of the track from the playlist.
    func remove(_ trackID: Int, from id: Int) async {
        do {
            try await APIClient.shared.removeFromPlaylist(id, trackID: trackID)
            if let i = index(id) { playlists[i].trackIDs.removeAll { $0 == trackID } }
            persist()
        } catch {
            notify(error.localizedDescription)
        }
    }

    /// Shown in the new order at once; put back if the server says no.
    func reorder(_ id: Int, to ids: [Int]) async {
        guard let i = index(id) else { return }
        let before = playlists[i].trackIDs
        playlists[i].trackIDs = ids
        do {
            try await APIClient.shared.reorderPlaylist(id, trackIDs: ids)
            persist()
        } catch {
            if let i = index(id) { playlists[i].trackIDs = before }
            notify(error.localizedDescription)
        }
    }

    // MARK: Helpers

    private func index(_ id: Int) -> Int? { playlists.firstIndex { $0.id == id } }

    private func sortAndPersist() {
        playlists.sort { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
        persist()
    }

    private func persist() {
        let list = playlists
        Task.detached(priority: .utility) { Storage.writeJSON(list, playlistsFile) }
    }
}
