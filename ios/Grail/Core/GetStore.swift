import Foundation

/// One-tap downloads from Discover. The server searches Soulseek / YouTube
/// and takes the best result (/api/get); this keeps track of those searches
/// and of the server's download queue, and refreshes the library once
/// something finished, so the new track is right there to play or save.
@MainActor
final class GetStore: ObservableObject {
    /// Per catalog item key: the job the server is working on.
    @Published private(set) var jobs: [String: GetJob] = [:]
    @Published private(set) var queue: [DownloadItem] = []
    /// The server may turn YouTube off (its Settings); then it isn't offered.
    @Published private(set) var youtubeAllowed = true
    /// What each job is about, for the Downloads screen.
    @Published private(set) var labels: [String: String] = [:]
    /// "Choose a copy" searches. They live here, not in the sheet, so closing
    /// the sheet doesn't lose one: it keeps running and its results wait
    /// under Downloads. Newest first.
    @Published private(set) var searches: [CopySearch] = []

    /// A finished copy search, offered as a banner to tap.
    @Published var ready: CopySearch?
    /// The search whose results are open on top of everything (from the banner).
    @Published var opened: CopySearch?
    /// The search on screen in a picker right now: no banner for it.
    var watching: String?

    var notify: @MainActor (String) -> Void = { _ in }

    private let library: LibraryStore
    private let connectivity: Connectivity
    private var polling: Task<Void, Never>?

    init(library: LibraryStore, connectivity: Connectivity) {
        self.library = library
        self.connectivity = connectivity
    }

    static func key(track t: CatalogTrack) -> String { "t|\(t.artist.lowercased())|\(t.title.lowercased())" }
    static func key(album a: CatalogAlbum) -> String { "a|\(a.artist.lowercased())|\(a.name.lowercased())" }

    func job(for key: String) -> GetJob? { jobs[key] }

    /// What the server offers (GET /api/server/info); older servers lack it.
    func refreshServerInfo() async {
        struct Info: Decodable { let youtube: Bool? }
        if let info = try? await APIClient.shared.get("/api/server/info", as: Info.self) {
            youtubeAllowed = info.youtube ?? true
        }
    }

    var activeDownloads: [DownloadItem] { queue.filter(\.isActive) }
    /// Anything still going: a Get, a copy search or a download.
    var busy: Bool {
        jobs.values.contains { !$0.isDone } || searches.contains(where: \.running) || !activeDownloads.isEmpty
    }

    /// Copy searches with something to pick from.
    var waiting: Int { searches.filter { $0.found > 0 }.count }

    // MARK: Copy searches

    func search(for key: String) -> CopySearch? { searches.first { $0.id == key } }

    /// Start (or reuse a recent) search of every copy of a track.
    func searchCopies(_ track: CatalogTrack) {
        let key = Self.key(track: track)
        guard needsSearch(key) else { return }
        begin(CopySearch(id: key, title: track.title, artist: track.artist, track: track, album: nil))
        Task {
            do {
                let found = try await APIClient.shared.sourceResults(artist: track.artist, title: track.title, album: track.album)
                update(key) { $0.results = found }
            } catch {
                update(key) { $0.failed = error.localizedDescription }
            }
        }
    }

    /// The same for an album's folders on Soulseek.
    func searchCopies(_ album: CatalogAlbum) {
        let key = Self.key(album: album)
        guard needsSearch(key) else { return }
        begin(CopySearch(id: key, title: album.name, artist: album.artist, track: nil, album: album))
        Task {
            do {
                let found = try await APIClient.shared.albumCopies(artist: album.artist, album: album.name)
                update(key) { $0.copies = found }
            } catch {
                update(key) { $0.failed = error.localizedDescription }
            }
        }
    }

    func forget(_ search: CopySearch) {
        searches.removeAll { $0.id == search.id }
    }

    /// Picked a copy: the search has done its job.
    func picked(_ key: String) {
        if ready?.id == key { ready = nil }
        searches.removeAll { $0.id == key }
    }

    /// Results go stale after ten minutes (peers come and go); a failed
    /// search is tried again.
    private func needsSearch(_ key: String) -> Bool {
        guard connectivity.isOnline else { return false }
        guard let old = search(for: key) else { return true }
        if old.running { return false }
        return old.failed != nil || Date().timeIntervalSince(old.started) > 600
    }

    private func begin(_ s: CopySearch) {
        searches.removeAll { $0.id == s.id }
        searches.insert(s, at: 0)
        if searches.count > 20 { searches.removeLast(searches.count - 20) }
    }

    private func update(_ key: String, _ change: (inout CopySearch) -> Void) {
        guard let i = searches.firstIndex(where: { $0.id == key }) else { return }
        change(&searches[i])
        let s = searches[i]
        if !s.running && watching != key {
            let what = "\u{201C}\(s.title)\u{201D}"
            if let f = s.failed { notify(L("Search for {0} failed: {1}", what, f)) }
            else if s.found == 0 { notify(L("Nothing found for {0}", what)) }
            else { ready = s }
        }
    }

