import UIKit

/// Covers, kept on disk forever once seen, so the library looks the same
/// offline. Network fetches only happen while the server is reachable:
/// otherwise every row would wait out a timeout.
final class ImageCache {
    static let shared = ImageCache()

    /// Set by AppModel from Connectivity (main thread).
    var networkAllowed = false

    private let memory = NSCache<NSString, UIImage>()
    /// Covers at the size a row draws them, decoded: scrolling a long list
    /// then only looks them up.
    private let thumbs = NSCache<NSString, UIImage>()
    private var inFlight: [String: Task<UIImage?, Never>] = [:]
    private let lock = NSLock()

    private init() {
        memory.countLimit = 60
        thumbs.totalCostLimit = 48 * 1024 * 1024
    }

    /// The pixel sizes thumbnails are made at: few, so one serves many views.
    private static func bucket(_ px: CGFloat) -> Int {
        [96, 160, 256, 400].first { CGFloat($0) >= px } ?? 600
    }

    /// A cover is known by its track and the server's version of it (the
    /// ?v= of its cover_url, the file's date): a track number the library
    /// gives out again, or a new cover, is then another picture, never the
    /// old one kept on the phone.
    private static func key(_ track: Track) -> String {
        let v = track.coverPath.flatMap { URLComponents(string: $0)?.queryItems?.first { $0.name == "v" }?.value } ?? "0"
        return "\(track.id)-\(v)"
    }

    private func thumbKey(_ track: Track, _ px: CGFloat) -> NSString { "\(Self.key(track))@\(Self.bucket(px))" as NSString }

    /// A thumbnail already made, from memory only: cheap enough for a view's body.
    func thumbnail(cached track: Track, px: CGFloat) -> UIImage? {
        thumbs.object(forKey: thumbKey(track, px))
    }

    /// A cover at about `px` pixels on its longest side, read and decoded off
    /// the main thread; fetched first when the phone hasn't got it.
    func thumbnail(_ track: Track, px: CGFloat) async -> UIImage? {
        let key = thumbKey(track, px)
        if let img = thumbs.object(forKey: key) { return img }
        let side = CGFloat(Self.bucket(px))
        let path = file(track).path
        var made = await Task.detached(priority: .userInitiated) { () -> UIImage? in
            guard let full = UIImage(contentsOfFile: path) else { return nil }
            return await full.byPreparingThumbnail(ofSize: Self.fit(full.size, side)) ?? full
        }.value
        if made == nil, let full = await load(track) {
            made = await full.byPreparingThumbnail(ofSize: Self.fit(full.size, side)) ?? full
        }
        if let made {
            let cost = Int(made.size.width * made.size.height * made.scale * made.scale * 4)
            thumbs.setObject(made, forKey: key, cost: cost)
        }
        return made
    }

    private static func fit(_ size: CGSize, _ side: CGFloat) -> CGSize {
        let longest = max(size.width, size.height, 1)
        let k = min(1, side / longest)
        return CGSize(width: max(1, size.width * k), height: max(1, size.height * k))
    }

    private func file(_ track: Track) -> URL {
        Storage.coversDir.appendingPathComponent("\(Self.key(track)).jpg")
    }

    /// Where covers were kept before they had versions: offline only.
    private func oldFile(_ id: Int) -> URL {
        Storage.coversDir.appendingPathComponent("\(id).jpg")
    }

    /// Memory or disk only — never the network. Safe from any thread.
    func cached(_ track: Track) -> UIImage? {
        let key = Self.key(track) as NSString
        if let img = memory.object(forKey: key) { return img }
        var data = try? Data(contentsOf: file(track))
        if data == nil, !networkAllowed { data = try? Data(contentsOf: oldFile(track.id)) }
        guard let data, let img = UIImage(data: data) else { return nil }
        memory.setObject(img, forKey: key)
        return img
    }

    func load(_ track: Track) async -> UIImage? {
        if let img = cached(track) { return img }
        guard networkAllowed else { return nil }
        let key = Self.key(track)
        let task: Task<UIImage?, Never> = lock.withLock {
            if let running = inFlight[key] { return running }
            let task = Task<UIImage?, Never> { [weak self] in
                guard let self, let url = APIClient.shared.coverURL(track) else { return nil }
                return await self.fetch(url, track: track)
            }
            inFlight[key] = task
            return task
        }
        let img = await task.value
        lock.withLock { inFlight[key] = nil }
        return img
    }

    func prefetch(_ track: Track) {
        Task { _ = await load(track) }
    }

    private func fetch(_ url: URL, track: Track) async -> UIImage? {
        guard let result = try? await APIClient.shared.session.data(from: url) else { return nil }
        let (data, response) = result
        guard (response as? HTTPURLResponse)?.statusCode == 200,
              let img = UIImage(data: data) else { return nil }
        let small = Self.downscale(img, maxSide: 600)
        if let jpg = small.jpegData(compressionQuality: 0.85) {
            try? jpg.write(to: file(track), options: .atomic)
            try? FileManager.default.removeItem(at: oldFile(track.id))
        }
        memory.setObject(small, forKey: Self.key(track) as NSString)
        return small
    }

    private static func downscale(_ img: UIImage, maxSide: CGFloat) -> UIImage {
        let side = max(img.size.width, img.size.height)
        guard side > maxSide else { return img }
        let scale = maxSide / side
        let size = CGSize(width: img.size.width * scale, height: img.size.height * scale)
        return UIGraphicsImageRenderer(size: size).image { _ in img.draw(in: CGRect(origin: .zero, size: size)) }
    }

    func clearDisk() {
        memory.removeAllObjects()
        try? FileManager.default.removeItem(at: Storage.coversDir)
        try? FileManager.default.createDirectory(at: Storage.coversDir, withIntermediateDirectories: true)
    }
}
