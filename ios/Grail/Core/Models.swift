import Foundation

/// One library track, as /api/beets/songs/all returns it (beets_library._item_to_dict).
/// Decoding is lenient: a missing or oddly typed field falls back to a default
/// instead of failing the whole library sync.
struct Track: Codable, Identifiable, Hashable {
    let id: Int
    var title: String
    var artist: String
    var albumArtist: String
    var album: String
    var year: Int?
    var trackNumber: Int?
    var disc: Int?
    var duration: Double
    var format: String
    var path: String
    var coverPath: String?
    var added: Double?
    /// By an artist from a blocked country: shown with a sign, never played.
    var blocked: Bool = false
    /// Loudness levelling (server loudness.py): dB to add to sound as loud as the rest, and the peak (linear).
    var gainDB: Double? = nil
    var peak: Double? = nil

    enum CodingKeys: String, CodingKey {
        case id, title, artist, album, year, disc, duration, format, path, added, blocked, peak
        case gainDB = "gain_db"
        case albumArtist = "albumartist"
        case trackNumber = "track"
        case coverPath = "cover_url"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(Int.self, forKey: .id)
        title = (try? c.decode(String.self, forKey: .title)) ?? ""
        artist = (try? c.decode(String.self, forKey: .artist)) ?? ""
        albumArtist = (try? c.decode(String.self, forKey: .albumArtist)) ?? ""
        album = (try? c.decode(String.self, forKey: .album)) ?? ""
        // beets stores "unknown" as 0.
        func positive(_ key: CodingKeys) -> Int? {
            guard let v = (try? c.decodeIfPresent(Int.self, forKey: key)) ?? nil, v > 0 else { return nil }
            return v
        }
        year = positive(.year)
        trackNumber = positive(.trackNumber)
        disc = positive(.disc)
        duration = (try? c.decode(Double.self, forKey: .duration)) ?? 0
        format = (try? c.decode(String.self, forKey: .format)) ?? ""
        path = (try? c.decode(String.self, forKey: .path)) ?? ""
        coverPath = (try? c.decodeIfPresent(String.self, forKey: .coverPath)) ?? nil
        added = (try? c.decodeIfPresent(Double.self, forKey: .added)) ?? nil
        blocked = (try? c.decodeIfPresent(Bool.self, forKey: .blocked)) ?? false
        gainDB = (try? c.decodeIfPresent(Double.self, forKey: .gainDB)) ?? nil
        peak = (try? c.decodeIfPresent(Double.self, forKey: .peak)) ?? nil
    }

    /// The player's level for this track: a loud master turned down so tracks
    /// sound alike (never up: the player's volume can't go past 1).
    var levelVolume: Float {
        guard let g = gainDB, UserDefaults.standard.object(forKey: "levelLoudness") as? Bool != false else { return 1 }
        var f = pow(10, g / 20)
        if let p = peak, p > 0 { f = min(f, 1 / p) }
        return Float(max(0.05, min(f, 1)))
    }

    /// A track still downloading, to play as it comes: its id is the
    /// download's, negative (library ids are positive).
    init(coming d: DownloadItem) {
        id = -d.id
        title = d.title ?? d.wantedTitle ?? ""
        artist = d.artist ?? d.wantedArtist ?? ""
        albumArtist = ""
        album = d.album ?? ""
        year = nil; trackNumber = nil; disc = nil
        duration = d.duration ?? 0
        format = (d.format ?? "").uppercased()
        path = ""
        coverPath = nil
        added = nil
    }
    /// Still downloading (see init(coming:)).
    var isComing: Bool { id < 0 }

    var displayTitle: String { title.isEmpty ? (path as NSString).lastPathComponent : title }
    var displayAlbumArtist: String { albumArtist.isEmpty ? artist : albumArtist }
    var albumKey: String { "\(displayAlbumArtist.lowercased())\u{1F}\(album.lowercased())" }

    var fileExtension: String {
        let ext = (path as NSString).pathExtension.lowercased()
        if !ext.isEmpty { return ext }
        switch format.uppercased() {
        case "FLAC": return "flac"
        case "MP3": return "mp3"
        case "AAC", "ALAC": return "m4a"
        case "WAVE": return "wav"
        case "AIFF": return "aiff"
        default: return "bin"
        }
    }