    /// From Soulseek; `youtube` only when the person picked it after
    /// Soulseek had nothing.
    func get(_ track: CatalogTrack, youtube: Bool = false) {
        start(key: Self.key(track: track),
              body: ["kind": "track", "artist": track.artist, "title": track.title,
                     "album": track.album ?? "", "youtube": youtube],
              label: track.title)
    }

    func get(_ album: CatalogAlbum) {
        start(key: Self.key(album: album),
              body: ["kind": "album", "artist": album.artist, "album": album.name],
              label: album.name)
    }

    private func start(key: String, body: [String: Any], label: String) {
        guard connectivity.isOnline, jobs[key].map({ !$0.isDone }) != true else { return }
        Task {
            do {
                labels[key] = label
                jobs[key] = try await APIClient.shared.getBest(body)
                notify(L("Looking for “{0}”…", label))
                poll()
            } catch {
                notify(error.localizedDescription)
            }
        }
    }

    /// Refresh the queue now (Downloads screen opened, pull to refresh).
    func refresh() async {
        if let q = try? await APIClient.shared.downloadQueue() { applyQueue(q) }
    }

    /// Take finished and failed downloads off the list (the music stays).
    func clearFinished() async {
        queue.removeAll { !$0.isActive }
        _ = try? await APIClient.shared.request("/api/queue/clear_done", method: "POST")
        searches.removeAll { !$0.running }
        ready = nil
        await refresh()
    }

    func remove(_ item: DownloadItem) async {
        queue.removeAll { $0.id == item.id }
        _ = try? await APIClient.shared.request("/api/downloads/\(item.id)", method: "DELETE")
    }

    /// A failed download, once more (the next copy found for it).
    func retry(_ item: DownloadItem) async {
        _ = try? await APIClient.shared.request("/api/downloads/\(item.id)/retry", method: "POST")
        await refresh()
        poll()
    }

    /// Stop downloads that haven't finished (a person who never sends).
    func cancel(_ items: [DownloadItem]) async {
        let ids = Set(items.map(\.id))
        for id in ids {
            _ = try? await APIClient.shared.request("/api/download/\(id)/cancel", method: "POST")
        }
        await refresh()
    }

    /// A waiting download from another person: stop it, then ask the others.
    func switchCopy(_ item: DownloadItem) {
        Task {
            await cancel([item])
            elsewhere(item)
        }
    }

    /// A failed download from another person: the server searches again, skips
    /// those who already failed, and restarts the same entry.
    func elsewhere(_ item: DownloadItem) {
        let key = "d|\(item.id)"
        guard item.isSoulseek, connectivity.isOnline, jobs[key].map({ !$0.isDone }) != true else { return }
        Task {
            do {
                labels[key] = item.title ?? "—"
                jobs[key] = try await APIClient.shared.downloadElsewhere(item.id)
                notify(L("Asking other people for “{0}”…", item.title ?? "…"))
                poll()
            } catch {
                notify(error.localizedDescription)
            }
        }
    }

    func isLookingElsewhere(_ item: DownloadItem) -> Bool { jobs["d|\(item.id)"].map { !$0.isDone } ?? false }

    /// While a search runs or a download is active, look every few seconds.
    private func poll() {
        guard polling == nil else { return }
        polling = Task { [weak self] in
            while let self, !Task.isCancelled, self.connectivity.isOnline {
                for (key, job) in self.jobs where !job.isDone {
                    if let fresh = try? await APIClient.shared.getJob(job.id) {
                        self.jobs[key] = fresh
                        if fresh.isDone { self.announce(fresh) }
                    }
                }
                await self.refresh()
                let busy = self.jobs.values.contains { !$0.isDone } || !self.activeDownloads.isEmpty
                if !busy { break }
                try? await Task.sleep(nanoseconds: 3_000_000_000)
            }
            self?.polling = nil
        }
    }

    private func announce(_ job: GetJob) {
        switch job.status {
        case "queued": notify(L("Downloading") + (job.message.map { ": \($0)" } ?? ""))
        case "already": notify(L("Already in the library"))
        default: notify(job.message ?? L("Couldn't get it"))
        }
    }

    private func applyQueue(_ q: [DownloadItem]) {
        let wasActive = Set(activeDownloads.map(\.id))
        queue = q
        let nowDone = q.filter { wasActive.contains($0.id) && $0.status == "completed" }
        if !nowDone.isEmpty {
            Task { await library.sync(force: true) }
        }
        if !activeDownloads.isEmpty { poll() }
    }
}

/// One "choose a copy" search: of a track (Soulseek and YouTube results) or
/// of an album (Soulseek folders).
struct CopySearch: Identifiable {
    let id: String
    let title: String
    let artist: String
    let track: CatalogTrack?
    let album: CatalogAlbum?
    let started = Date()
    var results: [SourceResult]?
    var copies: [AlbumCopy]?
    var failed: String?

    var running: Bool { results == nil && copies == nil && failed == nil }
    var found: Int { results?.count ?? copies?.count ?? 0 }
}
