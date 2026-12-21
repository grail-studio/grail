import Foundation

/// Tracks saved on the phone. Downloads run in a background URLSession, so
/// they carry on with the app closed and resume when the VPN comes back.
///
/// Published state is only ever changed on the main queue. The URLSession
/// delegate runs on its own serial queue and hops to main for every change.
final class DownloadStore: NSObject, ObservableObject {
    static let shared = DownloadStore()

    struct Saved: Codable {
        let id: Int
        let file: String
        let bytes: Int64
        let savedAt: Date
    }

    @Published private(set) var saved: [Int: Saved] = [:]
    /// In flight: track id → 0…1 (0 while the size is still unknown).
    /// Not published here: every list row watches this store, and redrawing
    /// all of them for each few percent of a playlist's downloads made the
    /// app stutter. DownloadProgress carries it to the few views that show it.
    private(set) var progress: [Int: Double] = [:] {
        didSet { DownloadProgress.shared.value = progress }
    }
    @Published private(set) var failed: Set<Int> = []

    /// Set by the app delegate when iOS wakes us to finish background downloads.
    var backgroundCompletion: (() -> Void)?

    private static let savedFile = "saved.json"
    private static let sessionID = "app.grail.downloads"

    // Delegate-queue only.
    private var lastReported: [Int: Double] = [:]
    /// Main thread: tries so far for a download that keeps breaking.
    private var attempts: [Int: Int] = [:]
    /// Waits before trying again: the server restarting or the VPN dropping
    /// breaks a download, and a minute later it works again.
    private static let backoff: [Double] = [3, 10, 30, 60, 120, 300, 600]

    private lazy var session: URLSession = {
        let cfg = URLSessionConfiguration.background(withIdentifier: Self.sessionID)
        cfg.httpCookieStorage = .shared
        cfg.httpShouldSetCookies = true
        cfg.isDiscretionary = false
        cfg.sessionSendsLaunchEvents = true
        cfg.httpMaximumConnectionsPerHost = 3
        return URLSession(configuration: cfg, delegate: self, delegateQueue: nil)
    }()

