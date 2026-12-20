import SwiftUI
import UIKit

struct RootView: View {
    @EnvironmentObject private var connectivity: Connectivity
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var router: Router
    @EnvironmentObject private var getter: GetStore
    @Environment(\.scenePhase) private var phase
    /// Height of the recorder at the bottom; every tab keeps that much room
    /// at the end of its lists so the last rows can scroll above it.
    @State private var deckHeight: CGFloat = 0

    /// How far the recorder reaches into the bottom safe area.
    @MainActor private static var sinkIntoHomeArea: CGFloat {
        let bottom = UIApplication.shared.connectedScenes
            .compactMap { ($0 as? UIWindowScene)?.keyWindow?.safeAreaInsets.bottom }
            .first ?? 0
        return min(18, max(0, bottom - 16))
    }

    private var selection: Binding<AppTab> {
        Binding(get: { router.tab }, set: { router.tapped($0) })
    }

    var body: some View {
        TabView(selection: selection) {
            DiscoverView()
                .tabItem { Label("Discover", systemImage: "sparkle.magnifyingglass") }
                .tag(AppTab.discover)
            TracksView()
                .tabItem { Label("Tracks", systemImage: "music.note") }
                .tag(AppTab.tracks)
            PlaylistsView()
                .tabItem { Label("Playlists", systemImage: "music.note.list") }
                .tag(AppTab.playlists)
            AlbumsView()
                .tabItem { Label("Albums", systemImage: "square.stack") }
                .tag(AppTab.albums)
            ArtistsView()
                .tabItem { Label("Artists", systemImage: "music.mic") }
                .tag(AppTab.artists)
        }
        // The bottom of the screen is a cassette recorder: the playing tape in
        // its bay, the transport buttons, and the tabs as its keys. The system
        // tab bar is hidden (GrailStack). It floats over the tabs; each tab
        // reserves its height (GrailStack), because a safe-area inset on the
        // TabView itself does not reach the lists inside the tabs.
        .environment(\.deckHeight, max(0, deckHeight - Self.sinkIntoHomeArea))
        .overlay(alignment: .bottom) {
            RecorderDeck(selection: selection)
                .background(GeometryReader { g in
                    Color.clear
                        .onAppear { deckHeight = g.size.height }
                        .onChange(of: g.size.height) { _, h in deckHeight = h }
                })
                // Lower into the home-indicator area, which is otherwise left
                // as an empty strip of deck under the keys; the keys still end
                // above the indicator. An offset, not padding: it moves the deck
                // without changing its layout, so the height measured above
                // can't feed back into it (padding here froze the tabs in 0.1.3).
                .offset(y: Self.sinkIntoHomeArea)
        }
        .overlay(alignment: .top) {
            VStack(spacing: 6) { MessageBanner(); FoundBanner() }
        }
        .sheet(item: $getter.opened) { s in
            if let t = s.track { SourcePickerView(track: t).grailSheet() }
            else if let a = s.album { AlbumCopyPicker(album: a).grailSheet() }
        }
        .modifier(JamInviteAlert())
        .sheet(isPresented: $router.showSettings) { SettingsView().grailSheet() }
        .onAppear {
            AppTheme.apply()
            // First launch: nothing works before the server is set.
            if connectivity.state == .notConfigured { router.showSettings = true }
            player.startPresence()
        }
        .onChange(of: phase) { _, phase in
            switch phase {
            case .active:
                AppTheme.apply()
                connectivity.checkNow()
                player.refreshRemote()
                player.startPresence()
            case .background: player.persist()
            default: break
            }
        }
    }
}

/// Short-lived notice from the player ("not saved on this phone", …).
struct MessageBanner: View {
    @EnvironmentObject private var player: LocalPlayer

    var body: some View {
        Group {
            if let text = player.message {
                Text(text)
                    .font(.footnote.weight(.medium))
                    .padding(.horizontal, 14)
                    .padding(.vertical, 8)
                    .background(.thinMaterial, in: Capsule())
                    .padding(.top, 4)
                    .transition(.move(edge: .top).combined(with: .opacity))
                    .onTapGesture { player.message = nil }
            }
        }
        .animation(.easeInOut(duration: 0.2), value: player.message)
        .task(id: player.message) {
            guard player.message != nil else { return }
            try? await Task.sleep(nanoseconds: 3_500_000_000)
            if !Task.isCancelled { player.message = nil }
        }
    }
}

/// A copy search has found something: tap to open its results.
struct FoundBanner: View {
    @EnvironmentObject private var getter: GetStore

