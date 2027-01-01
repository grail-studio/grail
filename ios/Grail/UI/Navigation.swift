import SwiftUI

enum AppTab: Hashable {
    case discover, tracks, playlists, albums, artists
}

/// Places any screen can open: from a track's menu, Now Playing, Discover.
enum Route: Hashable {
    /// An album in the library (Album.id).
    case album(String)
    /// An artist in the library (album artist name).
    case libraryArtist(String)
    /// An artist page from the catalog (Deezer): bio, top tracks, albums, similar.
    case artist(String)
    /// An album from the catalog.
    case catalogAlbum(CatalogAlbum)
    /// One Discover section, all of it.
    case discoverSection(String)
    /// Everything an artist released / their tracks, from the catalog.
    case artistAlbums(String)
    case artistTracks(String)
    /// The server's downloads and open searches.
    case downloads
    /// What in the library is like this track (Track.id).
    case similar(Int)
    /// Everything known about one library track (Track.id).
    case trackInfo(Int)
    /// The tracks behind a day or a row of My listening.
    case heard(HeardQuery)
    /// A mood playlist from Discover.
    case mood(MoodPlaylist)
    /// What the person listened to: hours, artists, tracks, genres.
    case stats
}

/// Which tab is open and where each tab's stack is, so any screen can say
/// "open this artist" and it lands in the tab the person is looking at.
@MainActor
final class Router: ObservableObject {
    @Published var tab: AppTab = .discover
    @Published private var paths: [AppTab: NavigationPath] = [:]
    @Published var showSettings = false
    /// What to look for in the catalog, sent from another tab's search field.
    @Published var wanted: String?
    /// Discover's key was tapped twice: it leaves the search.
    @Published var endSearch = false
    private var lastTap: (tab: AppTab, at: Date)?
    /// Bumped on every `go`: a sheet on top (Now Playing) closes itself.
    @Published private(set) var navigations = 0

    func path(_ tab: AppTab) -> Binding<NavigationPath> {
        Binding(get: { self.paths[tab] ?? NavigationPath() },
                set: { self.paths[tab] = $0 })
    }

    func go(_ route: Route) {
        navigations += 1
        var p = paths[tab] ?? NavigationPath()
        p.append(route)
        paths[tab] = p
    }

    /// Look for new music from any tab: Discover opens with the search filled in.
    func find(_ text: String) {
        popToRoot(.discover)
        wanted = text
        tab = .discover
    }

    /// A tab's key. The open tab's goes back to its first screen; Discover's,
    /// tapped twice quickly, also ends the search.
    func tapped(_ tab: AppTab) {
        let now = Date()
        let twice = lastTap.map { $0.tab == tab && now.timeIntervalSince($0.at) < 0.5 } ?? false
        lastTap = twice ? nil : (tab, now)
        if tab == self.tab { popToRoot(tab) }
        if twice, tab == .discover { endSearch = true }
        self.tab = tab
    }

    /// Tapping the open tab again goes back to its top.
    func popToRoot(_ tab: AppTab) { paths[tab] = NavigationPath() }
}

/// A tab's NavigationStack that knows every Route.
struct GrailStack<Content: View>: View {
    let tab: AppTab
    @ViewBuilder let content: () -> Content
    @EnvironmentObject private var router: Router
    @Environment(\.deckHeight) private var deckHeight

    var body: some View {
        NavigationStack(path: router.path(tab)) {
            content()
                .grailPaper()
                .toolbar(.hidden, for: .tabBar)
                .modifier(DeckRoom(height: deckHeight))
                .navigationDestination(for: Route.self) {
                    RouteView(route: $0).grailScreen(deckHeight: deckHeight)
                }
        }
    }
}

extension View {
    /// What every screen pushed inside a tab needs: the cream page, no system
    /// tab bar, and room for the recorder at the bottom.
    func grailScreen(deckHeight: CGFloat) -> some View {
        grailPaper()
            .toolbar(.hidden, for: .tabBar)
            .modifier(DeckRoom(height: deckHeight))
    }
}

