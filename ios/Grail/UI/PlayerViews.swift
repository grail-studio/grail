import SwiftUI

struct NowPlayingView: View {
    @EnvironmentObject private var router: Router
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var connectivity: Connectivity
    @Environment(\.dismiss) private var dismiss

    private enum Panel { case cover, lyrics, queue }
    @State private var panel: Panel = .cover

    var body: some View {
        VStack(spacing: 20) {
            Capsule().fill(.secondary.opacity(0.4)).frame(width: 40, height: 5).padding(.top, 8)

            if panel == .queue {
                QueueList()
            } else if panel == .lyrics, let track = player.current {
                LyricsPanel(track: track)
            } else {
                // The cover on a cassette case; the cassette slides out and turns while playing.
                CassetteDeck()
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }

            if let track = player.current {
                HStack(alignment: .center) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(track.displayTitle).font(.title3.bold()).lineLimit(1)
                        // Tap to open the artist / album (the sheet closes itself).
                        NowPlayingArtists(track: track)
                        Button { router.go(.album(track.albumKey)) } label: {
                            Text(track.album).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                        }
                        .buttonStyle(.plain)
                    }
                    Spacer()
                    Button { router.go(.trackInfo(track.id)) } label: {
                        Image(systemName: "info.circle").font(.title2).foregroundStyle(.secondary)
                    }
                    .accessibilityLabel(L("Track info"))
                    .padding(.trailing, 14)
                    if connectivity.isOnline {
                        // What in the library is like this track.
                        Button { router.go(.similar(track.id)) } label: {
                            Image(systemName: "sparkles").font(.title2).foregroundStyle(.secondary)
                        }
                        .accessibilityLabel(L("Similar tracks"))
                        .padding(.trailing, 14)
                        Button {
                            Task { await library.toggleLike(track) }
                        } label: {
                            Image(systemName: library.isLiked(track.id) ? "heart.fill" : "heart")
                                .font(.title2)
                                .foregroundStyle(library.isLiked(track.id) ? AnyShapeStyle(.pink) : AnyShapeStyle(.secondary))
                        }
                    }
                }
            }

            Scrubber()

            if let remote = player.remote {
                Label(player.jamHostID != nil ? L("In {0}", remote.speakerName) : L("Playing on {0}", remote.speakerName),
                      systemImage: player.jamHostID != nil ? "person.2.fill" : "hifispeaker.fill")
                    .font(.footnote.weight(.medium))
                    .foregroundStyle(.tint)
            }

            // Shuffle and repeat flank the transport, as in most players.
            HStack(spacing: 0) {
                ShuffleButton()
                Spacer()
                Button { player.previous() } label: { Image(systemName: "backward.fill").font(.title) }
                    .foregroundStyle(.primary)
                Spacer()
                Button { player.toggle() } label: {
                    Image(systemName: player.isPlaying ? "pause.circle.fill" : "play.circle.fill")
                        .font(.system(size: 64))
                }
                .foregroundStyle(.primary)
                Spacer()
                Button { player.next() } label: { Image(systemName: "forward.fill").font(.title) }
                    .foregroundStyle(.primary)
                Spacer()
                // A speaker has no repeat: keep the space so the row stays centred.
                RepeatButton()
                    .opacity(player.remote == nil ? 1 : 0)
                    .disabled(player.remote != nil)
            }

            if let remote = player.remote {
                RemoteVolume(session: remote)
            }

            HStack(spacing: 20) {
                // AirPlay / Bluetooth is for the phone's own sound.
                if player.remote == nil {
                    RoutePicker().frame(width: 36, height: 36)
                }
                OutputButton()
                JamButton()
                RadioMenu(plain: true)
                Spacer()
                panelButton(.lyrics, icon: "quote.bubble")
                    .padding(.trailing, 20)
                panelButton(.queue, icon: "list.bullet")
            }
            .padding(.bottom, 8)
        }
        .padding(.horizontal, 24)
        .presentationDragIndicator(.hidden)
        .presentationBackground { PaperBackground() }
        // The app's banner sits under this sheet: show "Shuffle on" etc. here too.
        .overlay(alignment: .top) { MessageBanner() }
        .onChange(of: router.navigations) { _, _ in dismiss() }
    }

    private func panelButton(_ which: Panel, icon: String) -> some View {
        Button {
            withAnimation { panel = panel == which ? .cover : which }
        } label: {
            Image(systemName: icon)
                .font(.title3)
                .foregroundStyle(panel == which ? AnyShapeStyle(.tint) : AnyShapeStyle(.secondary))
        }
    }
}

private struct Scrubber: View {
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var clock: PlaybackClock
    @State private var dragging: Double?

    var body: some View {
        let upper = max(clock.duration, 1)
        VStack(spacing: 4) {
            Slider(
                value: Binding(get: { min(dragging ?? clock.position, upper) },
                               set: { dragging = $0 }),
                in: 0...upper,
                onEditingChanged: { editing in
                    if !editing, let target = dragging {
                        player.seek(to: target)
                        dragging = nil
                    }
                }
            )
            HStack {
                Text(formatTime(dragging ?? clock.position))
                Spacer()
                Text("-" + formatTime(max(0, clock.duration - (dragging ?? clock.position))))
            }
            .font(.caption.monospacedDigit())
            .foregroundStyle(.secondary)
        }
    }
}

private struct QueueList: View {
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var jam: JamStore

    /// "Artist · added by Ann", while several people share the queue.
    private func line(_ track: Track) -> String {
        guard player.jamHostID != nil || jam.hosting, let who = player.addedBy[track.id] else { return track.artist }
        return L("{0} · added by {1}", track.artist, who)
    }