    var body: some View {
        Group {
            if let s = getter.ready {
                HStack(spacing: 8) {
                    Image(systemName: "magnifyingglass")
                    Text("\(s.found) found: \(s.title)").lineLimit(1)
                    Image(systemName: "chevron.right").font(.caption.bold())
                }
                .font(.grailHand(16))
                .foregroundStyle(Color.grailInk)
                .padding(.horizontal, 14)
                .frame(height: 38)
                .background(Capsule().fill(Color.grailYellow))
                .overlay(Capsule().strokeBorder(Color.grailInk, lineWidth: 1.5))
                .background(Capsule().fill(Color.grailInk).offset(x: 2, y: 2))
                .padding(.horizontal, 24)
                .padding(.top, 4)
                .contentShape(Capsule())
                .onTapGesture {
                    getter.opened = s
                    getter.ready = nil
                }
                .accessibilityAddTraits(.isButton)
                .transition(.move(edge: .top).combined(with: .opacity))
            }
        }
        .animation(.easeInOut(duration: 0.2), value: getter.ready?.id)
        .task(id: getter.ready?.id) {
            guard getter.ready != nil else { return }
            try? await Task.sleep(nanoseconds: 8_000_000_000)
            // Gone from the top, still under Downloads.
            if !Task.isCancelled { getter.ready = nil }
        }
    }
}

/// Server status in the navigation bar; tap to check again.
struct ConnectionBadge: View {
    @EnvironmentObject private var connectivity: Connectivity
    @EnvironmentObject private var router: Router

    var body: some View {
        Button {
            switch connectivity.state {
            case .signedOut, .notConfigured: router.showSettings = true
            default: connectivity.checkNow()
            }
        } label: {
            Group {
            switch connectivity.state {
            case .online:
                Image(systemName: "checkmark.icloud").foregroundStyle(.green)
            case .checking:
                ProgressView().controlSize(.small)
            case .offline:
                Label("Offline", systemImage: "icloud.slash").labelStyle(.titleAndIcon).foregroundStyle(.orange)
            case .signedOut:
                Label("Sign in", systemImage: "person.crop.circle.badge.exclamationmark").foregroundStyle(.orange)
            case .notConfigured:
                Label("Set up", systemImage: "gearshape").foregroundStyle(.orange)
            }
            }
            .grailChip()
        }
        .buttonStyle(.plain)
    }
}

extension View {
    /// Mini player pinned above the tab bar, inside each tab.
    func withMiniPlayer() -> some View {
        safeAreaInset(edge: .bottom, spacing: 0) {
            PreviewBar()
        }
    }
}


// MARK: The recorder at the bottom of the screen

/// The bottom of every screen as a Grail cassette recorder, drawn like the
/// rest of the app (flat colours, ink outlines, hard shadows, handwriting):
/// the bay on the left with part of the playing cassette (its title, one reel
/// turning, artist and time; tap it for Now Playing), back · play/pause ·
/// forward on the right, and the tabs as the keys along the front edge.
/// With nothing loaded, only the keys.
struct RecorderDeck: View {
    @Binding var selection: AppTab
    @EnvironmentObject private var player: LocalPlayer
    @StateObject private var spin = ReelSpin()
    @State private var showFull = false

    private static let keys: [(tab: AppTab, title: String, icon: String)] = [
        (.discover, "Discover", "magnifyingglass"),
        (.tracks, "Tracks", "music.note"),
        (.playlists, "Playlists", "music.note.list"),
        (.albums, "Albums", "square.stack"),
        (.artists, "Artists", "music.mic"),
    ]

    var body: some View {
        VStack(spacing: 6) {
            if let track = player.current {
                HStack(spacing: 8) {
                    RecorderBay(track: track, angle: spin.angle,
                                speaker: player.remote?.speakerName)
                        .contentShape(Rectangle())
                        .onTapGesture { showFull = true }
                        .accessibilityAddTraits(.isButton)
                        .accessibilityLabel("Now playing: \(track.displayTitle)")
                    transport
                }
                .frame(height: 56)
            }
            HStack(spacing: 4) {
                ForEach(Self.keys, id: \.tab) { key in
                    RecorderKey(title: key.title, icon: key.icon, pressed: selection == key.tab) {
                        selection = key.tab
                    }
                }
            }
            .padding([.horizontal, .top], 3)
            // The keys' slot runs down to the bottom edge, so they sit low in the deck.
            .background(alignment: .top) {
                UnevenRoundedRectangle(topLeadingRadius: 6, topTrailingRadius: 6)
                    .fill(Color.grailInk)
                    .ignoresSafeArea(edges: .bottom)
            }
        }
        .padding(.horizontal, 8)
        .padding(.top, 7)
        .background(alignment: .top) {
            let shape = UnevenRoundedRectangle(topLeadingRadius: 18, topTrailingRadius: 18, style: .continuous)
            shape.fill(Color.grailShell)
                .overlay(shape.stroke(Color.grailInk, lineWidth: 2))
                .ignoresSafeArea(edges: .bottom)
        }
        .padding(.horizontal, 6)
        .sheet(isPresented: $showFull) { NowPlayingView() }
        .onAppear { spin.snap(playing: player.isPlaying) }
        .onChange(of: player.isPlaying) { _, playing in spin.playing = playing }
        .onDisappear { spin.stop() }
    }

