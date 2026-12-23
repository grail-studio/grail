import Foundation

/// What the radio plays from.
enum RadioSource: String, CaseIterable, Identifiable, Codable {
    case library, liked, saved

    var id: Self { self }

    var title: String {
        switch self {
        case .library: return L("Whole library")
        case .liked: return L("Liked")
        case .saved: return L("On this phone")
        }
    }

    /// The server's name for it (database.RADIO_SOURCES). "On this phone"
    /// means nothing to a speaker: it plays from the whole library.
    var serverSource: String { self == .liked ? "liked" : "library" }
}

/// The phone's own radio, the same idea as the server's (player/state.py,
/// _maybe_radio_fill): a shuffle bag over "when was it last heard". Every
/// track plays once per round before any comes back; never-heard and newly
/// added tracks come first; the same artist isn't played twice in a row.
///
/// Works offline (from what's saved); "last heard" is the phone's listens
/// merged with the server's, so the phone and the web don't repeat each other.
@MainActor
final class RadioPicker {
    static let lookahead = 5
    private static let artistWindow = 12

    private struct State: Codable {
        var heard: [Int: Date] = [:]
        var rounds: [String: Date] = [:]
    }

    private var state: State
    nonisolated private static let file = "radio.json"

    init() {
        state = Storage.readJSON(Self.file, as: State.self) ?? State()
    }

    func noteHeard(_ id: Int, at date: Date = Date()) {
        if date > (state.heard[id] ?? .distantPast) { state.heard[id] = date }
        save()
    }

    /// The server's "last heard" (/api/player/played); the later time wins.
    func merge(server: [String: Double]) {
        for (k, v) in server {
            guard let id = Int(k) else { continue }
            let d = Date(timeIntervalSince1970: v)
            if d > (state.heard[id] ?? .distantPast) { state.heard[id] = d }
        }
        save()
    }

    /// Up to `count` tracks to line up after `recent` (the queue so far),
    /// drawn from `pool`.
    func pick(_ count: Int, from pool: [Track], source: RadioSource, after recent: [Track]) -> [Track] {
        guard !pool.isEmpty, count > 0 else { return [] }
        let key = source.rawValue
        var roundStart = state.rounds[key] ?? .distantPast
        var taken = Set(recent.suffix(50).map(\.id))
        var recentArtists = recent.suffix(Self.artistWindow).map { $0.artist.lowercased() }
        var picked: [Track] = []
        var newRound = false

        while picked.count < count {
            var left = pool.filter { (state.heard[$0.id] ?? .distantPast) <= roundStart && !taken.contains($0.id) }
            if left.isEmpty {
                // The whole set has had its turn: a new round, but not with
                // what was just played.
                if newRound { break }
                newRound = true
                roundStart = Date()
                state.rounds[key] = roundStart
                let byHeard = pool.filter { !taken.contains($0.id) }
                    .sorted { (state.heard[$0.id] ?? .distantPast) < (state.heard[$1.id] ?? .distantPast) }
                let holdBack = min(byHeard.count / 3, Self.artistWindow)
                left = Array(byHeard.dropLast(holdBack))
                if left.isEmpty { break }
            }
            // Avoid an artist heard in the last few tracks, if anything else is left.
            let fresh = left.filter { !recentArtists.contains($0.artist.lowercased()) }
            let candidates = fresh.isEmpty ? left : fresh
            guard let choice = weightedPick(candidates) else { break }
            picked.append(choice)
            taken.insert(choice.id)
            recentArtists.append(choice.artist.lowercased())
            if recentArtists.count > Self.artistWindow { recentArtists.removeFirst() }
        }
        save()
        return picked
    }

    /// Never-heard tracks are likelier; among the rest, the longer ago the likelier.
    private func weightedPick(_ tracks: [Track]) -> Track? {
        let now = Date()
        let weights = tracks.map { t -> Double in
            guard let h = state.heard[t.id] else { return 4 }
            let days = now.timeIntervalSince(h) / 86_400
            return 1 + min(days, 60) / 20
        }
        let total = weights.reduce(0, +)
        guard total > 0 else { return tracks.randomElement() }
        var r = Double.random(in: 0..<total)
        for (t, w) in zip(tracks, weights) {
            r -= w
            if r < 0 { return t }
        }
        return tracks.last
    }

    private func save() {
        let snapshot = state
        DispatchQueue.global(qos: .utility).async { Storage.writeJSON(snapshot, Self.file) }
    }
}