    private struct Keyed { let key: String; let offset: Int; let track: Track }

    private func keyed(_ tracks: some Collection<Track>) -> [Keyed] {
        var seen: [Int: Int] = [:]
        return tracks.enumerated().map { i, t in
            let n = seen[t.id, default: 0]
            seen[t.id] = n + 1
            return Keyed(key: "\(t.id)#\(n)", offset: i, track: t)
        }
    }

    var body: some View {
        let rows = keyed(player.upNext)
        let mine = rows.filter { !player.isRadioPick($0.track) }
        let radio = rows.filter { player.isRadioPick($0.track) }
        List {
            Group {
                // A row, not a Section: a plain list's header sticks over the rows behind it.
                HStack {
                    Text(L("Next in queue")).font(.headline)
                    Spacer()
                    if !mine.isEmpty {
                        Button(L("Clear"), role: .destructive) { player.clearUpNext() }
                            .buttonStyle(.borderless)
                    }
                }
                .listRowSeparator(.hidden)
                if mine.isEmpty {
                    Text(L("Nothing queued")).foregroundStyle(.secondary)
                }
                // Each row is known by its track (and which copy of it), not by its
                // place: keyed by place, a row being dragged didn't move on screen
                // (only the order changed once it was let go).
                ForEach(mine, id: \.key) { row in queueRow(row) }
                    // Hold a row and drag it to change the order.
                    .onMove { from, to in move(mine, from, to) }
                if !radio.isEmpty {
                    HStack(spacing: 6) {
                        Image(systemName: "dot.radiowaves.left.and.right")
                        Text(L("Next from the radio")).font(.headline)
                    }
                    .padding(.top, 10)
                    .listRowSeparator(.hidden)
                    ForEach(radio, id: \.key) { row in queueRow(row) }
                        .onMove { from, to in move(radio, from, to) }
                }
            }
            // Rows sit on the cream page, not on white.
            .listRowBackground(Color.clear)
        }
        .listStyle(.plain)
    }

    private func queueRow(_ row: Keyed) -> some View {
        let track = row.track
        let queueIndex = player.index + 1 + row.offset
        // Not TrackRow: its own swipe actions would clash with "Remove".
        return HStack(spacing: 12) {
            CoverView(track: track, size: 40, corner: 6)
            VStack(alignment: .leading, spacing: 2) {
                Text(track.displayTitle).lineLimit(1)
                Text(line(track)).font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
            Spacer(minLength: 0)
        }
        .opacity(player.canPlay(track) ? 1 : 0.4)
        .contentShape(Rectangle())
        .onTapGesture { player.jump(to: queueIndex) }
        .swipeActions {
            Button(role: .destructive) { player.removeFromQueue(at: queueIndex) } label: {
                Label(L("Remove"), systemImage: "minus.circle")
            }
        }
    }

    /// A drag within one part: its rows' places in the whole queue.
    private func move(_ part: [Keyed], _ from: IndexSet, _ to: Int) {
        guard let f = from.first, f < part.count else { return }
        let base = player.index + 1
        let target = to > f ? part[min(to, part.count) - 1].offset : part[min(to, part.count - 1)].offset
        player.moveInQueue(from: base + part[f].offset, to: base + target)
    }
}

/// The artist line on Now Playing: a tap opens the artist, or a menu of
/// them when the track has several (feat., "A & B", …).
struct NowPlayingArtists: View {
    let track: Track
    @EnvironmentObject private var router: Router
    @EnvironmentObject private var library: LibraryStore

    var body: some View {
        let names = artistNames(credit: track.artist, title: track.title, albumArtist: track.displayAlbumArtist,
                                known: { n in library.albums.contains { $0.artist.caseInsensitiveCompare(n) == .orderedSame } })
        let text = Text(track.artist).foregroundStyle(.secondary).lineLimit(1)
        if names.count <= 1 {
            Button { open(names.first ?? track.displayAlbumArtist) } label: { text }.buttonStyle(.plain)
        } else {
            Menu {
                ForEach(names, id: \.self) { n in Button(n) { open(n) } }
            } label: { text }
            .buttonStyle(.plain)
        }
    }

    private func open(_ name: String) {
        router.go(libraryTracks(library, artist: name).isEmpty ? .artist(name) : .libraryArtist(name))
    }
}

/// A preview playing, on every screen: what it is, how far, stop, Get.
struct PreviewBar: View {
    @EnvironmentObject private var preview: PreviewPlayer
    @EnvironmentObject private var getter: GetStore

    var body: some View {
        if let t = preview.track {
            VStack(spacing: 0) {
                GeometryReader { g in
                    Rectangle().fill(Color.purple)
                        .frame(width: g.size.width * preview.progress, height: 2)
                }
                .frame(height: 2)
                HStack(spacing: 12) {
                    RemoteCover(url: t.coverURL, size: 36)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(t.title).font(.subheadline.weight(.medium)).lineLimit(1)
                        Text(L("Preview · {0}", t.artist)).font(.caption).foregroundStyle(.purple).lineLimit(1)
                    }
                    Spacer(minLength: 8)
                    if preview.loadingID != nil {
                        ProgressView()
                    }
                    Button { getter.get(t) } label: {
                        Image(systemName: "arrow.down.circle").font(.title2)
                    }
                    .accessibilityLabel(L("Get"))
                    Button { preview.stop() } label: {
                        Image(systemName: "stop.circle.fill").font(.title2)
                    }
                    .tint(.purple)
                    .accessibilityLabel(L("Stop preview"))
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 8)
            }
            .grailFloatingCard()
        }
    }
}
