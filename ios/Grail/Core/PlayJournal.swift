import Foundation

/// Every track actually listened to on the phone (≥ 30 s or half of it),
/// online or not. Sent to /api/sync (docs/player-protocol.md, V8) whenever
/// the server is reachable, so the radio learns what was heard.
@MainActor
final class PlayJournal {
    static let shared = PlayJournal()

    struct Entry: Codable {
        let id: String          // also the idempotency key (cmd_id) for /api/sync
        let trackID: Int
        let playedAt: Date
        let seconds: Double
        let offline: Bool
    }

    private(set) var entries: [Entry]
    nonisolated private static let file = "plays.json"
    private static let keep = 5000

    private init() {
        entries = Storage.readJSON(Self.file, as: [Entry].self) ?? []
    }

    var unsentCount: Int { entries.count }

    func record(trackID: Int, seconds: Double, offline: Bool) {
        entries.append(Entry(id: UUID().uuidString, trackID: trackID, playedAt: Date(),
                             seconds: seconds.rounded(), offline: offline))
        if entries.count > Self.keep { entries.removeFirst(entries.count - Self.keep) }
        let snapshot = entries
        DispatchQueue.global(qos: .utility).async { Storage.writeJSON(snapshot, Self.file) }
    }

    /// Hand the listens to the server (/api/sync) and forget the ones it has.
    /// Safe to repeat: the server counts each id once.
    @MainActor
    func sync() async {
        guard !syncing else { return }
        syncing = true
        defer { syncing = false }
        while !entries.isEmpty {
            let batch = Array(entries.prefix(500))
            let body: [[String: Any]] = batch.map {
                ["id": $0.id, "track_id": $0.trackID,
                 "played_at": $0.playedAt.timeIntervalSince1970, "seconds": $0.seconds]
            }
            guard let accepted = try? await APIClient.shared.syncPlays(body), !accepted.isEmpty else { return }
            remove(ids: Set(accepted))
        }
    }

    private var syncing = false

    /// Drop what the server confirmed.
    func remove(ids: Set<String>) {
        entries.removeAll { ids.contains($0.id) }
        let snapshot = entries
        DispatchQueue.global(qos: .utility).async { Storage.writeJSON(snapshot, Self.file) }
    }
}