    private override init() {
        super.init()
        let list = Storage.readJSON(Self.savedFile, as: [Saved].self) ?? []
        // A file that vanished (storage cleanup, reinstall) is no longer saved.
        let present = list.filter {
            FileManager.default.fileExists(atPath: Storage.tracksDir.appendingPathComponent($0.file).path)
        }
        saved = Dictionary(present.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        if present.count != list.count { persist() }

        // Reattach to downloads still running from a previous launch.
        session.getAllTasks { tasks in
            let ids = tasks.compactMap { Self.parse($0.taskDescription)?.id }
            DispatchQueue.main.async {
                for id in ids where self.progress[id] == nil { self.progress[id] = 0 }
            }
        }
    }

    // MARK: Queries

    func isSaved(_ id: Int) -> Bool { saved[id] != nil }

    func localURL(_ id: Int) -> URL? {
        guard let s = saved[id] else { return nil }
        let url = Storage.tracksDir.appendingPathComponent(s.file)
        return FileManager.default.fileExists(atPath: url.path) ? url : nil
    }

    var totalBytes: Int64 { saved.values.reduce(0) { $0 + $1.bytes } }

    // MARK: Actions (main thread)

    func save(_ tracks: [Track]) {
        for track in tracks where saved[track.id] == nil && progress[track.id] == nil && track.isPlayableOnDevice {
            attempts[track.id] = 0
            guard start(track.id, ext: track.fileExtension) else { continue }
            // Its cover too, so the saved track looks right offline.
            ImageCache.shared.prefetch(track)
        }
    }

    func remove(_ ids: [Int]) {
        let set = Set(ids)
        for id in set {
            if let s = saved.removeValue(forKey: id) {
                try? FileManager.default.removeItem(at: Storage.tracksDir.appendingPathComponent(s.file))
            }
            progress[id] = nil
            attempts[id] = nil
            failed.remove(id)
        }
        persist()
        session.getAllTasks { tasks in
            for task in tasks where set.contains(Self.parse(task.taskDescription)?.id ?? -1) {
                task.cancel()
            }
        }
    }

    func removeAll() { remove(Array(saved.keys) + Array(progress.keys)) }

    func retryFailed(_ tracks: [Track]) {
        save(tracks.filter { failed.contains($0.id) })
    }

    /// Starts (or, with resume data, carries on) one download.
    @discardableResult
    private func start(_ id: Int, ext: String, resumeData: Data? = nil) -> Bool {
        let task: URLSessionDownloadTask
        if let resumeData {
            task = session.downloadTask(withResumeData: resumeData)
        } else {
            guard let url = try? APIClient.shared.streamURL(id) else { return false }
            task = session.downloadTask(with: URLRequest(url: url))
        }
        task.taskDescription = "\(id)|\(ext)"
        progress[id] = progress[id] ?? 0
        failed.remove(id)
        task.resume()
        return true
    }

    /// A download broke (connection lost, server restarting, 5xx): try again
    /// a little later, from where it stopped when the server allows it. Only
    /// after the last wait does it count as failed. "Not found" and "blocked"
    /// answers aren't retried: they won't change.
    private func broke(_ id: Int, ext: String, resumeData: Data?, final: Bool) {
        DispatchQueue.main.async {
            guard self.progress[id] != nil else { return }      // removed meanwhile
            let n = self.attempts[id] ?? 0
            guard !final, n < Self.backoff.count else {
                self.progress[id] = nil
                self.attempts[id] = nil
                self.failed.insert(id)
                return
            }
            self.attempts[id] = n + 1
            DispatchQueue.main.asyncAfter(deadline: .now() + Self.backoff[n]) {
                guard self.progress[id] != nil, self.saved[id] == nil else { return }
                self.start(id, ext: ext, resumeData: resumeData)
            }
        }
    }

    private func persist() {
        let list = Array(saved.values)
        DispatchQueue.global(qos: .utility).async { Storage.writeJSON(list, Self.savedFile) }
    }

    private static func parse(_ description: String?) -> (id: Int, ext: String)? {
        guard let parts = description?.split(separator: "|"), parts.count == 2,
              let id = Int(parts[0]) else { return nil }
        return (id, String(parts[1]))
    }
}

extension DownloadStore: URLSessionDownloadDelegate {
    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask,
                    didFinishDownloadingTo location: URL) {
        // The temp file is deleted as soon as this returns: move it now.
        guard let parsed = Self.parse(downloadTask.taskDescription) else { return }
        let id = parsed.id, ext = parsed.ext
        let code = (downloadTask.response as? HTTPURLResponse)?.statusCode ?? 0
        guard code == 200 else {
            // 4xx: gone, blocked or not allowed; anything else may pass soon.
            broke(id, ext: ext, resumeData: nil, final: (400..<500).contains(code) && code != 408 && code != 429)
            return
        }
        let name = "\(id).\(ext)"
        let dest = Storage.tracksDir.appendingPathComponent(name)
        do {
            try? FileManager.default.removeItem(at: dest)
            try FileManager.default.moveItem(at: location, to: dest)
        } catch {
            DispatchQueue.main.async { self.progress[id] = nil; self.failed.insert(id) }
            return
        }
        let entry = Saved(id: id, file: name, bytes: Storage.size(of: dest), savedAt: Date())
        lastReported[id] = nil
        DispatchQueue.main.async {
            self.progress[id] = nil
            self.attempts[id] = nil
            self.saved[id] = entry
            self.persist()
        }
    }

    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask,
                    didWriteData bytesWritten: Int64, totalBytesWritten: Int64,
                    totalBytesExpectedToWrite: Int64) {
        guard let id = Self.parse(downloadTask.taskDescription)?.id,
              totalBytesExpectedToWrite > 0 else { return }
        let fraction = Double(totalBytesWritten) / Double(totalBytesExpectedToWrite)
        // Don't redraw for every network packet.
        if fraction - (lastReported[id] ?? 0) < 0.1 && fraction < 1 { return }
        lastReported[id] = fraction
        DispatchQueue.main.async {
            if self.progress[id] != nil { self.progress[id] = fraction }
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard let error, let parsed = Self.parse(task.taskDescription) else { return }
        let id = parsed.id
        lastReported[id] = nil
        let ns = error as NSError
        let resume = ns.userInfo[NSURLSessionDownloadTaskResumeData] as? Data
        // Cancelled by remove(): nothing to do. Cancelled by the system with
        // resume data (the app was quit): carry on later like any break.
        if ns.code == NSURLErrorCancelled && resume == nil {
            DispatchQueue.main.async { self.progress[id] = nil }
            return
        }
        broke(id, ext: parsed.ext, resumeData: resume, final: false)
    }

    func urlSessionDidFinishEvents(forBackgroundURLSession session: URLSession) {
        DispatchQueue.main.async {
            self.backgroundCompletion?()
            self.backgroundCompletion = nil
        }
    }
}

