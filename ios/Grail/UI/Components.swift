import AVKit
import SwiftUI

struct CoverView: View {
    let track: Track?
    var size: CGFloat
    var corner: CGFloat? = nil

    /// With the id it is for: a view moved on to another track doesn't show the last one's.
    @State private var loaded: (id: String, image: UIImage)?
    @Environment(\.displayScale) private var scale

    var body: some View {
        let radius = corner ?? size * 0.1
        let px = size * scale
        // Already decoded at this size: no placeholder flash while scrolling.
        let which = track.map { "\($0.id)|\($0.coverPath ?? "")" }
        let mine = loaded.flatMap { $0.id == which ? $0.image : nil }
        let shown = mine ?? track.flatMap { ImageCache.shared.thumbnail(cached: $0, px: px) }
        ZStack {
            RoundedRectangle(cornerRadius: radius).fill(Color.secondary.opacity(0.15))
            if let image = shown {
                Image(uiImage: image).resizable().scaledToFill()
            } else {
                Image(systemName: "music.note")
                    .font(.system(size: size * 0.35))
                    .foregroundStyle(.secondary)
            }
        }
        .frame(width: size, height: size)
        .clipShape(RoundedRectangle(cornerRadius: radius))
        .task(id: which) {
            guard let track, let which else { loaded = nil; return }
            if let img = await ImageCache.shared.thumbnail(track, px: px) { loaded = (which, img) }
        }
    }
}

/// Whether a track is on the phone, on its way, or only on the server.
struct SaveStateIcon: View {
    let track: Track
    @EnvironmentObject private var downloads: DownloadStore
    @ObservedObject private var live = DownloadProgress.shared

    var body: some View {
        if downloads.isSaved(track.id) {
            Image(systemName: "arrow.down.circle.fill").foregroundStyle(.tint)
        } else if let p = live.value[track.id] {
            ProgressView(value: p).progressViewStyle(.circular).controlSize(.mini)
                .frame(width: 16, height: 16)
        } else if downloads.failed.contains(track.id) {
            Image(systemName: "exclamationmark.circle").foregroundStyle(.red)
        } else if !track.isPlayableOnDevice {
            Text(track.format.uppercased()).font(.caption2).foregroundStyle(.secondary)
        }
    }
}

struct TrackRow: View {
    let track: Track
    var showCover = true
    var showNumber = false
    /// The place in the tracklist when the file has no track number.
    var place: Int? = nil
    /// Set inside a playlist: the menu offers "Remove from playlist".
    var playlistID: Int? = nil

    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var downloads: DownloadStore
    @EnvironmentObject private var connectivity: Connectivity

