import Foundation

enum APIError: LocalizedError {
    case notConfigured
    case notSignedIn
    case wrongCredentials
    case http(Int, String?)

    var errorDescription: String? {
        switch self {
        case .notConfigured: return L("Server address is not set")
        case .notSignedIn: return L("Not signed in")
        case .wrongCredentials: return L("Wrong username or password")
        case .http(let code, let body):
            if let body, let data = body.data(using: .utf8),
               let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let msg = obj["error"] as? String {
                return msg
            }
            return L("Server error {0}", code)
        }
    }
}

/// The Flask API. Sign-in is the same session cookie the web app uses (kept
/// 90 days by the server, persisted by HTTPCookieStorage). Every request has a
/// short timeout: without the VPN the server is simply unreachable, and the
/// app must find that out fast instead of hanging.
final class APIClient {
    static let shared = APIClient()

    let session: URLSession

    private init() {
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 10
        cfg.timeoutIntervalForResource = 150
        cfg.waitsForConnectivity = false
        cfg.httpCookieStorage = .shared
        cfg.httpCookieAcceptPolicy = .always
        cfg.httpShouldSetCookies = true
        session = URLSession(configuration: cfg)
    }

    func url(_ path: String) throws -> URL {
        guard let base = AppConfig.serverURL,
              let url = URL(string: path, relativeTo: base) else { throw APIError.notConfigured }
        return url.absoluteURL
    }