/// Download progress, apart from DownloadStore so that only the views showing
/// it (the small ring beside a track, Settings) redraw as it moves.
final class DownloadProgress: ObservableObject {
    static let shared = DownloadProgress()
    @Published fileprivate(set) var value: [Int: Double] = [:]
}

/// Whole copies of the tracks around the one playing (a few back, a few
/// ahead) while the player streams. A dropped VPN or a restarting server then
/// doesn't stop the music: the track playing carries on from its copy, and
/// the next ones play from here. Only what the player asks to keep stays;
/// everything else is deleted, so it never grows past a handful of tracks.
@MainActor
final class StreamCache {
    static let shared = StreamCache()

    /// A track's copy is complete. The player swaps to it if the stream broke.
    var ready: ((Int) -> Void)?

    private let dir: URL
    /// Complete copies: track id → file name.
    private var files: [Int: String] = [:]
    private var wanted: [Int] = []
    private var exts: [Int: String] = [:]
    /// Answers that won't change (blocked, gone): not asked again.
    private var dead: Set<Int> = []
    private var retryAfter: [Int: Date] = [:]
    private var fetching: Int?
    private var worker: Task<Void, Never>?
    private var generation = 0

    private let session: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.httpCookieStorage = .shared
        cfg.httpShouldSetCookies = true
        cfg.timeoutIntervalForRequest = 20
        cfg.waitsForConnectivity = false
        return URLSession(configuration: cfg)
    }()

    private init() {
        let base = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
        dir = base.appendingPathComponent("GrailStream", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        for name in (try? FileManager.default.contentsOfDirectory(atPath: dir.path)) ?? [] {
            if let id = Int(name.split(separator: ".").first ?? ""), !name.hasSuffix(".part") {
                files[id] = name
            } else {
                try? FileManager.default.removeItem(at: dir.appendingPathComponent(name))
            }
        }
    }

    func has(_ id: Int) -> Bool { localURL(id) != nil }

    func localURL(_ id: Int) -> URL? {
        guard let name = files[id] else { return nil }
        let url = dir.appendingPathComponent(name)
        if FileManager.default.fileExists(atPath: url.path) { return url }
        files[id] = nil          // iOS cleared caches
        return nil
    }

    /// Keep exactly these, fetching what's missing in this order (most
    /// needed first). Anything else is deleted.
    func keep(_ tracks: [Track]) {
        let ids = tracks.map(\.id)
        for t in tracks { exts[t.id] = t.fileExtension }
        if ids != wanted {
            wanted = ids
            let keepSet = Set(ids)
            for (id, name) in files where !keepSet.contains(id) {
                try? FileManager.default.removeItem(at: dir.appendingPathComponent(name))
                files[id] = nil
            }
            if let f = fetching, !keepSet.contains(f) {
                // Fetching something not needed any more (skipped far away).
                worker?.cancel()
                worker = nil
                fetching = nil
            }
        }
        kick()
    }

    private func next() -> Int? {
        let now = Date()
        return wanted.first { files[$0] == nil && !dead.contains($0) && (retryAfter[$0] ?? .distantPast) <= now }
    }

    private func kick() {
        guard worker == nil, next() != nil else { return }
        generation += 1
        let gen = generation
        worker = Task { [weak self] in
            while let self, !Task.isCancelled, let id = self.next() {
                self.fetching = id
                let ok = await self.fetch(id)
                guard !Task.isCancelled else { break }
                self.fetching = nil
                if !ok {
                    self.retryAfter[id] = Date().addingTimeInterval(10)
                    DispatchQueue.main.asyncAfter(deadline: .now() + 10.5) { [weak self] in
                        MainActor.assumeIsolated { self?.kick() }
                    }
                }
            }
            guard let self, self.generation == gen else { return }
            self.worker = nil
            self.fetching = nil
        }
    }

    private func fetch(_ id: Int) async -> Bool {
        guard let url = try? APIClient.shared.streamURL(id) else { return false }
        do {
            let (tmp, response) = try await session.download(for: URLRequest(url: url))
            defer { try? FileManager.default.removeItem(at: tmp) }
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            guard code == 200 else {
                if (400..<500).contains(code), code != 408, code != 429 { dead.insert(id) }
                return false
            }
            guard wanted.contains(id) else { return true }
            let name = "\(id).\(exts[id] ?? "audio")"
            let dest = dir.appendingPathComponent(name)
            try? FileManager.default.removeItem(at: dest)
            try FileManager.default.moveItem(at: tmp, to: dest)
            files[id] = name
            retryAfter[id] = nil
            ready?(id)
            return true
        } catch {
            return false
        }
    }
}