    var body: some View {
        let isCurrent = player.current?.id == track.id
        let playable = player.canPlay(track)
        HStack(spacing: 12) {
            if showCover {
                CoverView(track: track, size: 46)
                    .overlay(RoundedRectangle(cornerRadius: 4.6, style: .continuous)
                        .strokeBorder(Color.grailInk, lineWidth: 1.5))
                    .background(RoundedRectangle(cornerRadius: 4.6, style: .continuous)
                        .fill(Color.grailInk).offset(x: 2, y: 2))
            } else if showNumber {
                Text((track.trackNumber ?? place).map(String.init) ?? "")
                    .font(.grailHand(16))
                    .foregroundStyle(Color.grailPink)
                    .frame(width: 24, alignment: .trailing)
            }
            VStack(alignment: .leading, spacing: 2) {
                Text(track.displayTitle)
                    .font(.grailHand(18))
                    .foregroundStyle(isCurrent ? Color.grailPink : Color.grailText)
                    .lineLimit(1)
                // On an album's page the artist is said once, at the top; here
                // only when a track's differs (a guest, a compilation).
                if track.blocked {
                    Text("\(track.artist) · Тут не слухають ру лайно")
                        .font(.caption)
                        .foregroundStyle(Color.grailPink)
                        .lineLimit(1)
                } else if showCover || track.artist.lowercased() != track.displayAlbumArtist.lowercased() {
                    Text(showCover ? "\(track.artist) · \(track.album)" : track.artist)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
            }
            Spacer(minLength: 4)
            if library.isLiked(track.id) {
                Image(systemName: "heart.fill").font(.caption2).foregroundStyle(.pink)
            }
            SaveStateIcon(track: track).font(.footnote)
            if showNumber && track.duration > 0 {
                Text(formatTime(track.duration)).font(.grailHand(14)).foregroundStyle(.secondary)
            }
        }
        .opacity(playable ? 1 : 0.4)
        .contentShape(Rectangle())
        .contextMenu { TrackMenu(track: track, playlistID: playlistID) }
        // No full swipe: a long swipe only shows the key, it doesn't press it.
        .swipeActions(edge: .trailing, allowsFullSwipe: false) {
            if downloads.isSaved(track.id) {
                Button(role: .destructive) { downloads.remove([track.id]) } label: {
                    Label(L("Remove from phone"), systemImage: "iphone.slash")
                }
            } else if connectivity.isOnline && track.isPlayableOnDevice {
                Button { downloads.save([track]) } label: {
                    Label(L("Save"), systemImage: "arrow.down.circle")
                }
                .tint(.accentColor)
            }
        }
        .swipeActions(edge: .leading) {
            if playable {
                Button { player.playNext(track) } label: {
                    Label(L("Play next"), systemImage: "text.line.first.and.arrowtriangle.forward")
                }
                .tint(.indigo)
            }
        }
    }
}

struct TrackMenu: View {
    let track: Track
    var playlistID: Int? = nil
    @EnvironmentObject private var router: Router
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var playlists: PlaylistStore
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var downloads: DownloadStore
    @EnvironmentObject private var connectivity: Connectivity

    var body: some View {
        if player.canPlay(track) {
            Button { player.playNext(track) } label: { Label(L("Play next"), systemImage: "text.line.first.and.arrowtriangle.forward") }
            Button { player.enqueue([track]) } label: { Label(L("Add to queue"), systemImage: "text.append") }
            if connectivity.isOnline {
                Button { router.go(.similar(track.id)) } label: {
                    Label(L("Similar tracks"), systemImage: "sparkles")
                }
            }
        }
        if downloads.isSaved(track.id) {
            Button(role: .destructive) { downloads.remove([track.id]) } label: { Label(L("Remove from phone"), systemImage: "trash") }
        } else if connectivity.isOnline && track.isPlayableOnDevice {
            Button { downloads.save([track]) } label: { Label(L("Save to phone"), systemImage: "arrow.down.circle") }
        }
        if connectivity.isOnline {
            Button {
                Task { await library.toggleLike(track) }
            } label: {
                library.isLiked(track.id)
                    ? Label(L("Unlike"), systemImage: "heart.slash")
                    : Label(L("Like"), systemImage: "heart")
            }
        }
        AddToPlaylistMenu(tracks: [track])
        Divider()
        Button { router.go(.trackInfo(track.id)) } label: { Label(L("Track info"), systemImage: "info.circle") }
        Button { router.go(.album(track.albumKey)) } label: { Label(L("Go to album"), systemImage: "square.stack") }
        GoToArtists(credit: track.artist, title: track.title, albumArtist: track.displayAlbumArtist)
        if let playlistID, connectivity.isOnline {
            Button(role: .destructive) {
                Task { await playlists.remove(track.id, from: playlistID) }
            } label: {
                Label(L("Remove from playlist"), systemImage: "minus.circle")
            }
        }
    }
}

/// System AirPlay / Bluetooth output picker.
struct RoutePicker: UIViewRepresentable {
    func makeUIView(context: Context) -> AVRoutePickerView {
        let view = AVRoutePickerView()
        view.prioritizesVideoDevices = false
        return view
    }

    func updateUIView(_ uiView: AVRoutePickerView, context: Context) {}
}

/// Radio on/off and what it plays from. On a speaker it drives the server's
/// radio; on the phone, the phone's own (works offline, from saved tracks).
/// A play-mode toggle that reads clearly: off is a plain grey icon; on is a
/// white icon on a solid accent-coloured square (as in most players).
struct ModeIcon: View {
    let systemName: String
    let on: Bool