    @discardableResult
    func request(_ path: String, method: String = "GET", json: [String: Any]? = nil,
                 timeout: TimeInterval = 10) async throws -> Data {
        var req = URLRequest(url: try url(path), timeoutInterval: timeout)
        req.httpMethod = method
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        req.setValue(I18n.shared.lang, forHTTPHeaderField: "X-Grail-Lang")
        if let json {
            req.httpBody = try JSONSerialization.data(withJSONObject: json)
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let (data, response) = try await session.data(for: req)
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        if code == 401 { throw APIError.notSignedIn }
        guard (200..<300).contains(code) else { throw APIError.http(code, String(data: data, encoding: .utf8)) }
        return data
    }

    /// Admin: delete tracks from the server for good (files included).
    /// Returns the ids actually deleted and per-file errors.
    func deleteTracks(_ ids: [Int]) async throws -> (deleted: [Int], errors: [String]) {
        struct Answer: Decodable { let deleted: [Int]; let errors: [String]? }
        let data = try await request("/api/library/delete", method: "POST", json: ["ids": ids], timeout: 60)
        let a = try JSONDecoder().decode(Answer.self, from: data)
        return (a.deleted, a.errors ?? [])
    }

    /// A long search dies with the connection when the phone locks, changes
    /// network or the server restarts. Ask again instead of showing an error.
    private func patiently(_ work: () async throws -> Data) async throws -> Data {
        var attempt = 0
        while true {
            do {
                return try await work()
            } catch let e as URLError where attempt < 3 &&
                [.networkConnectionLost, .cannotConnectToHost, .notConnectedToInternet].contains(e.code) {
                attempt += 1
                try await Task.sleep(nanoseconds: UInt64(attempt) * 3_000_000_000)
            }
        }
    }

    /// Look for a failed download at somebody else; a job to poll like Get.
    func downloadElsewhere(_ id: Int) async throws -> GetJob {
        try JSONDecoder().decode(GetJob.self, from: try await request("/api/downloads/\(id)/elsewhere", method: "POST"))
    }

    func get<T: Decodable>(_ path: String, as type: T.Type, timeout: TimeInterval = 10) async throws -> T {
        try JSONDecoder().decode(T.self, from: try await request(path, timeout: timeout))
    }

    // MARK: Reachability

    enum Probe {
        case unreachable
        case signedOut
        case signedIn(User)
    }

    /// One quick request that answers both "is the server there?" and "am I
    /// signed in?". Anything that isn't a clean answer counts as unreachable —
    /// including an HTML login page from a proxy in front of the app.
    func probe() async -> Probe {
        do {
            return .signedIn(try await get("/api/auth/me", as: User.self, timeout: 3))
        } catch APIError.notSignedIn {
            return .signedOut
        } catch {
            return .unreachable
        }
    }

    // MARK: Account

    func login(username: String, password: String) async throws -> User {
        do {
            let data = try await request("/api/auth/login", method: "POST",
                                         json: ["username": username, "password": password])
            return try JSONDecoder().decode(User.self, from: data)
        } catch APIError.notSignedIn {
            throw APIError.wrongCredentials
        }
    }

    func logout() async {
        _ = try? await request("/api/auth/logout", method: "POST", timeout: 3)
        if let base = AppConfig.serverURL {
            for cookie in HTTPCookieStorage.shared.cookies(for: base) ?? [] {
                HTTPCookieStorage.shared.deleteCookie(cookie)
            }
        }
    }

    // MARK: Library

    func allSongs() async throws -> [Track] {
        var all: [Track] = []
        let page = 500
        var offset = 0
        while true {
            let batch = try await get("/api/beets/songs/all?count=\(page)&offset=\(offset)",
                                      as: [Track].self, timeout: 30)
            all += batch
            if batch.count < page { break }
            offset += page
        }
        return all
    }

    /// Library tracks like this one, best first, without it.
    func trackInfo(_ id: Int) async throws -> TrackInfo {
        try await get("/api/library/songs/\(id)/info", as: TrackInfo.self)
    }

    func similarTracks(to id: Int) async throws -> [Track] {
        try await get("/api/library/songs/\(id)/similar?limit=40", as: [Track].self, timeout: 30)
    }

    func likedIDs() async throws -> [Int] {
        try await get("/api/library/liked/ids", as: [Int].self)
    }

    func toggleLike(_ id: Int) async throws -> Bool {
        struct Answer: Decodable { let liked: Bool }
        let data = try await request("/api/library/liked/\(id)/toggle", method: "POST")
        return try JSONDecoder().decode(Answer.self, from: data).liked
    }

    // MARK: Lyrics

    func lyrics(_ id: Int) async throws -> Lyrics {
        try await get("/api/lyrics/\(id)", as: Lyrics.self)
    }

    func refreshLyrics(_ id: Int) async throws {
        try await request("/api/lyrics/\(id)/refresh", method: "POST")
    }

    func setLyricsOffset(_ id: Int, ms: Int) async throws {
        try await request("/api/lyrics/\(id)/offset", method: "POST", json: ["offset_ms": ms])
    }

    // MARK: Playlists

    struct PlaylistSummary: Decodable {
        let id: Int
        let name: String
    }

    func playlists() async throws -> [PlaylistSummary] {
        try await get("/api/library/playlists", as: [PlaylistSummary].self)
    }

    /// In playlist order; tracks gone from the library are already left out.
    func playlistTrackIDs(_ id: Int) async throws -> [Int] {
        try await get("/api/library/playlist/\(id)/songs", as: [Track].self, timeout: 20).map(\.id)
    }

    func createPlaylist(_ name: String) async throws -> Int {
        struct Answer: Decodable { let id: Int }
        let data = try await request("/api/library/playlists", method: "POST", json: ["name": name])
        return try JSONDecoder().decode(Answer.self, from: data).id
    }

    func renamePlaylist(_ id: Int, name: String) async throws {
        try await request("/api/library/playlists/\(id)", method: "PUT", json: ["name": name])
    }

    func deletePlaylist(_ id: Int) async throws {
        try await request("/api/library/playlists/\(id)", method: "DELETE")
    }

    func addToPlaylist(_ id: Int, trackIDs: [Int]) async throws {
        try await request("/api/library/playlists/\(id)/tracks", method: "POST", json: ["song_ids": trackIDs])
    }

    func removeFromPlaylist(_ id: Int, trackID: Int) async throws {
        try await request("/api/library/playlists/\(id)/tracks/\(trackID)", method: "DELETE")
    }

    func reorderPlaylist(_ id: Int, trackIDs: [Int]) async throws {
        try await request("/api/library/playlists/\(id)/order", method: "PUT", json: ["beets_ids": trackIDs])
    }

    // MARK: Player (protocol v2, docs/player-protocol.md)

    /// One command to this person's player. Every command carries this
    /// phone's id and a fresh cmd_id, so a retry is never applied twice.
    /// `room`: "me" (your own player) or "u:<id>", the host's player in a jam.
    func playerCommand(_ cmd: String, _ args: [String: Any] = [:], room: String = "me") async throws -> PlayerSnapshot {
        struct Answer: Decodable { let state: PlayerSnapshot }
        var body = args
        body["cmd"] = cmd
        body["room"] = room
        // A jam guest's phone never plays the host's music, so it must not
        // become the device that does (the server makes the sender the
        // speaker when nothing is playing).
        if room == "me" { body["device_id"] = AppConfig.deviceID }
        body["cmd_id"] = UUID().uuidString
        let data = try await request("/api/player/command", method: "POST", json: body)
        return try JSONDecoder().decode(Answer.self, from: data).state
    }

    /// "This phone is here" (every few seconds while the app is open or
    /// playing): the web then lists it and can move the music to it.
    struct Heartbeat: Decodable {
        struct Jam: Decodable {
            struct Guest: Decodable { let status: String }
            let guests: [Guest]?
        }
        let active: Bool?
        /// Nobody plays this person's music right now.
        let free: Bool?
        /// For the device playing the music: the player's version now, and
        /// whether someone else changed it since the version this device sent.
        let rev: Int?
        let changed: Bool?
        let jam: Jam?
        var hasJamGuests: Bool { jam?.guests?.contains { $0.status == "joined" } ?? false }
    }
    func heartbeat(_ body: [String: Any]) async throws -> Heartbeat {
        try JSONDecoder().decode(Heartbeat.self, from: try await request("/api/player/heartbeat", method: "POST", json: body, timeout: 6))
    }

    func playerState(room: String = "me") async throws -> PlayerSnapshot {
        try await get("/api/player/state?room=\(room)", as: PlayerSnapshot.self, timeout: 5)
    }

    // MARK: Jam (several people driving one person's player)

    func jamState() async throws -> JamState {
        try await get("/api/jam", as: JamState.self, timeout: 8)
    }

    @discardableResult
    func jamInvite(_ userID: Int) async throws -> JamState {
        try JSONDecoder().decode(JamState.self, from: try await request("/api/jam/invite", method: "POST", json: ["user_id": userID]))
    }

    @discardableResult
    func jamRespond(hostID: Int, accept: Bool) async throws -> JamState {
        try JSONDecoder().decode(JamState.self, from: try await request("/api/jam/respond", method: "POST",
                                                                         json: ["host_id": hostID, "accept": accept]))
    }

    /// A guest leaving (hostID), or the host removing a guest or an invite (userID).
    @discardableResult
    func jamLeave(hostID: Int? = nil, userID: Int? = nil) async throws -> JamState {
        var body: [String: Any] = [:]
        if let hostID { body["host_id"] = hostID }
        if let userID { body["user_id"] = userID }
        return try JSONDecoder().decode(JamState.self, from: try await request("/api/jam/leave", method: "POST", json: body))
    }

    @discardableResult
    func jamEnd() async throws -> JamState {
        try JSONDecoder().decode(JamState.self, from: try await request("/api/jam/end", method: "POST", json: [:]))
    }

    /// The host leaves; the guest goes on with the queue and the speaker.
    func jamHandOver(userID: Int) async throws -> JamState {
        try JSONDecoder().decode(JamState.self, from: try await request("/api/jam/hand_over", method: "POST",
                                                                         json: ["user_id": userID]))
    }

    /// Join whoever is listening on this speaker, without an invitation.
    func jamJoin(speakerID: String) async throws -> JamState {
        try JSONDecoder().decode(JamState.self, from: try await request("/api/jam/join", method: "POST",
                                                                         json: ["speaker_id": speakerID]))
    }

    /// The host's say: may guests choose the speaker.
    func jamSettings(guestsCanPick: Bool) async throws -> JamState {
        try JSONDecoder().decode(JamState.self, from: try await request("/api/jam/settings", method: "POST",
                                                                         json: ["guests_can_pick": guestsCanPick]))
    }

    /// In a jam (`room` = "u:<host>") the host's speakers are in the list too.
    func speakers(room: String = "me") async throws -> [Speaker] {
        try await get("/api/player/shared?room=\(room)", as: [Speaker].self, timeout: 5)
    }

    /// "Play here" on a speaker: it becomes the output of this person's player.
    /// Someone else listening on it: refused (423) unless `take`.
    func speakerPlayHere(_ id: String, room: String = "me", take: Bool = false) async throws -> PlayerSnapshot {
        struct Answer: Decodable { let state: PlayerSnapshot }
        let escaped = id.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? id
        let data = try await request("/api/player/speakers/\(escaped)/play", method: "POST", json: ["room": room, "take": take])
        return try JSONDecoder().decode(Answer.self, from: data).state
    }

    func playedTimes() async throws -> [String: Double] {
        try await get("/api/player/played", as: [String: Double].self, timeout: 10)
    }

    func devices() async throws -> [PlayerDevice] {
        try await get("/api/player/devices", as: [PlayerDevice].self, timeout: 5)
    }

    // MARK: Discover & downloads

    private func query(_ s: String) -> String {
        s.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed.subtracting(CharacterSet(charactersIn: "&+=?"))) ?? s
    }

