import ActivityKit
import AppIntents
import SwiftUI
import WidgetKit

@main
struct GrailCardBundle: WidgetBundle {
    var body: some Widget { SpeakerCardWidget() }
}

private let cream = Color(red: 253 / 255, green: 246 / 255, blue: 227 / 255)
private let ink = Color(red: 0 / 255, green: 67 / 255, blue: 94 / 255)
private let pink = Color(red: 228 / 255, green: 106 / 255, blue: 135 / 255)

struct SpeakerCardWidget: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: SpeakerCardAttributes.self) { context in
            VStack(spacing: 10) {
                // The track and its buttons are in iOS's own player right above;
                // without it they are here.
                if context.state.alone == true || (context.state.playing == false && context.isStale) {
                    Track(state: context.state, stale: context.isStale && context.state.playing == true)
                        .padding(.top, 4)
                }
                HStack(spacing: 10) {
                    Image(systemName: "hifispeaker.fill").foregroundStyle(pink)
                    Level(state: context.state, button: ink, label: cream)
                    Text(percent(context.state.volume))
                        .font(.footnote).monospacedDigit()
                        .frame(width: 40, alignment: .trailing)
                }
            }
            .foregroundStyle(ink)
            .padding(.horizontal, 14)
            .padding(.vertical, 8)
            .activityBackgroundTint(cream)
            .activitySystemActionForegroundColor(ink)
        } dynamicIsland: { context in
            DynamicIsland {
                DynamicIslandExpandedRegion(.center) { Names(state: context.state) }
                DynamicIslandExpandedRegion(.bottom) {
                    Level(state: context.state, button: pink, label: .white)
                }
            } compactLeading: {
                Image(systemName: "hifispeaker.fill").foregroundStyle(pink)
            } compactTrailing: {
                Text(percent(context.state.volume)).font(.caption2).monospacedDigit()
            } minimal: {
                Image(systemName: "hifispeaker.fill").foregroundStyle(pink)
            }
        }
    }
}

private func percent(_ level: Double) -> String { "\(Int((level * 100).rounded()))%" }

private struct Names: View {
    let state: SpeakerCardAttributes.ContentState

    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: "hifispeaker.fill").foregroundStyle(pink)
            VStack(alignment: .leading, spacing: 1) {
                Text(state.speaker).font(.subheadline.bold())
                Text(state.track).font(.caption).opacity(0.75)
            }
            .lineLimit(1)
            Spacer(minLength: 8)
            Text(percent(state.volume)).font(.subheadline).monospacedDigit()
        }
    }
}

private struct Track: View {
    let state: SpeakerCardAttributes.ContentState
    /// The app sleeps and the track must have changed since.
    let stale: Bool

    var body: some View {
        HStack(spacing: 18) {
            VStack(alignment: .leading, spacing: 1) {
                Text(stale ? state.speaker : state.track).font(.subheadline.bold())
                if !stale { Text(state.speaker).font(.caption).opacity(0.75) }
            }
            .lineLimit(1)
            Spacer(minLength: 4)
            if state.playing == true {
                key("pause.fill", "pause", says: "Pause")
            } else {
                key("play.fill", "resume", says: "Play")
            }
            key("forward.fill", "next", says: "Next track")
        }
    }

    private func key(_ icon: String, _ name: String, says: String) -> some View {
        Button(intent: PressSpeakerIntent(key: name)) {
            Image(systemName: icon).font(.title2).frame(width: 40, height: 36).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(says)
    }
}

private struct Level: View {
    let state: SpeakerCardAttributes.ContentState
    let button: Color
    let label: Color

    var body: some View {
        HStack(spacing: 12) {
            key("minus", step: -0.05, says: "Speaker quieter")
            ProgressView(value: min(max(state.volume, 0), 1)).tint(pink)
            key("plus", step: 0.05, says: "Speaker louder")
        }
    }

    private func key(_ icon: String, step: Double, says: String) -> some View {
        Button(intent: TurnSpeakerIntent(step: step)) {
            Image(systemName: icon)
                .font(.headline)
                .foregroundStyle(label)
                .frame(width: 48, height: 34)
                .background(button, in: Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(says)
    }
}