    private var transport: some View {
        HStack(spacing: 4) {
            RoundKey(icon: "backward.end.fill", label: "Previous") { player.previous() }
            RoundKey(icon: player.isPlaying ? "pause.fill" : "play.fill",
                     label: player.isPlaying ? "Pause" : "Play", fill: .grailPink) { player.toggle() }
            RoundKey(icon: "forward.end.fill", label: "Next") { player.next() }
        }
        .frame(width: 88)
    }
}

/// A small round cream button with an ink outline and a hard shadow; pressed,
/// it sinks onto its shadow.
private struct RoundKey: View {
    let icon: String
    let label: String
    var fill: Color = .grailWindow
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 10, weight: .bold))
                .foregroundStyle(Color.grailInk)
                .frame(width: 26, height: 26)
        }
        .buttonStyle(RoundKeyStyle(fill: fill))
        .frame(width: 28, height: 44)
        .contentShape(Rectangle())
        .accessibilityLabel(label)
    }
}

private struct RoundKeyStyle: ButtonStyle {
    let fill: Color
    func makeBody(configuration: Configuration) -> some View {
        let down = configuration.isPressed
        configuration.label
            .background(Circle().fill(fill))
            .overlay(Circle().strokeBorder(Color.grailInk, lineWidth: 1.5))
            .offset(x: down ? 2 : 0, y: down ? 2 : 0)
            .background(Circle().fill(Color.grailInk).offset(x: 2, y: 2))
            .animation(.easeOut(duration: 0.08), value: down)
    }
}

/// The bay with a Grail cassette, whole and rounded: the pink label with A and
/// the title and one reel turning on it, the yellow band with the artist
/// and the time; a thin strip of tape below shows how far the track is.
private struct RecorderBay: View {
    let track: Track
    let angle: Double
    let speaker: String?


    var body: some View {
        ZStack {
            RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Color.grailInk)
            ZStack(alignment: .top) {
                RoundedRectangle(cornerRadius: 6, style: .continuous).fill(Color.grailShell)
                VStack(spacing: 0) {
                    label
                    Spacer(minLength: 0)
                    band
                    BayTape().frame(height: 2.5).padding(.horizontal, 4).padding(.vertical, 1.5)
                }
                .padding(.horizontal, 4)
                .padding(.top, 2)
            }
            .overlay(RoundedRectangle(cornerRadius: 6, style: .continuous)
                .strokeBorder(Color.grailWindow, lineWidth: 1.5))
            .padding(4)
            // The clear door: a soft shine.
            LinearGradient(colors: [.white.opacity(0.22), .white.opacity(0)],
                           startPoint: .topLeading, endPoint: UnitPoint(x: 0.45, y: 0.6))
                .allowsHitTesting(false)
        }
        .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
    }

    private var label: some View {
        HStack(spacing: 6) {
            VStack(alignment: .leading, spacing: 0) {
                HStack(alignment: .firstTextBaseline, spacing: 5) {
                    Text("A").font(.system(size: 11, weight: .bold, design: .serif))
                    Text(track.displayTitle).font(.grailHand(12)).lineLimit(1)
                }
                Spacer(minLength: 0)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.leading, 6)
            .padding(.top, 1)
            BayReel(angle: angle)
                .padding(.trailing, 8)
        }
        .foregroundStyle(Color.grailInk)
        .frame(height: 30)
        .background(RoundedRectangle(cornerRadius: 4, style: .continuous).fill(Color.grailPink))
        .overlay(RoundedRectangle(cornerRadius: 4, style: .continuous)
            .strokeBorder(Color.grailInk, lineWidth: 1.5))
    }

    private var band: some View {
        HStack(spacing: 4) {
            Text(track.artist).lineLimit(1)
            Spacer(minLength: 4)
            if speaker != nil {
                // Playing on a speaker: its icon by the time (the name is in Now Playing).
                Image(systemName: "hifispeaker.fill").font(.system(size: 8))
                    .accessibilityLabel("On \(speaker ?? "a speaker")")
            }
            BayTime()
        }
        .font(.grailHand(10))
        .foregroundStyle(Color.grailInk)
        .padding(.horizontal, 6)
        .frame(height: 12)
        .background(RoundedRectangle(cornerRadius: 3).fill(Color.grailYellow))
        .overlay(RoundedRectangle(cornerRadius: 3).strokeBorder(Color.grailInk, lineWidth: 1.5))
    }
}