    /// Not only the library: top tracks of artists like this one (Deezer).
    func similarElsewhere(artist: String) async throws -> [CatalogTrack] {
        try await get("/api/recommendations/track?limit=40&artist=\(query(artist))",
                      as: [CatalogTrack].self, timeout: 25)
    }

    func catalogTracks(_ q: String, limit: Int = 40, final: Bool = false) async throws -> CatalogPage<CatalogTrack> {
        try await get("/api/search/catalog?type=tracks&limit=\(limit)&q=\(query(q))\(final ? "&final=1" : "")",
                      as: CatalogPage<CatalogTrack>.self, timeout: 25)
    }

    func catalogAlbums(_ q: String, limit: Int = 40, final: Bool = false) async throws -> CatalogPage<CatalogAlbum> {
        try await get("/api/search/catalog?type=albums&limit=\(limit)&q=\(query(q))\(final ? "&final=1" : "")",
                      as: CatalogPage<CatalogAlbum>.self, timeout: 25)
    }

    func catalogAlbum(_ album: CatalogAlbum) async throws -> CatalogAlbumDetail {
        let path = album.deezerID.map { "/api/album/tracks?dz=\($0)" }
            ?? "/api/album/tracks?artist=\(query(album.artist))&album=\(query(album.name))"
        return try await getKeeping(path, as: CatalogAlbumDetail.self, timeout: 20)
    }

