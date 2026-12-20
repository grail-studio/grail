import Foundation

// A file-level constant rather than a static member: the store is main-actor
// isolated, and the background writes below must not touch its members.
private let libraryFile = "library.json"

/// Case, accents and punctuation aside: how catalog names are matched to the library.
func foldName(_ s: String) -> String {
    s.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil)
        .components(separatedBy: CharacterSet.alphanumerics.inverted).filter { !$0.isEmpty }.joined(separator: " ")
}

/// The library as last seen on the server, kept on the phone so it can be
/// browsed (and its saved tracks played) without the VPN.
@MainActor
final class LibraryStore: ObservableObject {
    @Published private(set) var tracks: [Track] = []
    @Published private(set) var albums: [Album] = []
    @Published private(set) var likedIDs: Set<Int> = []
    @Published private(set) var lastSync: Date?
    @Published private(set) var syncing = false
    @Published var lastError: String?

    private var byID: [Int: Track] = [:]

    private struct Cache: Codable {
        var tracks: [Track]
        var liked: [Int]
        var syncedAt: Date
    }

    init() {
        if let cache = Storage.readJSON(libraryFile, as: Cache.self) {
            apply(cache)
        }
    }

    func track(_ id: Int) -> Track? { byID[id] }

    func isLiked(_ id: Int) -> Bool { likedIDs.contains(id) }

    /// Pull the whole library. Skipped if it ran in the last 10 minutes unless forced.
    func sync(force: Bool = false) async {
        if syncing { return }
        if !force, let lastSync, Date().timeIntervalSince(lastSync) < 600 { return }
        syncing = true
        defer { syncing = false }
        do {
            async let songs = APIClient.shared.allSongs()
            async let liked = APIClient.shared.likedIDs()
            let cache = Cache(tracks: try await songs, liked: try await liked, syncedAt: Date())
            apply(cache)
            lastError = nil
            Task.detached(priority: .utility) { Storage.writeJSON(cache, libraryFile) }
        } catch {
            lastError = error.localizedDescription
        }
    }

    func toggleLike(_ track: Track) async {
        do {
            let liked = try await APIClient.shared.toggleLike(track.id)
            if liked { likedIDs.insert(track.id) } else { likedIDs.remove(track.id) }
            persist()
        } catch {
            lastError = error.localizedDescription
        }
    }

    /// Admin: delete tracks from the server for good, then drop them here, from
    /// the phone and from the queue. Returns a line to show.
    func deleteFromServer(_ doomed: [Track], downloads: DownloadStore, player: LocalPlayer) async -> String {
        do {
            let (deleted, errors) = try await APIClient.shared.deleteTracks(doomed.map(\.id))
            let gone = Set(deleted)
            downloads.remove(deleted)
            for i in player.queue.indices.reversed() where gone.contains(player.queue[i].id) {
                player.removeFromQueue(at: i)
            }
            apply(Cache(tracks: tracks.filter { !gone.contains($0.id) },
                        liked: likedIDs.filter { !gone.contains($0) },
                        syncedAt: lastSync ?? Date()))
            persist()
            let what = deleted.count == 1 ? "1 track" : "\(deleted.count) tracks"
            return errors.isEmpty ? "Deleted \(what)" : "Deleted \(what); failed: \(errors.joined(separator: ", "))"
        } catch APIError.http(403, _) {
            return "Only an admin can delete from the server"
        } catch {
            return "Delete failed: \(error.localizedDescription)"
        }
    }

    private func persist() {
        let cache = Cache(tracks: tracks, liked: Array(likedIDs), syncedAt: lastSync ?? Date())
        Task.detached(priority: .utility) { Storage.writeJSON(cache, libraryFile) }
    }

    // MARK: Indexes
    // Worked out once per version of the library, the first time a screen
    // asks: a list of thousands then only reads them while it scrolls.

