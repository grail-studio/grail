import AVFoundation
import Foundation

/// The Discover feed (/api/discover/home) and new releases, kept on the
/// phone so the page opens instantly and still shows something offline.
@MainActor
final class DiscoverStore: ObservableObject {
    @Published private(set) var feed: DiscoverFeed?
    @Published private(set) var releases: [CatalogAlbum] = []
    @Published private(set) var loading = false
    @Published private(set) var error: String?
    @Published private(set) var loadedAt: Date?

    private struct Cache: Codable {
        var feed: DiscoverFeed
        var releases: [CatalogAlbum]
        var at: Date
    }
    nonisolated private static let file = "discover.json"

    init() {
        if let c = Storage.readJSON(Self.file, as: Cache.self) {
            feed = c.feed
            releases = c.releases
            loadedAt = c.at
        }
    }

    func section(_ id: String) -> FeedSection? { feed?.sections.first { $0.id == id } }

    /// Fresh feed; `refresh` asks the server to rebuild it (pull to refresh).
    func load(refresh: Bool = false) async {
        guard !loading else { return }
        if !refresh, let at = loadedAt, Date().timeIntervalSince(at) < 15 * 60, feed != nil { return }
        loading = true
        defer { loading = false }
        do {
            feed = try await APIClient.shared.discoverHome(refresh: refresh)
            error = nil
            loadedAt = Date()
            save()
        } catch {
            if feed == nil { self.error = error.localizedDescription }
        }
        // New releases take a while the first time (the server scans every artist).
        if let r = try? await APIClient.shared.newReleases() {
            releases = r
            save()
        }
    }

    private func save() {
        guard let feed else { return }
        let c = Cache(feed: feed, releases: releases, at: loadedAt ?? Date())
        DispatchQueue.global(qos: .utility).async { Storage.writeJSON(c, Self.file) }
    }
}

/// What was looked for in Discover lately, newest first, kept on the phone.
@MainActor
final class RecentSearches: ObservableObject {
    static let shared = RecentSearches()
    @Published private(set) var items: [String]

    nonisolated private static let file = "searches.json"
    private static let most = 15

    private init() { items = Storage.readJSON(Self.file, as: [String].self) ?? [] }

    /// `replacing`: what this same typing was kept as a moment ago, so
    /// "super" doesn't stay next to "supernatural".
    func add(_ text: String, replacing earlier: String? = nil) {
        let text = text.trimmingCharacters(in: .whitespaces)
        guard text.count >= 2, items.first != text else { return }
        var list = items.filter { $0.caseInsensitiveCompare(text) != .orderedSame }
        if let earlier, text.lowercased().hasPrefix(earlier.lowercased()) || earlier.lowercased().hasPrefix(text.lowercased()) {
            list.removeAll { $0 == earlier }
        }
        set(Array(([text] + list).prefix(Self.most)))
    }

    func remove(_ text: String) { set(items.filter { $0 != text }) }
    func clear() { set([]) }

    private func set(_ list: [String]) {
        items = list
        Storage.writeJSON(list, Self.file)
    }
}

/// 30-second previews of tracks not in the library. The music playing on
/// the phone pauses meanwhile and goes on afterwards (like the web).
@MainActor
final class PreviewPlayer: ObservableObject {
    @Published private(set) var playingID: String?
    @Published private(set) var loadingID: String?
    /// The track being previewed (or loaded), for the bar shown on every screen.
    @Published private(set) var track: CatalogTrack?
    /// 0…1 through the preview.
    @Published private(set) var progress: Double = 0

    private let player = AVPlayer()
    private var timeObserver: Any?
    private weak var main: LocalPlayer?
    private var resumeMain = false
    private var endObserver: NSObjectProtocol?
    private var statusObserver: NSKeyValueObservation?

    init(main: LocalPlayer) {
        self.main = main
    }

    func toggle(_ track: CatalogTrack) {
        if playingID == track.id || loadingID == track.id {
            stop()
            return
        }
        stop(resume: false)
        loadingID = track.id
        self.track = track
        Task { [weak self] in
            let url = try? await APIClient.shared.previewURL(artist: track.artist, title: track.title)
            guard let self, self.loadingID == track.id else { return }
            loadingID = nil
            guard let url else {
                main?.message = "No preview for \u{201C}\(track.title)\u{201D}"
                resumeIfNeeded()
                return
            }
            if let main, main.remote == nil, main.isPlaying {
                resumeMain = true
                main.pause()
            }
            let item = AVPlayerItem(url: url)
            endObserver = NotificationCenter.default.addObserver(
                forName: .AVPlayerItemDidPlayToEndTime, object: item, queue: .main) { [weak self] _ in
                Task { @MainActor in self?.stop() }
            }
            // A link that doesn't open: say so instead of playing silence.
            statusObserver = item.observe(\.status) { [weak self] item, _ in
                guard item.status == .failed else { return }
                Task { @MainActor in
                    guard let self, self.playingID == track.id else { return }
                    self.main?.message = "The preview of \u{201C}\(track.title)\u{201D} didn't load. Try again"
                    self.stop()
                }
            }
            try? AVAudioSession.sharedInstance().setActive(true)
            player.replaceCurrentItem(with: item)
            player.play()
            playingID = track.id
            progress = 0
            timeObserver = player.addPeriodicTimeObserver(
                forInterval: CMTime(seconds: 0.25, preferredTimescale: 600), queue: .main) { [weak self] t in
                MainActor.assumeIsolated {
                    guard let self, let d = self.player.currentItem?.duration.seconds, d.isFinite, d > 0 else { return }
                    self.progress = min(1, t.seconds / d)
                }
            }
        }
    }

    /// Stop the preview; the main player goes on if the preview paused it.
    func stop(resume: Bool = true) {
        player.pause()
        player.replaceCurrentItem(with: nil)
        if let timeObserver { player.removeTimeObserver(timeObserver) }
        timeObserver = nil
        track = nil
        progress = 0
        if let endObserver { NotificationCenter.default.removeObserver(endObserver) }
        endObserver = nil
        statusObserver = nil
        playingID = nil
        loadingID = nil
        if resume { resumeIfNeeded() }
    }

    /// The real player started on its own (a track picked elsewhere): the
    /// preview ends, and must not resume anything later.
    func mainStarted() {
        guard playingID != nil || loadingID != nil else { return }
        resumeMain = false
        stop(resume: false)
    }

    private func resumeIfNeeded() {
        if resumeMain { main?.play() }
        resumeMain = false
    }
}