private struct DeckHeightKey: EnvironmentKey { static let defaultValue: CGFloat = 0 }

extension EnvironmentValues {
    /// Height of the recorder floating at the bottom of the screen.
    var deckHeight: CGFloat {
        get { self[DeckHeightKey.self] }
        set { self[DeckHeightKey.self] = newValue }
    }
}

/// Room at the bottom of a screen for the recorder that floats over it, so
/// lists scroll their last rows above it instead of under it.
private struct DeckRoom: ViewModifier {
    let height: CGFloat
    func body(content: Content) -> some View {
        content.safeAreaInset(edge: .bottom, spacing: 0) {
            Color.clear.frame(height: height).allowsHitTesting(false)
        }
    }
}

private struct RouteView: View {
    let route: Route

    var body: some View {
        switch route {
        case .album(let id): AlbumDetailView(albumID: id)
        case .libraryArtist(let name): LibraryArtistView(name: name)
        case .artist(let name): ArtistPageView(name: name)
        case .catalogAlbum(let album): CatalogAlbumView(album: album)
        case .discoverSection(let id): DiscoverSectionView(sectionID: id)
        case .artistAlbums(let name): ArtistAlbumsView(name: name)
        case .artistTracks(let name): ArtistTracksView(name: name)
        case .downloads: DownloadsView()
        case .similar(let id): SimilarView(trackID: id)
        case .trackInfo(let id): TrackInfoView(trackID: id)
        case .mood(let mood): MoodView(mood: mood)
        case .stats: StatsView()
        case .heard(let q): HeardTracksView(query: q)
        }
    }
}

/// Settings opens as a sheet from the gear (it is no longer a tab).
struct SettingsButton: View {
    @EnvironmentObject private var router: Router

    var body: some View {
        Button { router.showSettings = true } label: { Image(systemName: "gearshape").grailChip() }
            .buttonStyle(.plain)
            .accessibilityLabel(L("Settings"))
    }
}

/// Downloads, at the top of every tab. Pink while something is going; a yellow
/// number when searches have found copies to pick from.
struct DownloadsButton: View {
    @EnvironmentObject private var getter: GetStore
    @EnvironmentObject private var router: Router

    var body: some View {
        Button { router.go(.downloads) } label: {
            Image(systemName: "arrow.down")
                .symbolEffect(.pulse, isActive: getter.busy)
                .grailChip(active: getter.busy)
                .overlay(alignment: .topTrailing) {
                    if getter.waiting > 0 {
                        Text("\(getter.waiting)")
                            .font(.system(size: 11, weight: .bold))
                            .foregroundStyle(Color.grailInk)
                            .frame(minWidth: 17, minHeight: 17)
                            .background(Circle().fill(Color.grailYellow))
                            .overlay(Circle().strokeBorder(Color.grailInk, lineWidth: 1.2))
                            .offset(x: 6, y: -5)
                    }
                }
        }
        .buttonStyle(.plain)
        .accessibilityLabel(getter.waiting > 0 ? L("Downloads, {0} searches ready", getter.waiting) : L("Downloads"))
    }
}

// MARK: Several artists on one track