    var body: some View {
        Image(systemName: systemName)
            .font(.body.weight(.semibold))
            .foregroundStyle(on ? Color.white : Color.secondary)
            .frame(width: 36, height: 32)
            .background {
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(on ? Color.accentColor : Color.clear)
            }
            .animation(.easeOut(duration: 0.15), value: on)
    }
}

/// Everything about the order of what's next, for a long press on shuffle or repeat.
struct PlayOrderMenu: View {
    @EnvironmentObject private var player: LocalPlayer

    var body: some View {
        Button { player.toggleShuffle() } label: {
            Label(player.shuffleOn ? "Shuffle: on" : "Shuffle: off", systemImage: "shuffle")
        }
        if player.shuffleOn {
            Button { player.reshuffle() } label: { Label(L("Shuffle again"), systemImage: "arrow.triangle.2.circlepath") }
        }
        if player.remote == nil {
            Picker(selection: $player.repeatMode) {
                Label(L("Repeat off"), systemImage: "repeat").tag(LocalPlayer.RepeatMode.off)
                Label(L("Repeat queue"), systemImage: "repeat").tag(LocalPlayer.RepeatMode.all)
                Label(L("Repeat track"), systemImage: "repeat.1").tag(LocalPlayer.RepeatMode.one)
            } label: {
                Label(L("Repeat"), systemImage: "repeat")
            }
            .pickerStyle(.inline)
        }
        if !player.upNext.isEmpty {
            Divider()
            Button(role: .destructive) { player.clearUpNext() } label: {
                Label(L("Clear up next"), systemImage: "text.badge.xmark")
            }
        }
    }
}

/// Shuffle what's next. Long press: shuffle, repeat, clear.
struct ShuffleButton: View {
    @EnvironmentObject private var player: LocalPlayer

    var body: some View {
        Button { player.toggleShuffle() } label: {
            ModeIcon(systemName: "shuffle", on: player.shuffleOn)
        }
        .disabled(player.current == nil)
        .contextMenu { PlayOrderMenu() }
        .accessibilityLabel(player.shuffleOn ? L("Shuffle on") : L("Shuffle off"))
    }
}

/// Repeat: off → queue → track. Long press: the same menu as shuffle.
struct RepeatButton: View {
    @EnvironmentObject private var player: LocalPlayer

    var body: some View {
        Button { player.cycleRepeat() } label: {
            ModeIcon(systemName: player.repeatMode == .one ? "repeat.1" : "repeat", on: player.repeatMode != .off)
        }
        .contextMenu { PlayOrderMenu() }
        .accessibilityLabel(label)
    }

    private var label: String {
        switch player.repeatMode {
        case .off: return L("Repeat off")
        case .all: return L("Repeat queue")
        case .one: return L("Repeat track")
        }
    }
}

struct RadioMenu: View {
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var connectivity: Connectivity
    /// A bare icon (Now Playing's row) instead of a key (the top of the tabs).
    var plain = false

    var body: some View {
        Menu {
            ForEach(sources) { source in
                Button {
                    player.startRadio(source)
                } label: {
                    if player.radio == source { Label(source.title, systemImage: "checkmark") }
                    else { Text(source.title) }
                }
            }
            if player.radio != nil {
                Divider()
                Button(L("Turn radio off"), role: .destructive) { player.stopRadio() }
            }
        } label: {
            Image(systemName: "dot.radiowaves.left.and.right")
                .symbolEffect(.variableColor.iterative, isActive: player.radio != nil && player.isPlaying)
                .modifier(RadioLook(plain: plain, on: player.radio != nil))
        }
        .accessibilityLabel(player.radio == nil ? L("Radio") : L("Radio: {0}", player.radio!.title))
    }