    /// Formats AVFoundation plays. Opus/Ogg, APE and WavPack need the server to
    /// transcode them (protocol v2, V7); until then they're shown but greyed out.
    var isPlayableOnDevice: Bool {
        !blocked && ["FLAC", "MP3", "AAC", "ALAC", "WAVE", "AIFF"].contains(format.uppercased())
    }

    /// Library order: artist, then year/album, then disc/track.
    static func libraryOrder(_ a: Track, _ b: Track) -> Bool {
        let aa = a.displayAlbumArtist.localizedLowercase, ba = b.displayAlbumArtist.localizedLowercase
        if aa != ba { return aa < ba }
        if (a.year ?? 0) != (b.year ?? 0) { return (a.year ?? 0) < (b.year ?? 0) }
        if a.album != b.album { return a.album.localizedLowercase < b.album.localizedLowercase }
        return albumOrder(a, b)
    }

    static func albumOrder(_ a: Track, _ b: Track) -> Bool {
        if (a.disc ?? 0) != (b.disc ?? 0) { return (a.disc ?? 0) < (b.disc ?? 0) }
        if (a.trackNumber ?? 0) != (b.trackNumber ?? 0) { return (a.trackNumber ?? 0) < (b.trackNumber ?? 0) }
        return a.displayTitle.localizedLowercase < b.displayTitle.localizedLowercase
    }
}

struct Album: Identifiable, Hashable {
    let id: String
    let title: String
    let artist: String
    let year: Int?
    let tracks: [Track]
    var cover: Track? { tracks.first }
}

struct User: Codable, Equatable {
    let id: Int
    let username: String
    let isAdmin: Bool

    enum CodingKeys: String, CodingKey {
        case id, username
        case isAdmin = "is_admin"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(Int.self, forKey: .id)
        username = (try? c.decode(String.self, forKey: .username)) ?? ""
        isAdmin = (try? c.decode(Bool.self, forKey: .isAdmin)) ?? false
    }
}

func formatTime(_ seconds: Double) -> String {
    guard seconds.isFinite, seconds >= 0 else { return "0:00" }
    let s = Int(seconds)
    return s >= 3600
        ? String(format: "%d:%02d:%02d", s / 3600, (s % 3600) / 60, s % 60)
        : String(format: "%d:%02d", s / 60, s % 60)
}

/// The server's player state (player/state.py, `_snapshot`).
struct PlayerSnapshot: Decodable {
    var queue: [Track]
    var currentIdx: Int
    var status: String
    var position: Double
    var volume: Double
    var activeDeviceID: String?
    var rev: Int
    var room: String?
    var radioMode: Bool
    var radioSource: String?
    /// Shuffle on for what's queued ahead (the server keeps it).
    var shuffle: Bool
    /// Who put a track in the queue, by track id.
    var addedBy: [Int: String] = [:]
    /// The radio's picks in the queue, by track id.
    var radioIDs: Set<Int> = []

    private struct Signature: Decodable {
        let id: Int
        let by: String?
        let source: String?
        enum CodingKeys: String, CodingKey { case id, by = "_added_by", source = "_qsrc" }
    }

    enum CodingKeys: String, CodingKey {
        case queue, status, position, volume, rev, room, shuffle
        case radioMode = "radio_mode"
        case radioSource = "radio_source"
        case currentIdx = "current_idx"
        case activeDeviceID = "active_device_id"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        queue = (try? c.decode([Track].self, forKey: .queue)) ?? []
        for s in (try? c.decode([Signature].self, forKey: .queue)) ?? [] {
            // The later copy wins: that's the one still to play.
            addedBy[s.id] = s.source == "radio" ? nil : s.by
            if s.source == "radio" { radioIDs.insert(s.id) } else { radioIDs.remove(s.id) }
        }
        currentIdx = (try? c.decode(Int.self, forKey: .currentIdx)) ?? -1
        status = (try? c.decode(String.self, forKey: .status)) ?? "stopped"
        position = (try? c.decode(Double.self, forKey: .position)) ?? 0
        volume = (try? c.decode(Double.self, forKey: .volume)) ?? 1
        activeDeviceID = (try? c.decodeIfPresent(String.self, forKey: .activeDeviceID)) ?? nil
        rev = (try? c.decode(Int.self, forKey: .rev)) ?? 0
        room = (try? c.decodeIfPresent(String.self, forKey: .room)) ?? nil
        radioMode = (try? c.decode(Bool.self, forKey: .radioMode)) ?? false
        radioSource = (try? c.decodeIfPresent(String.self, forKey: .radioSource)) ?? nil
        shuffle = (try? c.decode(Bool.self, forKey: .shuffle)) ?? false
    }
}