/// The cassette's reel, right on the label, turning while the music plays.
/// Drawn like the ones on the big cassette: cream with a hard ink shadow.
private struct BayReel: View {
    let angle: Double
    private static let size: CGFloat = 24

    var body: some View {
        ZStack {
            Image("ReelRight").resizable().renderingMode(.template)
                .foregroundStyle(Color.grailInk)
                .frame(width: Self.size, height: Self.size)
                .rotationEffect(.degrees(angle))
                .offset(x: 1.5, y: 1.5)
            // The artwork itself is grey; on the pink it reads better in cream.
            Image("ReelRight").resizable().renderingMode(.template)
                .foregroundStyle(Color.grailWindow)
                .frame(width: Self.size, height: Self.size)
                .rotationEffect(.degrees(angle))
        }
        .accessibilityHidden(true)
    }
}

private struct BayTime: View {
    @EnvironmentObject private var clock: PlaybackClock
    var body: some View {
        Text("\(formatTime(clock.position)) / \(formatTime(clock.duration))")
            .monospacedDigit()
            .fixedSize()
    }
}

/// How far the track is: tape, the played part in yellow.
private struct BayTape: View {
    @EnvironmentObject private var clock: PlaybackClock
    var body: some View {
        let p = clock.duration > 0 ? min(1, max(0, clock.position / clock.duration)) : 0
        GeometryReader { geo in
            ZStack(alignment: .leading) {
                Capsule().fill(Color.grailTape)
                Capsule().fill(Color.grailYellow).frame(width: geo.size.width * p)
            }
        }
    }
}

/// A recorder key: cream top with an ink outline and a front edge below it.
/// The open tab's key is down: pink, sunk lower with a shorter front edge.
/// Icon and name sit centred on the key top, on one line with the others.
private struct RecorderKey: View {
    let title: String
    let icon: String
    let pressed: Bool
    let action: () -> Void

    private static let top: CGFloat = 32
    private static let front: CGFloat = 9

    var body: some View {
        Button(action: action) {
            ZStack(alignment: .top) {
                RoundedRectangle(cornerRadius: 3, style: .continuous)
                    .fill(pressed ? Color.keyPinkFront : Color.keyCreamFront)
                    .overlay(RoundedRectangle(cornerRadius: 3, style: .continuous)
                        .strokeBorder(Color.grailInk, lineWidth: 1.5))
                    .frame(height: Self.top - 2 + (pressed ? 3 : Self.front))
                HStack(spacing: 3) {
                    Image(systemName: icon).font(.system(size: 10, weight: .semibold))
                    Text(title).font(.grailHand(12)).lineLimit(1).minimumScaleFactor(0.7)
                }
                .foregroundStyle(Color.grailInk)
                .padding(.horizontal, 3)
                .frame(maxWidth: .infinity)
                .frame(height: Self.top)
                .background(RoundedRectangle(cornerRadius: 4, style: .continuous)
                    .fill(pressed ? Color.grailPink : Color.grailWindow))
                .overlay(RoundedRectangle(cornerRadius: 4, style: .continuous)
                    .strokeBorder(Color.grailInk, lineWidth: 1.5))
            }
            .offset(y: pressed ? Self.front - 3 : 0)
            .frame(height: Self.top + Self.front, alignment: .top)
            .contentShape(Rectangle())
        }
        .buttonStyle(RecorderKeyStyle())
        .animation(.easeOut(duration: 0.12), value: pressed)
        .accessibilityLabel(title)
        .accessibilityAddTraits(pressed ? .isSelected : [])
    }
}

/// While a finger is on a key it goes down a little.
private struct RecorderKeyStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .offset(y: configuration.isPressed ? 2 : 0)
            .animation(.easeOut(duration: 0.08), value: configuration.isPressed)
    }
}

private extension Color {
    static let keyCreamFront = Color(red: 0.86, green: 0.81, blue: 0.68)
    static let keyPinkFront = Color(red: 0.72, green: 0.31, blue: 0.42)
}