    /// A speaker plays from the server: "on this phone" means nothing there.
    /// Offline only saved tracks can play, whatever the source.
    private var sources: [RadioSource] {
        if player.remote != nil { return [.library, .liked] }
        return connectivity.isOnline ? RadioSource.allCases : [.saved, .liked]
    }
}

private struct RadioLook: ViewModifier {
    let plain: Bool
    let on: Bool
    func body(content: Content) -> some View {
        if plain {
            content.foregroundStyle(on ? AnyShapeStyle(.tint) : AnyShapeStyle(.primary))
        } else {
            content.grailChip(active: on)
        }
    }
}

// MARK: Printed matter: album labels, artist passes

/// A slanted stripe of the printed band.
struct GrailSlash: Shape {
    var straightEnd = false
    func path(in r: CGRect) -> Path {
        let slant = min(18, r.width)
        return Path { p in
            p.move(to: CGPoint(x: r.minX + slant, y: r.minY))
            p.addLine(to: CGPoint(x: r.maxX, y: r.minY))
            p.addLine(to: CGPoint(x: straightEnd ? r.maxX : r.maxX - slant, y: r.maxY))
            p.addLine(to: CGPoint(x: r.minX, y: r.maxY))
            p.closeSubpath()
        }
    }
}

/// A straight line through the middle, to stroke with dots.
struct GrailRule: Shape {
    var vertical = false
    func path(in r: CGRect) -> Path {
        Path { p in
            p.move(to: vertical ? CGPoint(x: r.midX, y: r.minY) : CGPoint(x: r.minX, y: r.midY))
            p.addLine(to: vertical ? CGPoint(x: r.midX, y: r.maxY) : CGPoint(x: r.maxX, y: r.midY))
        }
    }
}

/// Grail's signature, as on the playlist card.
struct GrailSignature: View {
    var color = Color.grailPink

    var body: some View {
        Text("Grail")
            .font(.grailHand(19))
            .foregroundStyle(color)
            .overlay(alignment: .bottom) {
                Capsule().fill(color).frame(height: 1.5).padding(.trailing, -4)
            }
            .rotationEffect(.degrees(-5))
    }
}

extension View {
    /// Ink outline and a hard shadow, as on everything printed in the app.
    func inkFrame(corner: CGFloat) -> some View {
        overlay(RoundedRectangle(cornerRadius: corner, style: .continuous).strokeBorder(Color.grailInk, lineWidth: 2))
            .background(RoundedRectangle(cornerRadius: corner, style: .continuous)
                .fill(Color.grailInk).offset(x: 3, y: 3))
    }

    /// A line of a tracklist: ruled with dots instead of the system separator.
    func ruledRow(indent: CGFloat = 36) -> some View {
        frame(minHeight: 46)
            .contentShape(Rectangle())
            .overlay(alignment: .bottom) {
                GrailRule().stroke(Color.grailText.opacity(0.6),
                                   style: StrokeStyle(lineWidth: 1, lineCap: .round, dash: [0.01, 3]))
                    .frame(height: 1)
                    .padding(.leading, indent)
                    .allowsHitTesting(false)
            }
            .listRowInsets(EdgeInsets(top: 0, leading: 16, bottom: 0, trailing: 16))
            .listRowSeparator(.hidden)
    }
}

/// "19 tracks · 1 h 51 min", with `formats` also " · FLAC".
func tracksLine(_ tracks: [Track], formats: Bool = false) -> String {
    let minutes = Int(tracks.reduce(0) { $0 + $1.duration } / 60)
    let length = minutes >= 60 ? L("{0} h {1} min", minutes / 60, minutes % 60) : L("{0} min", minutes)
    var parts: [String] = [L("{0} tracks", tracks.count), length]
    if formats {
        let kinds: Set<String> = Set(tracks.map { $0.format.uppercased() })
        parts += kinds.filter { !$0.isEmpty }.sorted()
    }
    return parts.joined(separator: " · ")
}

/// The top of an album's page: its cassette in an upright box, like the ones
/// in a shop. Inside the clear plastic one printed card: the cover, the title,
/// and the artist (a tap opens them). `cover` draws the picture at a given side.
struct AlbumHero<Cover: View>: View {
    let title: String
    let artist: String
    /// Small print under the box.
    let line: String
    /// The album's tracks on this player, to know when it is playing.
    let tracks: [Track]
    let openArtist: () -> Void
    @ViewBuilder let cover: (CGFloat) -> Cover