/// A speaker this person may use (/api/player/shared).
struct Speaker: Decodable, Identifiable, Hashable {
    let id: String
    let name: String
    let online: Bool
    /// Whose music it is playing right now; nil when idle / its own queue.
    let playingFor: String?
    /// It is the one playing the player that was asked about.
    var here: Bool? = nil
    /// Someone else is listening on it right now: ask before taking it.
    var busyWith: String? = nil

    enum CodingKeys: String, CodingKey {
        case id, name, online, here
        case busyWith = "busy_with"
        case playingFor = "playing_for"
    }
}

// MARK: Discover (Deezer catalog, /api/search/catalog)

struct CatalogTrack: Codable, Identifiable, Hashable {
    let title: String
    let artist: String
    let album: String?
    let albumID: Int?
    let duration: Double?
    let coverURL: String?
    /// Why Discover suggests it ("Like Moderat, Bicep").
    var reason: String?
    var id: String { "\(artist)\u{1F}\(title)\u{1F}\(albumID ?? 0)" }

    enum CodingKeys: String, CodingKey {
        case title, artist, album, duration, reason
        case albumID = "album_id"
        case coverURL = "cover_url"
    }

    /// Its album, to open from the track.
    var catalogAlbum: CatalogAlbum? {
        guard let album, !album.isEmpty else { return nil }
        return CatalogAlbum(name: album, artist: artist, deezerID: albumID, imageURL: coverURL,
                            recordType: nil, trackCount: nil)
    }
}

struct CatalogAlbum: Codable, Identifiable, Hashable {
    let name: String
    var artist: String
    let deezerID: Int?
    let imageURL: String?
    let recordType: String?
    let trackCount: Int?
    var releaseDate: String?
    var year: String?
    var id: String { "\(artist)\u{1F}\(name)\u{1F}\(deezerID ?? 0)" }

    enum CodingKeys: String, CodingKey {
        case name, artist, year
        case deezerID = "deezer_id"
        case imageURL = "image_url"
        case recordType = "record_type"
        case trackCount = "track_count"
        case releaseDate = "release_date"
    }
}

extension CatalogAlbum {
    /// Lenient: the artist page's albums come without "artist" (it is the
    /// page's artist — ArtistPage fills it in); a missing field never fails
    /// the whole page.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.init(name: (try? c.decode(String.self, forKey: .name)) ?? "",
                  artist: (try? c.decode(String.self, forKey: .artist)) ?? "",
                  deezerID: try? c.decodeIfPresent(Int.self, forKey: .deezerID),
                  imageURL: try? c.decodeIfPresent(String.self, forKey: .imageURL),
                  recordType: try? c.decodeIfPresent(String.self, forKey: .recordType),
                  trackCount: try? c.decodeIfPresent(Int.self, forKey: .trackCount),
                  releaseDate: try? c.decodeIfPresent(String.self, forKey: .releaseDate),
                  year: (try? c.decodeIfPresent(String.self, forKey: .year))
                      ?? (try? c.decodeIfPresent(Int.self, forKey: .year)).map(String.init))
    }
}

struct CatalogArtist: Codable, Identifiable, Hashable {
    let name: String
    let imageURL: String?
    let fans: Int?
    var albums: Int?
    var because: [String]?
    var inLibrary: Bool?
    var id: String { name }

    enum CodingKeys: String, CodingKey {
        case name, fans, albums, because
        case imageURL = "image_url"
        case inLibrary = "in_library"
    }
}

/// /api/artist/<name>
struct ArtistPage: Decodable {
    struct Info: Decodable {
        let name: String
        let imageURL: String?
        let fans: Int?
        let bio: String?
        let similar: [CatalogArtist]?
        let tags: [String]?