    func keptCatalogAlbum(_ album: CatalogAlbum) -> CatalogAlbumDetail? {
        let path = album.deezerID.map { "/api/album/tracks?dz=\($0)" }
            ?? "/api/album/tracks?artist=\(query(album.artist))&album=\(query(album.name))"
        return kept(path, as: CatalogAlbumDetail.self)
    }

    /// Start a one-tap download; the answer is a job to poll.
    func getBest(_ body: [String: Any]) async throws -> GetJob {
        try JSONDecoder().decode(GetJob.self, from: try await request("/api/get", method: "POST", json: body))
    }

    func getJob(_ id: String) async throws -> GetJob {
        try await get("/api/get/\(id)", as: GetJob.self, timeout: 5)
    }

    func moods() async throws -> [MoodPlaylist] {
        struct Answer: Decodable { let moods: [MoodPlaylist] }
        return try await get("/api/moods", as: Answer.self, timeout: 20).moods
    }

    func discoverHome(refresh: Bool = false) async throws -> DiscoverFeed {
        try await get("/api/discover/home?scope=me" + (refresh ? "&refresh=1" : ""), as: DiscoverFeed.self, timeout: 60)
    }

    func newReleases() async throws -> [CatalogAlbum] {
        try await get("/api/discover/releases?scope=me", as: ReleasesPage.self, timeout: 120).items
    }