private let featInTitle = try! NSRegularExpression(
    pattern: #"[(\[]\s*(?:feat\.?|ft\.?|featuring|with)\s+([^)\]]+)[)\]]"#, options: [.caseInsensitive])
private let creditSplit = try! NSRegularExpression(
    pattern: #"\s*(?:,|;|&|\+|/|\bfeat\.?|\bfeaturing\b|\bft\.?|\bwith\b|\bvs\.?|\bx\b|×)\s*"#,
    options: [.caseInsensitive])

private func splitCredit(_ s: String) -> [String] {
    let ns = s as NSString
    var parts: [String] = [], start = 0
    for m in creditSplit.matches(in: s, range: NSRange(location: 0, length: ns.length)) {
        parts.append(ns.substring(with: NSRange(location: start, length: m.range.location - start)))
        start = m.range.location + m.range.length
    }
    parts.append(ns.substring(from: start))
    return parts.map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
}

/// Every artist on a track, each once: "Eminem feat. Dina Rae", "A, B & C",
/// "Song (feat. X)". A name the library knows whole ("Simon & Garfunkel")
/// is not split.
func artistNames(credit: String, title: String = "", albumArtist: String = "",
                 known: (String) -> Bool = { _ in false }) -> [String] {
    var raw = [credit]
    let nt = title as NSString
    for m in featInTitle.matches(in: title, range: NSRange(location: 0, length: nt.length)) {
        raw.append(nt.substring(with: m.range(at: 1)))
    }
    if !albumArtist.isEmpty, !["various artists", "va", "various"].contains(albumArtist.lowercased()) {
        raw.append(albumArtist)
    }
    var out: [String] = [], seen = Set<String>()
    func add(_ n: String) {
        let k = n.lowercased()
        if !n.isEmpty, !seen.contains(k) { seen.insert(k); out.append(n) }
    }
    for r in raw {
        // First "feat."-style breaks only, then , & x … — but a name the
        // library knows stays whole: "Simon & Garfunkel", and the duo in
        // "Курган & Agregat & Даша Астафьева". A duo's member who also has
        // music of their own ("Курган") is listed too.
        for piece in splitFeat(r) {
            let atoms = splitCredit(piece)
            if atoms.count <= 1 || (known(piece) && !atoms.contains(where: known)) {
                add(piece)
                continue
            }
            var i = 0
            while i < atoms.count {
                // The longest run from here that the library knows; three or
                // more names whole are only a single track's tag, not an act.
                let longest = atoms.count - i >= 3 && i == 0 ? atoms.count - 1 : atoms.count
                let end = stride(from: longest, to: i + 1, by: -1).first { known(atoms[i..<$0].joined(separator: " & ")) }
                if let end {
                    add(atoms[i..<end].joined(separator: " & "))
                    atoms[i..<end].filter(known).forEach(add)
                    i = end
                } else {
                    add(atoms[i])
                    i += 1
                }
            }
        }
    }
    return out
}

private let featSplit = try! NSRegularExpression(
    pattern: #"\s*(?:\bfeat\.?|\bfeaturing\b|\bft\.?|\bwith\b|\bvs\.?)\s*"#, options: [.caseInsensitive])

private func splitFeat(_ s: String) -> [String] {
    let ns = s as NSString
    var parts: [String] = [], start = 0
    for m in featSplit.matches(in: s, range: NSRange(location: 0, length: ns.length)) {
        parts.append(ns.substring(with: NSRange(location: start, length: m.range.location - start)))
        start = m.range.location + m.range.length
    }
    parts.append(ns.substring(from: start))
    return parts.map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
}

/// "Go to artist": one button, or a menu with each artist of the track.
/// An artist in the library opens its library page, others the catalog page.
struct GoToArtists: View {
    let credit: String
    var title: String = ""
    var albumArtist: String = ""
    var label = L("Go to artist")
    @EnvironmentObject private var router: Router
    @EnvironmentObject private var library: LibraryStore

    var body: some View {
        let names = artistNames(credit: credit, title: title, albumArtist: albumArtist,
                                known: { n in library.albums.contains { $0.artist.caseInsensitiveCompare(n) == .orderedSame } })
        if names.count <= 1 {
            Button { open(names.first ?? credit) } label: { Label(label, systemImage: "music.mic") }
        } else {
            Menu {
                ForEach(names, id: \.self) { n in Button(n) { open(n) } }
            } label: {
                Label(L("Go to artists"), systemImage: "music.mic")
            }
        }
    }

    private func open(_ name: String) {
        let inLibrary = !libraryTracks(library, artist: name).isEmpty
        router.go(inLibrary ? .libraryArtist(name) : .artist(name))
    }
}
