import SwiftUI

// MARK: Tracks still downloading, at the top of Tracks

/// What downloads now, with how far it got, and Play as soon as the rest
/// will arrive before the music gets there (server downloader/live.py).
struct ComingSection: View {
    @EnvironmentObject private var getter: GetStore

    var body: some View {
        let coming = getter.queue.filter { $0.status == "downloading" }
        if !coming.isEmpty {
            PageSection(title: L("Downloading now"),
                        subtitle: L("Play one as soon as it says so: the rest comes before the music gets there")) {
                ForEach(coming) { ComingRow(item: $0) }
            }
        }
    }
}

private struct ComingRow: View {
    let item: DownloadItem
    @EnvironmentObject private var player: LocalPlayer

    var body: some View {
        let ready = item.listen?.ready == true
        let playing = player.current?.id == -item.id
        HStack(spacing: 12) {
            ZStack {
                RoundedRectangle(cornerRadius: 6).fill(Color.grailWindow)
                Image(systemName: "arrow.down").font(.title3.weight(.semibold)).foregroundStyle(Color.grailInk)
            }
            .frame(width: 48, height: 48)
            .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(Color.grailInk, lineWidth: 1.5))
            .background(RoundedRectangle(cornerRadius: 6).fill(Color.grailInk).offset(x: 2, y: 2))

            VStack(alignment: .leading, spacing: 3) {
                Text(item.title ?? item.wantedTitle ?? "").font(.body.weight(.semibold)).lineLimit(1)
                    .foregroundStyle(playing ? Color.grailPink : Color.grailText)
                Text(item.artist ?? item.wantedArtist ?? "").font(.subheadline).foregroundStyle(.secondary).lineLimit(1)
                GeometryReader { g in
                    ZStack(alignment: .leading) {
                        Capsule().fill(Color.grailInk.opacity(0.15))
                        Capsule().fill(ready ? Color.grailPink : Color.grailInk)
                            .frame(width: g.size.width * CGFloat(min(max(item.progress ?? 0, 0), 100) / 100))
                    }
                }
                .frame(height: 4)
                Text(status).font(.caption).foregroundStyle(.secondary)
            }
            Spacer(minLength: 0)
            if ready {
                Button {
                    if player.remote != nil {
                        player.message = L("Listening while it downloads plays on this phone only")
                    } else {
                        player.play([Track(coming: item)], startAt: 0)
                    }
                } label: {
                    Image(systemName: playing ? "speaker.wave.2.fill" : "play.fill").grailChip(active: true)
                }
                .buttonStyle(.plain)
                .accessibilityLabel(L("Play"))
            }
        }
        .listRowSeparator(.hidden)
    }

    private var status: String {
        if let l = item.listen {
            if l.ready { return L("Ready to play") }
            if let w = l.wait {
                return w >= 90 ? L("Playable in about {0} min", (w + 30) / 60) : L("Playable in about {0} s", w)
            }
        }
        return (item.progress ?? 0) > 0 ? L("Measuring the speed…") : L("Waiting for the peer")
    }
}
