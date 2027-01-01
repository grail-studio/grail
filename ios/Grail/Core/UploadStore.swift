import Foundation
import UniformTypeIdentifiers

/// Settings → Add music: music files (or whole folders) from Files on the
/// phone go to the server's inbox, one file per request, the same way the
/// web page sends them (POST /api/inbox/upload). The server then identifies,
/// tags and files them like a download; GET /api/inbox says what happened.
@MainActor
final class UploadStore: ObservableObject {
    static let shared = UploadStore()

    struct Entry: Decodable, Identifiable {
        let file: String
        let status: String
        let artist: String?
        let title: String?
        let album: String?
        let message: String?
        let at: Double
        let by: String?
        var id: String { "\(at)-\(file)" }

        var label: String {
            switch status {
            case "added": return L("Added")
            case "duplicate": return L("Already had")
            case "blocked": return L("Not added")
            default: return L("Failed")
            }
        }
        var name: String {
            if let title, !title.isEmpty { return [artist, title].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " — ") }
            return (file as NSString).lastPathComponent
        }
    }

    struct Status: Decodable {
        let current: String?
        let waiting: Int
        let log: [Entry]
    }

    static let audioExtensions: Set<String> = ["mp3", "flac", "m4a", "aac", "alac", "ogg", "oga", "opus",
                                               "ape", "wv", "wav", "aiff", "aif", "webm"]
    static var pickerTypes: [UTType] {
        [.audio, .folder] + ["flac", "opus", "ogg", "ape", "wv", "aiff"].compactMap { UTType(filenameExtension: $0) }
    }

    @Published private(set) var sending = false
    @Published private(set) var total = 0
    @Published private(set) var done = 0
    @Published private(set) var failed = 0
    @Published private(set) var bytesTotal: Int64 = 0
    @Published private(set) var bytesSent: Int64 = 0
    @Published private(set) var message: String?
    @Published private(set) var status: Status?

    var progressText: String {
        let n = min(total, done + failed + 1)
        let sent = ByteCountFormatter.string(fromByteCount: bytesSent, countStyle: .file)
        let all = ByteCountFormatter.string(fromByteCount: bytesTotal, countStyle: .file)
        return L("Sending {0} of {1} · {2} of {3}", n, total, sent, all)
    }

    var fraction: Double { bytesTotal > 0 ? min(1, Double(bytesSent) / Double(bytesTotal)) : 0 }

    /// Uploads can take minutes; the shared client gives up after 150 s.
    private let session: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 120
        cfg.timeoutIntervalForResource = 60 * 60
        cfg.httpCookieStorage = .shared
        cfg.httpCookieAcceptPolicy = .always
        cfg.httpShouldSetCookies = true
        return URLSession(configuration: cfg)
    }()

    private struct Item {
        let url: URL          // the file
        let path: String      // as the server should file it: "Album/01 Song.flac"
        let size: Int64
    }

    // MARK: Sending

    func send(_ picked: [URL]) {
        guard !sending else { message = L("Still sending the last batch."); return }
        let scoped = picked.filter { $0.startAccessingSecurityScopedResource() }
        sending = true
        message = nil
        done = 0; failed = 0; bytesSent = 0
        Task {
            defer {
                scoped.forEach { $0.stopAccessingSecurityScopedResource() }
                sending = false
            }
            let items = await Task.detached { Self.collect(picked) }.value
            total = items.count
            bytesTotal = items.reduce(0) { $0 + $1.size }
            guard !items.isEmpty else { message = L("No music files there."); return }

            let batch = Self.batchName()
            var sentBefore: Int64 = 0
            for item in items {
                let base = sentBefore
                do {
                    try await upload(item, batch: batch) { [weak self] sent in
                        Task { @MainActor in self?.bytesSent = base + sent }
                    }
                    done += 1
                } catch APIError.http(let code, _) where code == 404 {
                    message = L("This server can't take music yet: it needs updating.")
                    return
                } catch {
                    failed += 1
                    message = error.localizedDescription
                }
                sentBefore += item.size
                bytesSent = sentBefore
            }
            message = L("Sent {0} files", done) + (failed > 0 ? L(", {0} failed", failed) : "")
                + L(". Grail is filing them now.")
            _ = try? await APIClient.shared.request("/api/inbox/scan", method: "POST")
            await follow()
        }
    }

    /// Files of what was picked: a folder's music files keep their folders
    /// (so an album stays together); other files are skipped.
    nonisolated private static func collect(_ picked: [URL]) -> [Item] {
        var items: [Item] = []
        let fm = FileManager.default
        for url in picked {
            let isDir = (try? url.resourceValues(forKeys: [.isDirectoryKey]))?.isDirectory ?? false
            if isDir {
                let base = url.standardizedFileURL.path
                let top = url.lastPathComponent
                guard let walker = fm.enumerator(at: url, includingPropertiesForKeys: [.isDirectoryKey, .fileSizeKey],
                                                 options: [.skipsHiddenFiles]) else { continue }
                for case let f as URL in walker {
                    guard audioExtensions.contains(f.pathExtension.lowercased()) else { continue }
                    let full = f.standardizedFileURL.path
                    let rel = full.hasPrefix(base + "/") ? String(full.dropFirst(base.count + 1)) : f.lastPathComponent
                    items.append(Item(url: f, path: top + "/" + rel, size: size(of: f)))
                }
            } else if audioExtensions.contains(url.pathExtension.lowercased()) {
                items.append(Item(url: url, path: url.lastPathComponent, size: size(of: url)))
            }
        }
        return items.sorted { $0.path.localizedStandardCompare($1.path) == .orderedAscending }
    }

    nonisolated private static func size(of url: URL) -> Int64 {
        Int64((try? url.resourceValues(forKeys: [.fileSizeKey]))?.fileSize ?? 0)
    }

    nonisolated private static func batchName() -> String {
        let f = DateFormatter()
        f.dateFormat = "yyyyMMddHHmmss"
        f.locale = Locale(identifier: "en_US_POSIX")
        return f.string(from: Date())
    }

    private func upload(_ item: Item, batch: String, progress: @escaping @Sendable (Int64) -> Void) async throws {
        var req = URLRequest(url: try APIClient.shared.url("/api/inbox/upload"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        let boundary = "grail-\(UUID().uuidString)"
        req.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")

        // The body goes through a temporary file, so a big FLAC is never held in memory.
        let body = try await Task.detached {
            try Self.multipart(item, batch: batch, boundary: boundary)
        }.value
        defer { try? FileManager.default.removeItem(at: body) }

        let watcher = UploadProgress(onSent: progress)
        let (data, response) = try await session.upload(for: req, fromFile: body, delegate: watcher)
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        if code == 401 { throw APIError.notSignedIn }
        guard (200..<300).contains(code) else { throw APIError.http(code, String(data: data, encoding: .utf8)) }
    }

    nonisolated private static func multipart(_ item: Item, batch: String, boundary: String) throws -> URL {
        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("upload-\(UUID().uuidString)")
        FileManager.default.createFile(atPath: tmp.path, contents: nil)
        let out = try FileHandle(forWritingTo: tmp)
        defer { try? out.close() }

        func text(_ s: String) throws { try out.write(contentsOf: Data(s.utf8)) }
        func field(_ name: String, _ value: String) throws {
            try text("--\(boundary)\r\nContent-Disposition: form-data; name=\"\(name)\"\r\n\r\n\(value)\r\n")
        }
        try field("batch", batch)
        try field("path", item.path)
        let filename = item.url.lastPathComponent.replacingOccurrences(of: "\"", with: "'")
        try text("--\(boundary)\r\nContent-Disposition: form-data; name=\"file\"; filename=\"\(filename)\"\r\n"
                 + "Content-Type: application/octet-stream\r\n\r\n")

        // Coordinated read: a file in iCloud Drive is downloaded first.
        var readError: Error?
        var coordError: NSError?
        NSFileCoordinator().coordinate(readingItemAt: item.url, options: [], error: &coordError) { url in
            do {
                let inp = try FileHandle(forReadingFrom: url)
                defer { try? inp.close() }
                while let chunk = try inp.read(upToCount: 1 << 20), !chunk.isEmpty {
                    try out.write(contentsOf: chunk)
                }
            } catch {
                readError = error
            }
        }
        if let e = coordError ?? readError { throw e }
        try text("\r\n--\(boundary)--\r\n")
        return tmp
    }

    private final class UploadProgress: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
        let onSent: @Sendable (Int64) -> Void
        init(onSent: @escaping @Sendable (Int64) -> Void) { self.onSent = onSent }
        func urlSession(_ session: URLSession, task: URLSessionTask, didSendBodyData bytesSent: Int64,
                        totalBytesSent: Int64, totalBytesExpectedToSend: Int64) {
            onSent(totalBytesSent)
        }
    }

    // MARK: What happened

    func refresh() async {
        if let s = try? await APIClient.shared.get("/api/inbox", as: Status.self) {
            status = s
        }
    }

    /// Forgets the list of what happened (one's own lines; the admin's all).
    func clear() async {
        _ = try? await APIClient.shared.request("/api/inbox/clear", method: "POST")
        await refresh()
    }

    /// While the server is still filing what was sent, look again now and then.
    private func follow() async {
        for _ in 0..<60 {
            await refresh()
            if let s = status, s.current == nil, s.waiting == 0 { return }
            try? await Task.sleep(nanoseconds: 4_000_000_000)
        }
    }
}