    func catalogArtists(_ q: String, limit: Int = 30, final: Bool = false) async throws -> CatalogPage<CatalogArtist> {
        try await get("/api/search/catalog?type=artists&limit=\(limit)&q=\(query(q))\(final ? "&final=1" : "")",
                      as: CatalogPage<CatalogArtist>.self, timeout: 25)
    }

    func artistPage(_ name: String) async throws -> ArtistPage {
        try await getKeeping("/api/artist/\(pathPart(name))", as: ArtistPage.self, timeout: 25)
    }

    /// All of an artist's albums / tracks (the page shows the first few).
    func artistAlbums(_ name: String) async throws -> [CatalogAlbum] {
        let items = try await getKeeping("/api/artist/\(pathPart(name))/albums?limit=100",
                                         as: CatalogPage<CatalogAlbum>.self, timeout: 25).items
        return items.map { a in var a = a; if a.artist.isEmpty { a.artist = name }; return a }
    }

    func artistTracks(_ name: String) async throws -> [CatalogTrack] {
        try await getKeeping("/api/artist/\(pathPart(name))/tracks?limit=100",
                             as: CatalogPage<CatalogTrack>.self, timeout: 25).items
    }

    func keptArtistAlbums(_ name: String) -> [CatalogAlbum]? {
        kept("/api/artist/\(pathPart(name))/albums?limit=100", as: CatalogPage<CatalogAlbum>.self)?.items
            .map { a in var a = a; if a.artist.isEmpty { a.artist = name }; return a }
    }

    func keptArtistTracks(_ name: String) -> [CatalogTrack]? {
        kept("/api/artist/\(pathPart(name))/tracks?limit=100", as: CatalogPage<CatalogTrack>.self)?.items
    }

    /// The artist page as last seen, for showing at once (and offline).
    func keptArtistPage(_ name: String) -> ArtistPage? {
        kept("/api/artist/\(pathPart(name))", as: ArtistPage.self)
    }

    // MARK: Pages kept on the phone

    /// GET, and keep the answer on the phone for `kept`.
    private func getKeeping<T: Decodable>(_ path: String, as type: T.Type, timeout: TimeInterval) async throws -> T {
        let data = try await request(path, timeout: timeout)
        let value = try JSONDecoder().decode(T.self, from: data)
        let file = Self.keptFile(path)
        DispatchQueue.global(qos: .utility).async { try? data.write(to: file, options: .atomic) }
        return value
    }

    func kept<T: Decodable>(_ path: String, as type: T.Type) -> T? {
        guard let data = try? Data(contentsOf: Self.keptFile(path)) else { return nil }
        return try? JSONDecoder().decode(T.self, from: data)
    }

    /// Stable file name for a path (FNV-1a; String.hashValue changes per launch).
    private static func keptFile(_ path: String) -> URL {
        var h: UInt64 = 0xcbf29ce484222325
        for b in path.utf8 { h = (h ^ UInt64(b)) &* 0x100000001b3 }
        return Storage.pagesDir.appendingPathComponent(String(h, radix: 16) + ".json")
    }

    /// 30-second preview from the catalog; nil when there is none.
    func previewURL(artist: String, title: String) async throws -> URL? {
        struct Answer: Decodable { let preview_url: String? }
        let a = try await get("/api/preview?artist=\(query(artist))&title=\(query(title))", as: Answer.self, timeout: 12)
        return a.preview_url.flatMap(URL.init(string:))
    }

    /// Every copy Soulseek and YouTube have of a track (/api/search), in the
    /// server's order: the best sound of the right song first.
    func sourceResults(artist: String, title: String, album: String?) async throws -> [SourceResult] {
        var path = "/api/search?track=\(query(title))&artist=\(query(artist))&sources=soulseek&sources=youtube"
        if let album, !album.isEmpty { path += "&album=\(query(album))" }
        let data = try await patiently { try await self.request(path, timeout: 110) }
        let list = (try JSONSerialization.jsonObject(with: data) as? [[String: Any]]) ?? []
        return list.enumerated().map { SourceResult(id: $0.offset, raw: $0.element) }
    }