        enum CodingKeys: String, CodingKey {
            case name, fans, bio, similar, tags
            case imageURL = "image_url"
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            name = (try? c.decode(String.self, forKey: .name)) ?? ""
            imageURL = try? c.decodeIfPresent(String.self, forKey: .imageURL)
            fans = try? c.decodeIfPresent(Int.self, forKey: .fans)
            bio = try? c.decodeIfPresent(String.self, forKey: .bio)
            similar = try? c.decodeIfPresent([CatalogArtist].self, forKey: .similar)
            tags = try? c.decodeIfPresent([String].self, forKey: .tags)
        }
    }
    let info: Info
    let topTracks: [CatalogTrack]
    let topAlbums: [CatalogAlbum]
    /// From a blocked country: nothing of it is shown, only `message`.
    let blocked: Bool
    var message: String?

    enum CodingKeys: String, CodingKey {
        case info, blocked, message
        case topTracks = "top_tracks"
        case topAlbums = "top_albums"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        info = try c.decode(Info.self, forKey: .info)
        blocked = (try? c.decode(Bool.self, forKey: .blocked)) ?? false
        message = try? c.decode(String.self, forKey: .message)
        topTracks = (try? c.decode([CatalogTrack].self, forKey: .topTracks)) ?? []
        let name = info.name
        topAlbums = ((try? c.decode([CatalogAlbum].self, forKey: .topAlbums)) ?? []).map { a in
            var a = a
            if a.artist.isEmpty { a.artist = name }
            return a
        }
    }
}

/// /api/discover/home — the same feed as the web's Discover page.
struct DiscoverFeed: Codable {
    let sections: [FeedSection]
}

struct FeedSection: Codable, Identifiable {
    /// A library track the feed suggests playing again.
    struct LibraryPick: Codable, Hashable {
        let id: Int
        let reason: String?
    }

    let id: String
    let kind: String            // tracks | artists | library
    let title: String
    let subtitle: String?
    var tracks: [CatalogTrack] = []
    var artists: [CatalogArtist] = []
    var library: [LibraryPick] = []

    enum CodingKeys: String, CodingKey { case id, kind, title, subtitle, items }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        kind = (try? c.decode(String.self, forKey: .kind)) ?? "tracks"
        title = (try? c.decode(String.self, forKey: .title)) ?? ""
        subtitle = try? c.decodeIfPresent(String.self, forKey: .subtitle)
        switch kind {
        case "artists": artists = (try? c.decode([CatalogArtist].self, forKey: .items)) ?? []
        case "library": library = (try? c.decode([LibraryPick].self, forKey: .items)) ?? []
        default: tracks = (try? c.decode([CatalogTrack].self, forKey: .items)) ?? []
        }
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(id, forKey: .id)
        try c.encode(kind, forKey: .kind)
        try c.encode(title, forKey: .title)
        try c.encodeIfPresent(subtitle, forKey: .subtitle)
        switch kind {
        case "artists": try c.encode(artists, forKey: .items)
        case "library": try c.encode(library, forKey: .items)
        default: try c.encode(tracks, forKey: .items)
        }
    }

    var isEmpty: Bool { tracks.isEmpty && artists.isEmpty && library.isEmpty }
}

/// /api/discover/releases — new albums by artists in the library.
struct ReleasesPage: Decodable {
    let items: [CatalogAlbum]
}

/// One search hit from /api/search (a Soulseek file or a YouTube video).
/// Kept as the server's raw dictionary: /api/download takes it back as is.
struct SourceResult: Identifiable {
    let id: Int
    let raw: [String: Any]

    private func str(_ k: String) -> String? { raw[k] as? String }
    private func num(_ k: String) -> Double? { (raw[k] as? NSNumber)?.doubleValue }

    var source: String { str("source") ?? "" }
    var title: String { str("title") ?? "" }
    var artist: String { str("artist") ?? "" }
    var format: String { str("format") ?? "" }
    var bitrate: Int? { num("bitrate_kbps").map(Int.init) }
    var sampleRate: Int? { num("sample_rate_hz").map(Int.init) }
    var bitDepth: Int? { num("bit_depth").map(Int.init) }
    var sizeMB: Double? { num("file_size_mb") }
    var duration: Double? { num("duration_seconds") }
    var quality: Int { Int(num("quality_rating") ?? 0) }
    var score: Int { Int(((raw["precise_score"] as? [String: Any])?["total"] as? NSNumber)?.doubleValue ?? 0) }
    var confidence: String? { (raw["precise_score"] as? [String: Any])?["confidence"] as? String }
    var peer: String? { (raw["extra"] as? [String: Any])?["username"] as? String }
    var availability: String? { str("availability") }
    /// YouTube: "Explicit" for the original words, "Censored" for the cut version.
    var wording: String? {
        let extra = raw["extra"] as? [String: Any]
        if (extra?["censored"] as? Bool) == true { return L("Censored") }
        return (extra?["explicit"] as? Bool) == true ? L("Explicit") : nil
    }
    var fileName: String? {
        ((raw["extra"] as? [String: Any])?["remote_path"] as? String)?
            .replacingOccurrences(of: "\\", with: "/").components(separatedBy: "/").last
    }
}