    private var sortedTracks: [TrackSort: [Track]] = [:]
    private var sortedAlbums: [AlbumSort: [Album]] = [:]
    private var trackKeys: [Int: String] = [:]
    private var albumKeys: [String: String] = [:]
    private var byTitle: [String: [Track]]?
    private var byArtist: [String: [Track]] = [:]
    private var artistList: [LibraryArtist]?

    private func dropIndexes() {
        sortedTracks = [:]; sortedAlbums = [:]; trackKeys = [:]; albumKeys = [:]
        byTitle = nil; byArtist = [:]; artistList = nil
    }

    func tracks(sortedBy sort: TrackSort) -> [Track] {
        if let hit = sortedTracks[sort] { return hit }
        let out = sort.sorted(tracks)
        sortedTracks[sort] = out
        return out
    }

    func albums(sortedBy sort: AlbumSort) -> [Album] {
        if let hit = sortedAlbums[sort] { return hit }
        let out = sort.sorted(albums)
        sortedAlbums[sort] = out
        return out
    }

    /// `key` is the query's `searchKey`, made once for the whole list.
    func matches(_ t: Track, key: String) -> Bool {
        if key.isEmpty { return true }
        if let k = trackKeys[t.id] { return k.contains(key) }
        let k = [t.title, t.artist, t.albumArtist, t.album].map(\.searchKey).joined(separator: "\u{1}")
        trackKeys[t.id] = k
        return k.contains(key)
    }

    func matches(_ a: Album, key: String) -> Bool {
        if key.isEmpty { return true }
        if let k = albumKeys[a.id] { return k.contains(key) }
        let k = a.title.searchKey + "\u{1}" + a.artist.searchKey
        albumKeys[a.id] = k
        return k.contains(key)
    }

    /// Tracks by title, folded (libraryMatch's `norm`).
    func tracks(titled folded: String) -> [Track] {
        if byTitle == nil {
            var index: [String: [Track]] = [:]
            for t in tracks { index[foldName(t.title), default: []].append(t) }
            byTitle = index
        }
        return byTitle?[folded] ?? []
    }

    /// An artist's tracks, by album artist or in the credit (folded name).
    func tracks(byArtist folded: String) -> [Track] {
        if let hit = byArtist[folded] { return hit }
        let out = tracks.filter { foldName($0.displayAlbumArtist) == folded || foldName($0.artist).contains(folded) }
        byArtist[folded] = out
        return out
    }

    /// Everyone under an album-artist name, for the Artists tab.
    var artists: [LibraryArtist] {
        if let artistList { return artistList }
        var groups: [String: [Track]] = [:]
        var names: [String: String] = [:]
        for t in tracks {
            let name = t.displayAlbumArtist.isEmpty ? "Unknown artist" : t.displayAlbumArtist
            let key = name.lowercased()
            groups[key, default: []].append(t)
            if names[key] == nil { names[key] = name }
        }
        let out = groups.map { key, list in
            LibraryArtist(name: names[key] ?? key,
                          albums: Set(list.map(\.albumKey)).count,
                          tracks: list.count,
                          cover: list.first { $0.coverPath != nil } ?? list.first,
                          added: list.compactMap(\.added).max() ?? 0,
                          trackIDs: list.map(\.id))
        }
        artistList = out
        return out
    }

    private func apply(_ cache: Cache) {
        dropIndexes()
        let sorted = cache.tracks.sorted(by: Track.libraryOrder)
        tracks = sorted
        likedIDs = Set(cache.liked)
        lastSync = cache.syncedAt
        byID = Dictionary(sorted.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })

        var groups: [String: [Track]] = [:]
        var order: [String] = []
        for t in sorted {
            if groups[t.albumKey] == nil { order.append(t.albumKey) }
            groups[t.albumKey, default: []].append(t)
        }
        albums = order.compactMap { key in
            guard let list = groups[key], let first = list.first else { return nil }
            return Album(id: key,
                         title: first.album.isEmpty ? "Unknown album" : first.album,
                         artist: first.displayAlbumArtist,
                         year: first.year,
                         tracks: list.sorted(by: Track.albumOrder))
        }
    }
}