    /// Download one picked result. Answers a short note for the banner.
    func download(_ result: SourceResult) async throws -> String {
        let data = try await request("/api/download", method: "POST", json: result.raw, timeout: 15)
        let answer = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
        if answer["status"] as? String == "already_in_library" { return L("Already in the library") }
        return L("Downloading {0} from {1}", result.format, result.source == "soulseek" ? (result.peer ?? "Soulseek") : "YouTube")
    }

    /// Copies of an album on Soulseek, closest to the tracklist first.
    func albumCopies(artist: String, album: String) async throws -> [AlbumCopy] {
        let path = "/api/search/album?artist=\(query(artist))&album=\(query(album))"
        let data = try await patiently { try await self.request(path, timeout: 110) }
        let list = (try JSONSerialization.jsonObject(with: data) as? [[String: Any]]) ?? []
        return list.enumerated().map { AlbumCopy(id: $0.offset, raw: $0.element) }
    }

    func download(_ copy: AlbumCopy, artist: String, album: String, year: String?) async throws -> String {
        var body: [String: Any] = ["username": copy.username, "files": copy.files, "artist": artist, "album": album]
        if let year { body["year"] = year }
        let data = try await request("/api/download/album", method: "POST", json: body, timeout: 20)
        let answer = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
        let n = (answer["enqueued"] as? NSNumber)?.intValue ?? 0
        let skipped = (answer["skipped"] as? [Any])?.count ?? 0
        if n == 0 { return L("Already in the library") }
        return L("Downloading {0} tracks from {1}", n, copy.username) + (skipped > 0 ? L(" ({0} already here)", skipped) : "")
    }

    private func pathPart(_ s: String) -> String {
        s.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed.subtracting(CharacterSet(charactersIn: "/?#"))) ?? s
    }

    func downloadQueue() async throws -> [DownloadItem] {
        try await get("/api/queue", as: [DownloadItem].self, timeout: 10)
    }

    /// V8: listens made on the phone. Answers the ids the server now has.
    func syncPlays(_ plays: [[String: Any]]) async throws -> [String] {
        struct Answer: Decodable { let accepted: [String] }
        let data = try await request("/api/sync", method: "POST", json: ["plays": plays], timeout: 30)
        return try JSONDecoder().decode(Answer.self, from: data).accepted
    }

    // MARK: Hum a song

    struct HumAnswer: Decodable {
        struct Found: Decodable { let id: Int; let fit: Double? }
        let id: String
        let heard: Double
        let tracks: [Found]
    }

    /// A recording of someone humming: the library tracks with that tune.
    func hum(_ recording: Data) async throws -> HumAnswer {
        var req = URLRequest(url: try url("/api/hum"), timeoutInterval: 60)
        req.httpMethod = "POST"
        req.setValue("audio/mp4", forHTTPHeaderField: "Content-Type")
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        req.setValue(I18n.shared.lang, forHTTPHeaderField: "X-Grail-Lang")
        req.httpBody = recording
        let (data, response) = try await session.data(for: req)
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        if code == 401 { throw APIError.notSignedIn }
        guard (200..<300).contains(code) else { throw APIError.http(code, String(data: data, encoding: .utf8)) }
        return try JSONDecoder().decode(HumAnswer.self, from: data)
    }

    /// The track taken from a hum's answer: the server learns from it.
    func humPicked(_ queryID: String, trackID: Int) async throws {
        try await request("/api/hum/\(queryID)/picked", method: "POST", json: ["track_id": trackID])
    }

    // MARK: Files

    func streamURL(_ id: Int) throws -> URL {
        // A track still downloading (Track.isComing) streams as it comes.
        try url(id < 0 ? "/api/queue/\(-id)/listen" : "/api/stream/\(id)")
    }

    func coverURL(_ track: Track) -> URL? {
        try? url(track.coverPath ?? "/api/cover/\(track.id)")
    }

    func cookies(for url: URL) -> [HTTPCookie] {
        HTTPCookieStorage.shared.cookies(for: url) ?? []
    }
}
