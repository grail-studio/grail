import Foundation

/// What /api/lyrics/<id> returns (lyrics/service.payload). Line times are
/// already corrected for our file on the server; only the listener's shared
/// nudge (user_offset_ms) is applied here, the same way the web player does.
struct Lyrics: Codable, Equatable {
    struct Word: Codable, Equatable {
        let t: Double
        let w: String
    }

    struct Line: Codable, Equatable {
        let t: Double?
        let text: String
        let words: [Word]?

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            t = (try? c.decodeIfPresent(Double.self, forKey: .t)) ?? nil
            text = (try? c.decode(String.self, forKey: .text)) ?? ""
            words = (try? c.decodeIfPresent([Word].self, forKey: .words)) ?? nil
        }
    }

    /// ready | instrumental | none | searching (and other "nothing" states)
    var status: String
    var synced: Bool
    var lines: [Line]
    var userOffsetMs: Int
    var source: String?
    /// The server shows what it has while it looks for something better.
    var refreshing: Bool

    enum CodingKeys: String, CodingKey {
        case status, synced, lines, source, refreshing
        case userOffsetMs = "user_offset_ms"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        status = (try? c.decode(String.self, forKey: .status)) ?? "none"
        synced = (try? c.decode(Bool.self, forKey: .synced)) ?? false
        lines = (try? c.decode([Line].self, forKey: .lines)) ?? []
        userOffsetMs = ((try? c.decodeIfPresent(Int.self, forKey: .userOffsetMs)) ?? nil) ?? 0
        source = (try? c.decodeIfPresent(String.self, forKey: .source)) ?? nil
        refreshing = ((try? c.decodeIfPresent(Bool.self, forKey: .refreshing)) ?? nil) ?? false
    }

    /// The server is done looking (for now).
    var isFinal: Bool { status != "searching" && !refreshing }

    var hasText: Bool { lines.contains { !$0.text.isEmpty } }

    var offsetSeconds: Double { Double(userOffsetMs) / 1000 }

    /// Lines light up this much early: the eye needs a moment to land on them.
    static let lead: Double = 0.25

    /// Index of the line being sung at `position` (seconds into our file).
    func currentLine(at position: Double) -> Int? {
        guard synced else { return nil }
        let t = position - offsetSeconds + Self.lead
        var found: Int?
        for (i, line) in lines.enumerated() {
            guard let lt = line.t else { continue }
            if lt <= t { found = i } else { break }
        }
        return found
    }
}
