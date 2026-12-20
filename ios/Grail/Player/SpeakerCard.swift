import ActivityKit
import Foundation
import UIKit

/// Keeps the speaker's card (Shared/SpeakerCardShared.swift) up to date while the
/// phone is a speaker's remote. The card has its own volume keys, so the
/// phone's volume buttons can stay the phone's.
@MainActor
final class SpeakerCard {
    /// Settings → "Speaker card". Off for now: the card came up twice and
    /// lagged behind the speaker; a card left from before is taken away.
    static let settingKey = "remote.card"
    static var enabled: Bool { false }

    private var activity: Activity<SpeakerCardAttributes>?
    private var shown: SpeakerCardAttributes.ContentState?
    private var shownEnds: Date?
    private var sending: Task<Void, Never>?
    /// Swiped away: not again until the next time a speaker is picked.
    private var dismissed = false

    /// `ends`: when the track will be over, as far as we know now; the card
    /// stops naming it then, should this app be asleep. Paused: when iOS has
    /// probably put its player away, and the card needs a play key.
    func show(_ state: SpeakerCardAttributes.ContentState, ends: Date?) {
        guard Self.enabled else {
            end()
            return
        }
        // A card from before the app was restarted goes on as ours.
        if activity == nil { activity = Activity<SpeakerCardAttributes>.activities.first { $0.activityState == .active } }
        if let state = activity?.activityState, state != .active {
            if state == .dismissed { dismissed = true }
            activity = nil          // .ended: iOS ends a card after 8 hours
            shown = nil
        }
        let content = ActivityContent(state: state, staleDate: ends)
        if let activity {
            let moved = abs((ends ?? .distantPast).timeIntervalSince(shownEnds ?? .distantPast)) > 3
            guard state != shown || moved else { return }
            shown = state
            shownEnds = ends
            // One after another: two quick changes must not arrive swapped.
            let before = sending
            sending = Task {
                await before?.value
                await activity.update(content)
            }
        } else if !dismissed, UIApplication.shared.applicationState == .active {
            // iOS lets a card start only from an app on the screen.
            activity = try? Activity.request(attributes: SpeakerCardAttributes(), content: content)
            shown = activity == nil ? nil : state
            shownEnds = ends
        }
    }

    /// No speaker any more; also clears a card a closed app left behind.
    func end() {
        activity = nil
        shown = nil
        dismissed = false
        for old in Activity<SpeakerCardAttributes>.activities {
            Task { await old.end(nil, dismissalPolicy: .immediate) }
        }
    }

    /// A key on the card when this app has just been woken and follows no
    /// speaker yet: straight to the server.
    static func turnOnServer(_ step: Double) async {
        guard let now = try? await APIClient.shared.playerState() else { return }
        await onServer("volume", ["level": min(max(now.volume + step, 0), 1)])
    }

    static func onServer(_ cmd: String, _ args: [String: Any] = [:]) async {
        let api = APIClient.shared
        guard let now = try? await api.playerState(), now.activeDeviceID != nil,
              let snap = try? await api.playerCommand(cmd, args) else { return }
        for card in Activity<SpeakerCardAttributes>.activities {
            var state = card.content.state
            state.volume = snap.volume
            state.playing = snap.status == "playing"
            state.alone = true
            if snap.queue.indices.contains(snap.currentIdx) {
                let t = snap.queue[snap.currentIdx]
                state.track = "\(t.displayTitle) · \(t.artist)"
            }
            await card.update(ActivityContent(state: state, staleDate: nil))
        }
    }
}
