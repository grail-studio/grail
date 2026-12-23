import SwiftUI

/// Lyrics for the playing track, in place of the cover on the Now Playing
/// screen. Synced lyrics follow the song; tap a line to jump there.
struct LyricsPanel: View {
    let track: Track

    @EnvironmentObject private var lyrics: LyricsStore
    @EnvironmentObject private var connectivity: Connectivity

    /// "Tap to sync": the next tapped line is the one being sung right now.
    @State private var syncMode = false

    var body: some View {
        let entry = lyrics.cached(track.id)
        VStack(spacing: 8) {
            if let entry, entry.hasText {
                if entry.synced {
                    SyncedLyrics(track: track, lyrics: entry, syncMode: $syncMode)
                    OffsetBar(track: track, lyrics: entry, syncMode: $syncMode)
                } else {
                    ScrollView {
                        Text(entry.lines.map(\.text).joined(separator: "\n"))
                            .font(.title3.weight(.medium))
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.vertical, 12)
                    }
                    Text(L("Not synced to the music"))
                        .font(.caption).foregroundStyle(.secondary)
                }
            } else if lyrics.isLoading(track.id) || entry?.status == "searching" {
                note {
                    ProgressView()
                    Text(L("Looking for lyrics…")).foregroundStyle(.secondary)
                }
            } else if entry?.status == "instrumental" {
                note {
                    Image(systemName: "music.note").font(.largeTitle).foregroundStyle(.secondary)
                    Text(L("Instrumental")).foregroundStyle(.secondary)
                }
            } else if entry == nil && !connectivity.isOnline {
                note {
                    Text(L("Lyrics aren't saved for this track")).foregroundStyle(.secondary)
                    Text(L("They're kept for tracks saved on the phone."))
                        .font(.footnote).foregroundStyle(.secondary)
                }
            } else {
                note {
                    Text(L("No lyrics found")).foregroundStyle(.secondary)
                    if connectivity.isOnline {
                        Button(L("Search again")) { Task { await lyrics.refresh(track.id) } }
                            .buttonStyle(.bordered)
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task(id: track.id) {
            syncMode = false
            await lyrics.load(track.id)
        }
    }

    private func note<Content: View>(@ViewBuilder _ content: () -> Content) -> some View {
        VStack(spacing: 10, content: content)
            .multilineTextAlignment(.center)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

private struct SyncedLyrics: View {
    let track: Track
    let lyrics: Lyrics
    @Binding var syncMode: Bool

    @EnvironmentObject private var clock: PlaybackClock
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var store: LyricsStore

    var body: some View {
        let current = lyrics.currentLine(at: clock.position)
        ScrollViewReader { proxy in
            ScrollView(showsIndicators: false) {
                VStack(alignment: .leading, spacing: 14) {
                    ForEach(Array(lyrics.lines.enumerated()), id: \.offset) { i, line in
                        Text(line.text.isEmpty ? "♪" : line.text)
                            .font(.title3.weight(.semibold))
                            .foregroundStyle(i == current ? AnyShapeStyle(.primary) : AnyShapeStyle(.secondary.opacity(0.55)))
                            .scaleEffect(i == current ? 1.0 : 0.97, anchor: .leading)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .contentShape(Rectangle())
                            .onTapGesture { tapped(line) }
                            .id(i)
                    }
                }
                .padding(.vertical, 120)
                .animation(.easeOut(duration: 0.25), value: current)
            }
            .mask(
                LinearGradient(stops: [.init(color: .clear, location: 0),
                                       .init(color: .black, location: 0.12),
                                       .init(color: .black, location: 0.88),
                                       .init(color: .clear, location: 1)],
                               startPoint: .top, endPoint: .bottom)
            )
            .onAppear { if let current { proxy.scrollTo(current, anchor: .center) } }
            .onChange(of: current) { _, line in
                guard let line else { return }
                withAnimation(.easeInOut(duration: 0.35)) { proxy.scrollTo(line, anchor: .center) }
            }
        }
    }

    private func tapped(_ line: Lyrics.Line) {
        guard let t = line.t else { return }
        if syncMode {
            // This line is being sung now: shift every line by the difference
            // (50 ms steps, the same as the web player).
            let ms = Int(((clock.position - t) * 20).rounded()) * 50
            store.setOffset(track.id, ms: ms)
            syncMode = false
        } else {
            player.seek(to: max(0, t + lyrics.offsetSeconds))
        }
    }
}

/// The shared nudge: earlier / later in quarter seconds, or tap-to-sync.
private struct OffsetBar: View {
    let track: Track
    let lyrics: Lyrics
    @Binding var syncMode: Bool

    @EnvironmentObject private var store: LyricsStore

    var body: some View {
        HStack(spacing: 14) {
            Button { store.setOffset(track.id, ms: lyrics.userOffsetMs - 250) } label: {
                Image(systemName: "gobackward")
            }
            .accessibilityLabel(L("Lyrics earlier"))
            Text(label)
                .font(.caption.monospacedDigit())
                .foregroundStyle(.secondary)
                .frame(minWidth: 56)
            Button { store.setOffset(track.id, ms: lyrics.userOffsetMs + 250) } label: {
                Image(systemName: "goforward")
            }
            .accessibilityLabel(L("Lyrics later"))
            Spacer()
            Button(syncMode ? L("Tap the line being sung") : L("Tap to sync")) { syncMode.toggle() }
                .font(.caption.weight(.medium))
                .foregroundStyle(syncMode ? AnyShapeStyle(.tint) : AnyShapeStyle(.secondary))
        }
        .font(.body)
        .foregroundStyle(.secondary)
    }

    private var label: String {
        let ms = lyrics.userOffsetMs
        if ms == 0 { return L("In sync") }
        return (ms > 0 ? "+" : "−") + String(format: "%.2fs", Double(abs(ms)) / 1000)
    }
}