    var body: some View {
        VStack(spacing: 14) {
            AlbumCassette(tracks: tracks) {
                CassetteBox { side in
                    cover(side).frame(width: side, height: side).clipped()
                } label: {
                    label
                }
            }
            if !line.isEmpty {
                Text(line).font(.grailHand(14)).foregroundStyle(.secondary).multilineTextAlignment(.center)
            }
        }
    }

    @ViewBuilder private var label: some View {
        Text(title)
            .font(.grailHand(24))
            .lineLimit(2)
            .minimumScaleFactor(0.6)
            .padding(.horizontal, 10)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
            .background(Color.grailPink)
        Rectangle().fill(Color.grailInk).frame(height: 1.5)
        Button(action: openArtist) {
            HStack(spacing: 6) {
                Text(artist).lineLimit(1).minimumScaleFactor(0.8)
                Image(systemName: "chevron.right").font(.system(size: 10, weight: .bold))
                Spacer(minLength: 0)
            }
            .font(.grailHand(15))
            .padding(.horizontal, 10)
            .frame(height: 30)
            .background(Color.grailYellow)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityHint(L("Opens the artist"))
    }
}

/// The sizes of the upright box, shared by the box and what slides out of it.
private enum BoxSize {
    static let width: CGFloat = 188
    /// Clear plastic around the card.
    static let rim: CGFloat = 6
    static let label: CGFloat = 92
    static var side: CGFloat { width - 2 * rim }
    static var height: CGFloat { side + label + 2 * rim }
}

/// A clear cassette box standing upright, with its printed card inside.
private struct CassetteBox<Cover: View, Caption: View>: View {
    @ViewBuilder let cover: (CGFloat) -> Cover
    @ViewBuilder let label: () -> Caption

    var body: some View {
        let card = RoundedRectangle(cornerRadius: 4, style: .continuous)
        let box = RoundedRectangle(cornerRadius: 8, style: .continuous)
        VStack(spacing: 0) {
            cover(BoxSize.side).background(Color.grailWindow)
            VStack(spacing: 0) {
                Rectangle().fill(Color.grailInk).frame(height: 1.5)
                label()
            }
            .frame(height: BoxSize.label)
        }
        .foregroundStyle(Color.grailInk)
        .overlay { Grain() }
        .clipShape(card)
        .overlay(card.strokeBorder(Color.grailInk, lineWidth: 1.2))
        .padding(BoxSize.rim)
        .background(Color(red: 232 / 255, green: 238 / 255, blue: 236 / 255))
        .overlay { glints }
        .clipShape(box)
        // A bright edge just inside the outline: the thickness of the plastic.
        .overlay(box.inset(by: 2.2).strokeBorder(Color.white.opacity(0.95), lineWidth: 1.5))
        .inkFrame(corner: 8)
        .frame(width: BoxSize.width, height: BoxSize.height)
        .dynamicTypeSize(.large)
    }

    /// Two slanted streaks of light on the front.
    private var glints: some View {
        HStack(spacing: 8) {
            Rectangle().fill(Color.white.opacity(0.18)).frame(width: 18)
            Rectangle().fill(Color.white.opacity(0.12)).frame(width: 5)
        }
        .frame(height: BoxSize.height * 1.4)
        .rotationEffect(.degrees(28))
        .offset(x: -30)
        .allowsHitTesting(false)
    }
}

/// The box with the cassette standing behind it. While the album plays, the
/// cassette slides further out, its reels turn, and the tape winds from one
/// reel to the other over the whole album. On its own, so that only this is
/// redrawn as the reels turn.
private struct AlbumCassette<Box: View>: View {
    let tracks: [Track]
    @ViewBuilder let box: () -> Box

    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var clock: PlaybackClock
    @StateObject private var spin = ReelSpin()

