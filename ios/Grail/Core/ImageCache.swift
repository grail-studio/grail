import UIKit

/// Covers, kept on disk forever once seen, so the library looks the same
/// offline. Network fetches only happen while the server is reachable:
/// otherwise every row would wait out a timeout.
final class ImageCache {
    static let shared = ImageCache()

    /// Set by AppModel from Connectivity (main thread).
    var networkAllowed = false

    private let memory = NSCache<NSNumber, UIImage>()
    /// Covers at the size a row draws them, decoded: scrolling a long list
    /// then only looks them up.
    private let thumbs = NSCache<NSString, UIImage>()
    private var inFlight: [Int: Task<UIImage?, Never>] = [:]
    private let lock = NSLock()

    private init() {
        memory.countLimit = 60
        thumbs.totalCostLimit = 48 * 1024 * 1024
    }

    /// The pixel sizes thumbnails are made at: few, so one serves many views.
    private static func bucket(_ px: CGFloat) -> Int {
        [96, 160, 256, 400].first { CGFloat($0) >= px } ?? 600
    }

    private func thumbKey(_ id: Int, _ px: CGFloat) -> NSString { "\(id)@\(Self.bucket(px))" as NSString }

    /// A thumbnail already made, from memory only: cheap enough for a view's body.
    func thumbnail(cached id: Int, px: CGFloat) -> UIImage? {
        thumbs.object(forKey: thumbKey(id, px))
    }

    /// A cover at about `px` pixels on its longest side, read and decoded off
    /// the main thread; fetched first when the phone hasn't got it.
    func thumbnail(_ track: Track, px: CGFloat) async -> UIImage? {
        let key = thumbKey(track.id, px)
        if let img = thumbs.object(forKey: key) { return img }
        let side = CGFloat(Self.bucket(px))
        let path = file(track.id).path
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

    private func file(_ id: Int) -> URL {
        Storage.coversDir.appendingPathComponent("\(id).jpg")
    }

    /// Memory or disk only — never the network. Safe from any thread.
    func cached(_ id: Int) -> UIImage? {
        let key = NSNumber(value: id)
        if let img = memory.object(forKey: key) { return img }
        guard let data = try? Data(contentsOf: file(id)), let img = UIImage(data: data) else { return nil }
        memory.setObject(img, forKey: key)
        return img
    }

    func load(_ track: Track) async -> UIImage? {
        if let img = cached(track.id) { return img }
        guard networkAllowed else { return nil }
        let id = track.id
        let task: Task<UIImage?, Never> = lock.withLock {
            if let running = inFlight[id] { return running }
            let task = Task<UIImage?, Never> { [weak self] in
                guard let self, let url = APIClient.shared.coverURL(track) else { return nil }
                return await self.fetch(url, id: id)
            }
            inFlight[id] = task
            return task
        }
        let img = await task.value
        lock.withLock { inFlight[id] = nil }
        return img
    }

    func prefetch(_ track: Track) {
        Task { _ = await load(track) }
    }

    private func fetch(_ url: URL, id: Int) async -> UIImage? {
        guard let result = try? await APIClient.shared.session.data(from: url) else { return nil }
        let (data, response) = result
        guard (response as? HTTPURLResponse)?.statusCode == 200,
              let img = UIImage(data: data) else { return nil }
        let small = Self.downscale(img, maxSide: 600)
        if let jpg = small.jpegData(compressionQuality: 0.85) {
            try? jpg.write(to: file(id), options: .atomic)
        }
        memory.setObject(small, forKey: NSNumber(value: id))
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
