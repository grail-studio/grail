import ActivityKit
import AppIntents

/// The speaker's card on the lock screen, in Notification Center and in the
/// Dynamic Island. In both targets: the app fills it in, GrailCard draws it.
struct SpeakerCardAttributes: ActivityAttributes {
    struct ContentState: Codable, Hashable {
        var speaker: String
        var track: String
        var volume: Double
        var playing: Bool?
        /// iOS shows no player of ours now (headphones, a Bluetooth speaker or
        /// AirPlay on the phone, or a long pause): the card has the track and
        /// the keys itself. Otherwise it is just the volume under the player.
        var alone: Bool?
    }
}

/// What the card's buttons do. iOS runs them inside the app (and wakes it for
/// that), so the app puts its part here; in GrailCard it stays empty.
enum SpeakerCardButtons {
    @MainActor static var turn: ((Double) async -> Void)?
    /// "pause", "resume" or "next".
    @MainActor static var press: ((String) async -> Void)?
}

/// Pause, play and next on the card.
struct PressSpeakerIntent: LiveActivityIntent {
    static let title: LocalizedStringResource = "Speaker playback"
    static let isDiscoverable = false

    @Parameter(title: "Key") var key: String

    init() {}

    init(key: String) {
        self.key = key
    }

    @MainActor
    func perform() async throws -> some IntentResult {
        await SpeakerCardButtons.press?(key)
        return .result()
    }
}

/// − and + on the card.
struct TurnSpeakerIntent: LiveActivityIntent {
    static let title: LocalizedStringResource = "Speaker volume"
    static let isDiscoverable = false

    @Parameter(title: "Step") var step: Double

    init() {}

    init(step: Double) {
        self.step = step
    }

    @MainActor
    func perform() async throws -> some IntentResult {
        await SpeakerCardButtons.turn?(step)
        return .result()
    }
}