    private static var length: CGFloat { BoxSize.height * 0.9 }
    /// How much of the cassette shows at rest, and while playing.
    private static var resting: CGFloat { 44 }
    private static var out: CGFloat { 96 }

    private var currentIndex: Int? {
        guard let id = player.current?.id else { return nil }
        return tracks.firstIndex { $0.id == id }
    }

    private var progress: Double {
        let total = tracks.reduce(0) { $0 + $1.duration }
        guard let i = currentIndex, total > 0 else { return 0 }
        let before = tracks[..<i].reduce(0) { $0 + $1.duration }
        return min(1, max(0, (before + clock.position) / total))
    }

    var body: some View {
        let playing = player.isPlaying && currentIndex != nil
        let short = Self.length * CassetteView.aspect
        let shown = Self.resting + (Self.out - Self.resting) * spin.slide
        ZStack(alignment: .leading) {
            CassetteView(width: Self.length, angle: spin.angle, progress: progress, art: "CassetteBlank")
                .drawingGroup()
                .rotationEffect(.degrees(90))
                .frame(width: short, height: Self.length)
                .shadow(color: Color.grailInk, radius: 0, x: 3, y: 3)
                .offset(x: BoxSize.width + shown - short)
                .accessibilityHidden(true)
            box()
        }
        .frame(width: BoxSize.width + Self.out, height: BoxSize.height, alignment: .leading)
        // Box and cassette stay centred together as the cassette moves.
        .offset(x: (Self.out - shown) / 2)
        .onAppear { spin.snap(playing: playing) }
        .onChange(of: playing) { _, now in spin.playing = now }
        .onDisappear {
            spin.playing = false
            spin.stop()
        }
    }
}

/// The top of an artist's page: a backstage pass on a lanyard, with their
/// photo, their name and a line of small print.
struct ArtistPass: View {
    let name: String
    let line: String
    let photoURL: String?
    /// Shown until (or instead of) the photo: a cover from the library.
    var fallback: Track? = nil

    private static let width: CGFloat = 232
    private static let photoHeight: CGFloat = 190
    private static let strap: CGFloat = 58

    var body: some View {
        card
            .overlay(alignment: .top) { clip.offset(y: -12) }
            .padding(.top, Self.strap)
            .background(alignment: .top) { lanyard }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel([name, line].filter { !$0.isEmpty }.joined(separator: ", "))
            .accessibilityAddTraits(.isHeader)
    }

    private var card: some View {
        VStack(spacing: 0) {
            HStack(spacing: -11) {
                Text("ARTIST")
                    .font(.grailHand(18))
                    .foregroundStyle(Color.grailWindow)
                    .padding(.leading, 14)
                    .frame(maxWidth: .infinity, alignment: .leading)
                GrailSlash().fill(Color.grailYellow).frame(width: 29)
                GrailSlash().fill(Color.grailWindow).frame(width: 29)
                GrailSlash(straightEnd: true).fill(Color.grailPink).frame(width: 38)
            }
            .frame(height: 46)
            .background(Color.grailInk)
            photo
                .frame(width: Self.width, height: Self.photoHeight)
                .clipped()
            edge
            Text(name)
                .font(.grailHand(27))
                .lineLimit(2)
                .minimumScaleFactor(0.5)
                .multilineTextAlignment(.center)
                .padding(.horizontal, 10)
                .frame(maxWidth: .infinity)
                .frame(height: 54)
                .background(Color.grailPink)
            edge
            HStack {
                Text(line).font(.grailHand(15)).lineLimit(1).minimumScaleFactor(0.7)
                Spacer(minLength: 8)
                GrailSignature(color: .grailInk)
            }
            .padding(.leading, 14)
            .padding(.trailing, 16)
            .frame(height: 42)
            .background(Color.grailYellow)
        }
        .foregroundStyle(Color.grailInk)
        .frame(width: Self.width)
        .overlay { Grain() }
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
        .inkFrame(corner: 14)
        .dynamicTypeSize(.large)
    }

    private var edge: some View { Rectangle().fill(Color.grailInk).frame(height: 1.5) }