/// One copy of an album on Soulseek (a peer's folder), /api/search/album.
struct AlbumCopy: Identifiable {
    let id: Int
    let raw: [String: Any]

    var username: String { raw["username"] as? String ?? "" }
    var folderName: String { raw["folder_name"] as? String ?? (raw["folder"] as? String ?? "") }
    var trackCount: Int { (raw["track_count"] as? NSNumber)?.intValue ?? files.count }
    var format: String { raw["best_format"] as? String ?? "" }
    var files: [[String: Any]] { raw["files"] as? [[String: Any]] ?? [] }
    var availability: String? { raw["availability"] as? String }
    private var match: [String: Any]? { raw["match"] as? [String: Any] }
    var matched: Int? { (match?["matched"] as? NSNumber)?.intValue }
    var expected: Int? { (match?["expected"] as? NSNumber)?.intValue }
    var missing: [String] { match?["missing"] as? [String] ?? [] }
    var exact: Bool { match?["exact"] as? Bool ?? false }
    var sizeMB: Double {
        files.reduce(0) { $0 + ((($1["file_size_bytes"] ?? $1["size"]) as? NSNumber)?.doubleValue ?? 0) } / 1_048_576
    }
}

struct CatalogAlbumDetail: Decodable {
    struct Entry: Decodable, Hashable {
        let title: String
        let artist: String?
        let duration: Double?
        let rank: Int?
    }
    let name: String
    let artist: String
    let imageURL: String?
    let tracks: [Entry]
    var blocked: Bool? = nil
    var message: String? = nil

    enum CodingKeys: String, CodingKey {
        case name, artist, tracks, blocked, message
        case imageURL = "image_url"
    }
}

/// A playlist by mood, from the library's own sound analysis (/api/moods).
struct MoodPlaylist: Codable, Identifiable, Hashable {
    struct Item: Codable, Hashable { let id: Int }
    let id: String
    let title: String
    let subtitle: String
    let items: [Item]
}

struct CatalogPage<T: Decodable>: Decodable {
    let items: [T]
    let total: Int?
    /// What was searched for is from a blocked country.
    let blocked: Bool?
    /// Some artists' country is still being checked: they are left out, ask
    /// again in a moment (with final on the last ask).
    let checking: Bool?
}

/// A one-tap download (/api/get): the server searches and takes the best result.
struct GetJob: Decodable, Equatable {
    let id: String
    let status: String          // searching | queued | already | not_found | blocked | failed
    let message: String?
    let downloadIDs: [Int]?

    enum CodingKeys: String, CodingKey {
        case id, status, message
        case downloadIDs = "download_ids"
    }

    var isDone: Bool { status != "searching" }
}

/// One entry of the server's download queue (/api/queue).
struct DownloadItem: Decodable, Identifiable, Equatable {
    let id: Int
    let title: String?
    let artist: String?
    let album: String?
    let status: String
    let progress: Double?
    let error: String?
    let format: String?
    let source: String?
    let downloadURL: String?
    /// What was asked for, before the file's own name and tags (newer servers).
    let wantedTitle: String?
    let wantedArtist: String?
    /// The person in Grail who asked for it.
    let addedBy: String?
    /// Waiting in this Soulseek user's upload queue (at this place), not started.
    let waitingOn: String?
    let queuePlace: Int?
    /// The file's quality and size, as the person shares it.
    let sampleRate: Int?
    let bitDepth: Int?
    let bitrate: Int?
    let size: Int?
    /// How the person it comes from is doing (while it is on its way).
    let peer: Peer?
    /// The track's length, as the search found it.
    let duration: Double?
    /// Listening while it comes: ready now, or in about `wait` seconds.
    let listen: Listen?

    struct Listen: Decodable, Equatable {
        let ready: Bool
        let wait: Int?
    }

