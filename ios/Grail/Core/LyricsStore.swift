import Foundation

/// Lyrics kept on the phone, one small JSON file per track, so a saved track
/// shows its lyrics without the VPN.
///
/// Saved tracks get their lyrics fetched in the background as soon as they
/// are saved. The listener's sync nudge is shared by everyone on the server;
/// made offline, it is applied locally at once and sent when the server is
/// back.
@MainActor
final class LyricsStore: ObservableObject {
    @Published private(set) var entries: [Int: Lyrics] = [:]
    @Published private(set) var loading: Set<Int> = []

    private let connectivity: Connectivity

    /// Asked the server this launch already: don't ask again on every reopen
    /// of the lyrics panel.
    private var fetchedThisRun: Set<Int> = []

    /// Offsets not yet confirmed by the server: track id → ms.
    private var pendingOffsets: [Int: Int]
    private var offsetTasks: [Int: Task<Void, Never>] = [:]
    private static let pendingKey = "lyrics.pendingOffsets"

    private var prefetchQueue: [Int] = []
    private var prefetching = false

    init(connectivity: Connectivity) {
        self.connectivity = connectivity
        let raw = UserDefaults.standard.dictionary(forKey: Self.pendingKey) as? [String: Int] ?? [:]
        pendingOffsets = Dictionary(uniqueKeysWithValues: raw.compactMap { k, v in Int(k).map { ($0, v) } })
        _ = Storage.lyricsDir
    }

    func cached(_ id: Int) -> Lyrics? { entries[id] }

    func isLoading(_ id: Int) -> Bool { loading.contains(id) }

    // MARK: Loading

    /// Show what's on the phone right away; if the server is reachable, ask it
    /// too, and keep asking while it is still searching.
    func load(_ id: Int) async {
        guard !loading.contains(id) else { return }
        loading.insert(id)
        defer { loading.remove(id) }

        if entries[id] == nil, let disk = await Self.readDisk(id) {
            entries[id] = withPendingOffset(id, disk)
        }
        guard connectivity.isOnline, !fetchedThisRun.contains(id) else { return }

        for _ in 0..<20 {
            guard let fresh = try? await APIClient.shared.lyrics(id) else { return }
            // "searching" with nothing to show must not hide what we had.
            if fresh.hasText || fresh.isFinal { store(id, fresh) }
            if fresh.isFinal {
                fetchedThisRun.insert(id)
                return
            }
            try? await Task.sleep(nanoseconds: 2_000_000_000)
            if Task.isCancelled || !connectivity.isOnline { return }
        }
    }

    /// "Search again": the server looks everywhere again, Soulseek included.
    func refresh(_ id: Int) async {
        guard connectivity.isOnline else { return }
        _ = try? await APIClient.shared.refreshLyrics(id)
        fetchedThisRun.remove(id)
        await load(id)
    }

    /// Fetch lyrics for tracks saved on the phone that don't have them yet.
    func prefetch(_ ids: [Int]) {
        let fm = FileManager.default
        let missing = ids.filter { id in
            entries[id] == nil && !prefetchQueue.contains(id)
                && !fm.fileExists(atPath: Self.file(id).path)
        }
        prefetchQueue += missing
        guard !prefetching, !prefetchQueue.isEmpty, connectivity.isOnline else { return }
        prefetching = true
        Task { await runPrefetch() }
    }

    private func runPrefetch() async {
        defer { prefetching = false }
        var retry: [Int] = []
        while connectivity.isOnline, !prefetchQueue.isEmpty {
            let id = prefetchQueue.removeFirst()
            guard let l = try? await APIClient.shared.lyrics(id) else { continue }
            if l.hasText || l.isFinal { store(id, l) }
            if !l.isFinal { retry.append(id) }
        }
        // The server started a search for those; look once more later.
        guard !retry.isEmpty else { return }
        try? await Task.sleep(nanoseconds: 20_000_000_000)
        for id in retry where connectivity.isOnline {
            if let l = try? await APIClient.shared.lyrics(id), l.hasText || l.isFinal { store(id, l) }
        }
    }

    // MARK: Sync nudge

    func setOffset(_ id: Int, ms: Int) {
        guard var l = entries[id] else { return }
        let ms = max(-30_000, min(30_000, ms))
        l.userOffsetMs = ms
        entries[id] = l
        writeDisk(id, l)
        pendingOffsets[id] = ms
        savePending()
        // Taps come in bursts: send the last one.
        offsetTasks[id]?.cancel()
        offsetTasks[id] = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 800_000_000)
            guard !Task.isCancelled else { return }
            await self?.sendOffset(id)
        }
    }

    /// Offsets made while offline go out once the server is back.
    func flushPending() {
        for id in pendingOffsets.keys where offsetTasks[id] == nil {
            offsetTasks[id] = Task { [weak self] in await self?.sendOffset(id) }
        }
    }

    private func sendOffset(_ id: Int) async {
        defer { offsetTasks[id] = nil }
        guard connectivity.isOnline, let ms = pendingOffsets[id] else { return }
        do {
            try await APIClient.shared.setLyricsOffset(id, ms: ms)
        } catch APIError.http(404, _) {
            // The server has no lyrics for it any more: nothing to nudge.
        } catch {
            return   // keep it pending
        }
        if pendingOffsets[id] == ms {
            pendingOffsets[id] = nil
            savePending()
        }
    }

    private func savePending() {
        let raw = Dictionary(uniqueKeysWithValues: pendingOffsets.map { (String($0.key), $0.value) })
        UserDefaults.standard.set(raw, forKey: Self.pendingKey)
    }

    // MARK: Storage

    private func withPendingOffset(_ id: Int, _ l: Lyrics) -> Lyrics {
        var l = l
        if let ms = pendingOffsets[id] { l.userOffsetMs = ms }
        return l
    }

    private func store(_ id: Int, _ l: Lyrics) {
        let l = withPendingOffset(id, l)
        entries[id] = l
        writeDisk(id, l)
    }

    private func writeDisk(_ id: Int, _ l: Lyrics) {
        let name = Self.relativeName(id)
        Task.detached(priority: .utility) { Storage.writeJSON(l, name) }
    }

    private nonisolated static func relativeName(_ id: Int) -> String { "Lyrics/\(id).json" }

    private nonisolated static func file(_ id: Int) -> URL {
        Storage.lyricsDir.appendingPathComponent("\(id).json")
    }

    private nonisolated static func readDisk(_ id: Int) async -> Lyrics? {
        let name = relativeName(id)
        return await Task.detached(priority: .userInitiated) {
            Storage.readJSON(name, as: Lyrics.self)
        }.value
    }
}