    private var photo: some View {
        AsyncImage(url: photoURL.flatMap(URL.init(string:))) { image in
            image.resizable().scaledToFill()
        } placeholder: {
            if let fallback {
                CoverView(track: fallback, size: Self.width, corner: 0)
            } else {
                Image(systemName: "music.mic").font(.system(size: 52)).foregroundStyle(Color.grailInk.opacity(0.4))
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .background(Color.grailWindow)
            }
        }
    }

    /// The slot punched in the pass and the metal clip through it.
    private var clip: some View {
        ZStack(alignment: .bottom) {
            Capsule().fill(Color.grailWindow)
                .overlay(Capsule().strokeBorder(Color.grailInk, lineWidth: 1.5))
                .frame(width: 40, height: 9)
                .offset(y: 3)
            RoundedRectangle(cornerRadius: 4, style: .continuous).fill(Color(white: 0.82))
                .overlay(RoundedRectangle(cornerRadius: 4, style: .continuous)
                    .strokeBorder(Color.grailInk, lineWidth: 1.5))
                .frame(width: 18, height: 25)
        }
    }

    /// Two straps running up off the page.
    private var lanyard: some View {
        ZStack {
            Strap(side: -1).fill(Color.grailPink)
            Strap(side: -1).stroke(Color.grailInk, lineWidth: 1.5)
            Strap(side: 1).fill(Color.grailShell)
            Strap(side: 1).stroke(Color.grailInk, lineWidth: 1.5)
        }
        .frame(width: Self.width, height: Self.strap + 10)
        .allowsHitTesting(false)
    }

    private struct Strap: Shape {
        let side: CGFloat
        func path(in r: CGRect) -> Path {
            // Goes on above its frame, under the buttons at the top of the screen.
            let up: CGFloat = 90
            let low = r.midX + side * 6
            let high = low + side * 0.72 * (r.height + up)
            return Path { p in
                p.move(to: CGPoint(x: high - 9, y: r.minY - up))
                p.addLine(to: CGPoint(x: high + 9, y: r.minY - up))
                p.addLine(to: CGPoint(x: low + 9, y: r.maxY))
                p.addLine(to: CGPoint(x: low - 9, y: r.maxY))
                p.closeSubpath()
            }
        }
    }
}

// MARK: Loose search

extension String {
    /// The library's search: case, accents and alphabet aside. "вчи" finds
    /// "Учителька" (у and в swap at the start of a Ukrainian word), "agregat"
    /// finds "Агрегат" and "курган" finds "Kurgan".
    func looselyContains(_ query: String) -> Bool {
        let q = query.searchKey
        return q.isEmpty || searchKey.contains(q)
    }

    var searchKey: String { SearchKeys.make(self) }
}

private enum SearchKeys {
    static let latin: [Character: String] = [
        "а": "a", "б": "b", "в": "v", "г": "g", "ґ": "g", "д": "d", "е": "e", "є": "e", "ё": "e",
        "э": "e", "ж": "zh", "з": "z", "и": "i", "і": "i", "ї": "i", "ы": "i", "й": "i", "к": "k",
        "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
        "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ь": "", "ъ": "",
        "ю": "iu", "я": "ia", "'": "", "’": "", "ʼ": "",
    ]

    static func make(_ s: String) -> String {
        var out = ""
        var wordStart = true
        for ch in s.lowercased() {
            var c = ch
            // Ukrainian "у" and "в" take turns at the start of a word: учителька = вчителька.
            if wordStart && c == "у" { c = "в" }
            wordStart = !(c.isLetter || c.isNumber)
            if let l = latin[c] { out += l } else { out.append(c) }
        }
        out = out.folding(options: [.diacriticInsensitive, .caseInsensitive], locale: nil)
        // Latin spellings of the same sounds.
        for (a, b) in [("kh", "h"), ("y", "i"), ("j", "i"), ("w", "v"), ("x", "ks")] {
            out = out.replacingOccurrences(of: a, with: b)
        }
        return out
    }
}