    struct Peer: Decodable, Equatable {
        let speed: Int?
        let freeSlot: Bool?
        let queueLength: Int?
        enum CodingKeys: String, CodingKey {
            case speed
            case freeSlot = "free_slot"
            case queueLength = "queue_length"
        }
    }

    enum CodingKeys: String, CodingKey {
        case id, title, artist, album, status, format, source, peer, listen
        case duration = "duration_seconds"
        case sampleRate = "sample_rate_hz"
        case bitDepth = "bit_depth"
        case bitrate = "bitrate_kbps"
        case size = "file_size_bytes"
        case addedBy = "added_by"
        case waitingOn = "waiting_on"
        case queuePlace = "queue_place"
        case downloadURL = "download_url"
        case wantedTitle = "wanted_title"
        case wantedArtist = "wanted_artist"
        case progress = "progress_pct"
        case error = "error_message"
    }

    var isSoulseek: Bool { source == "soulseek" }
    /// Who it was asked from on Soulseek.
    var person: String? {
        guard let u = downloadURL, u.hasPrefix("soulseek://") else { return nil }
        return u.dropFirst("soulseek://".count).split(separator: "/").first.map(String.init)
    }

    /// As a catalog track, to search copies of it: the title without the
    /// number a file name puts in front ("13 - Mabe").
    var asTrack: CatalogTrack {
        if let wanted = wantedTitle, !wanted.isEmpty {
            return CatalogTrack(title: wanted, artist: wantedArtist ?? artist ?? "", album: nil,
                                albumID: nil, duration: nil, coverURL: nil)
        }
        let name = (title ?? "").replacingOccurrences(of: #"^\d{1,2}(-\d{1,2})?\s*[-._)]+\s*(?=\D)"#, with: "",
                                                      options: .regularExpression)
        return CatalogTrack(title: name.isEmpty ? (title ?? "") : name, artist: artist ?? "", album: nil,
                            albumID: nil, duration: nil, coverURL: nil)
    }

    var isActive: Bool { ["queued", "downloading", "processing", "importing", "pending"].contains(status) }

    /// "FLAC 24/96", "MP3 320": the format and how fine it is.
    var quality: String? {
        guard let f = format, !f.isEmpty else { return nil }
        if let d = bitDepth, let r = sampleRate, d > 0, r > 0 {
            let khz = Double(r) / 1000
            return "\(f) \(d)/\(khz == khz.rounded() ? String(Int(khz)) : String(format: "%.1f", khz))"
        }
        if let b = bitrate, b > 0 { return "\(f) \(b)" }
        return f
    }
}

/// "412 MB", "1.2 MB/s".
func byteSize(_ n: Int) -> String {
    ByteCountFormatter.string(fromByteCount: Int64(n), countStyle: .file)
}

/// Another of this person's devices (a browser), /api/player/devices.
struct PlayerDevice: Decodable, Identifiable, Hashable {
    let deviceID: String
    let name: String
    let isCastClient: Bool
    let isActive: Bool
    let ageSec: Double?
    /// The speaker's id, when the device is a speaker.
    let sharedID: String?
    var id: String { deviceID }

    enum CodingKeys: String, CodingKey {
        case deviceID = "device_id"
        case name = "device_name"
        case isCastClient = "is_cast_client"
        case isActive = "is_active"
        case ageSec = "age_sec"
        case sharedID = "shared_id"
    }
}

/// /api/library/songs/<id>/info: what the server knows about one track.
struct TrackInfo: Decodable {
    struct Sound: Decodable {
        var energy: Double?
        var brightness: Double?
        var aggressive: Double?
        var happy: Double?
        var sad: Double?
        var relaxed: Double?
        var danceable: Double?
        var styles: [String]?
    }
    var genre: String?
    var label: String?
    var bitRate: Int?
    var samplerate: Int?
    var bitdepth: Int?
    var channels: Int?
    var size: Int64?
    var file: String?
    var qualityVerdict: String?
    var qualityCutoffHz: Int?
    var source: String?
    var downloadedAt: String?
    var addedBy: String?
    var mbTrackid: String?
    var sound: Sound?

    enum CodingKeys: String, CodingKey {
        case genre, label, bitRate, samplerate, bitdepth, channels, size, file, source, sound
        case qualityVerdict = "quality_verdict"
        case qualityCutoffHz = "quality_cutoff_hz"
        case downloadedAt = "downloaded_at"
        case addedBy = "added_by"
        case mbTrackid = "mb_trackid"
    }
}
