import SwiftUI

private func norm(_ s: String) -> String { foldName(s) }

/// The library track for a catalog result, if there is one.
@MainActor
func libraryMatch(_ library: LibraryStore, title: String, artist: String) -> Track? {
    let t = norm(title), a = norm(artist)
    guard !t.isEmpty else { return nil }
    return library.tracks(titled: t).first { norm($0.artist).contains(a) || a.contains(norm($0.artist)) }
}

/// Album name without edition notes: "Bad Kingdom (DJ Koze Remix)" and
/// "III - Deluxe" compare as "bad kingdom" / "iii".
private func baseName(_ s: String) -> String {
    var t = s.replacingOccurrences(of: #"\s*[(\[][^)\]]*[)\]]"#, with: "", options: .regularExpression)
    if let r = t.range(of: " - ") { t = String(t[..<r.lowerBound]) }
    let n = norm(t)
    return n.isEmpty ? norm(s) : n
}

/// Is a catalog album (or single) in the library, at least in part?
@MainActor
func libraryHas(_ library: LibraryStore, album: CatalogAlbum) -> Bool {
    let name = baseName(album.name), artist = norm(album.artist)
    guard !name.isEmpty else { return false }
    for a in library.albums where baseName(a.title) == name {
        if artist.isEmpty || norm(a.artist).contains(artist) { return true }
        for t in a.tracks where norm(t.artist).contains(artist) { return true }
    }
    // A single is "had" when its song is anywhere in the library.
    if album.recordType == "single" {
        for t in library.tracks where baseName(t.title) == name {
            if artist.isEmpty || norm(t.artist).contains(artist) { return true }
        }
    }
    return false
}

/// The mark on a catalog album you have.
struct InLibraryMark: View {
    var body: some View {
        Image(systemName: "checkmark.circle.fill")
            .symbolRenderingMode(.palette)
            .foregroundStyle(.white, .green)
            .accessibilityLabel(L("In your library"))
    }
}

/// Library tracks by an artist (album artist or a featured credit).
@MainActor
func libraryTracks(_ library: LibraryStore, artist: String) -> [Track] {
    let a = norm(artist)
    guard !a.isEmpty else { return [] }
    return library.tracks(byArtist: a)
}

// MARK: Discover tab

/// Discover: the same feed as the web (your mix, artists to explore, new
/// releases, "because you listen to …", charts) and a search of the whole
/// catalog — tracks, albums, artists.
struct DiscoverView: View {
    enum Kind: String, CaseIterable, Identifiable {
        case tracks = "Tracks", albums = "Albums", artists = "Artists" // shown
        var id: Self { self }
    }

    @EnvironmentObject private var connectivity: Connectivity
    @EnvironmentObject private var getter: GetStore
    @EnvironmentObject private var store: DiscoverStore
    @EnvironmentObject private var router: Router

    @State private var query = ""
    @State private var kind: Kind = .tracks
    @State private var tracks: [CatalogTrack] = []
    @State private var albums: [CatalogAlbum] = []
    @State private var artists: [CatalogArtist] = []
    @State private var failed: String?
    /// The server's word that what was searched for is blocked here.
    @State private var blocked = false
    /// What the lists on screen answer ("query|kind"). Until it matches the
    /// field, the search is still going: no "Nothing found" yet.
    @State private var answered = ""
    @ObservedObject private var recent = RecentSearches.shared
    /// What the words being typed now are kept as in the recent searches.
    @State private var keptAs: String?

    private var request: String { "\(query.trimmingCharacters(in: .whitespaces))|\(kind.rawValue)" }
    private var isSearching: Bool { query.trimmingCharacters(in: .whitespaces).count >= 2 }

    var body: some View {
        GrailStack(tab: .discover) {
            List {
                Group {
                    if isSearching {
                        searchResults
                    } else {
                        if !recent.items.isEmpty { RecentSearchesRow(recent: recent) { query = $0 } }
                        DiscoverHome()
                    }
                }
                // Rows sit on the cream page, not on white.
                .listRowBackground(Color.clear)
            }
            .listStyle(.plain)
            .onSubmit(of: .text) { keepQuery(); Task { await search() } }
            .onAppear { takeWanted(); leaveSearch() }
            .onChange(of: router.wanted) { takeWanted() }
            .onChange(of: router.endSearch) { leaveSearch() }
            .onChange(of: query) { _, text in if text.isEmpty { keptAs = nil } }
            // A result was opened, or another tab.
            .onDisappear(perform: keepQuery)
            .task(id: "\(request)|\(connectivity.isOnline)") {
                try? await Task.sleep(nanoseconds: 450_000_000)
                guard !Task.isCancelled else { return }
                await search()
                // Left as it is for a while: that was the whole question.
                try? await Task.sleep(nanoseconds: 2_000_000_000)
                if !Task.isCancelled { keepQuery() }
            }
            // Pull to refresh only on the front page: in search the results
            // follow the typing, and the system's spinner stayed stuck there.
            .modifier(RefreshUnless(off: isSearching) { await store.load(refresh: true) })
            // Hum a song (HumButton) is off until it finds songs well enough:
            // the tunes are still being written down and the matching tuned.
            .grailTabHeader(L("Discover"), search: $query, prompt: L("Artists, albums, songs")) { EmptyView() }
            .withMiniPlayer()
        }
    }

    @ViewBuilder private var searchResults: some View {
        GrailSegmented(selection: $kind)
        .listRowSeparator(.hidden)

        if !connectivity.isOnline {
            Note(title: L("Search needs the server"), text: L("Connect to the server to search the catalog."))
        } else if let failed, answered == request {
            Note(title: L("Search is unavailable"), text: failed)
            Button(L("Try again")) { Task { await search() } }
                .frame(maxWidth: .infinity).listRowSeparator(.hidden)
        } else if answered != request && currentIsEmpty {
            HStack { Spacer(); ProgressView(); Spacer() }.listRowSeparator(.hidden)
        } else if blocked, answered == request {
            BlockedBanner(isAdmin: connectivity.user?.isAdmin == true)
        } else if currentIsEmpty {
            Note(title: L("Nothing found"), text: nil)
        }

        switch kind {
        case .tracks:
            ForEach(tracks) { CatalogTrackRow(track: $0) }
        case .albums:
            ForEach(albums) { album in
                NavigationLink(value: Route.catalogAlbum(album)) { CatalogAlbumRow(album: album) }
            }
        case .artists:
            ForEach(artists) { artist in
                NavigationLink(value: Route.artist(artist.name)) { CatalogArtistRow(artist: artist) }
            }
        }
    }

    private var currentIsEmpty: Bool {
        switch kind {
        case .tracks: return tracks.isEmpty
        case .albums: return albums.isEmpty
        case .artists: return artists.isEmpty
        }
    }

    /// Words sent from another tab's search field.
    private func takeWanted() {
        guard let text = router.wanted else { return }
        query = text
        router.wanted = nil
    }

    private func keepQuery() {
        guard isSearching else { return }
        let text = query.trimmingCharacters(in: .whitespaces)
        recent.add(text, replacing: keptAs)
        keptAs = text
    }

    /// Discover's key tapped twice: back to the front page, keyboard away.
    private func leaveSearch() {
        guard router.endSearch else { return }
        router.endSearch = false
        keepQuery()
        query = ""
        UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
    }

    private func search() async {
        let q = query.trimmingCharacters(in: .whitespaces)
        guard connectivity.isOnline, q.count >= 2 else {
            tracks = []; albums = []; artists = []; failed = nil; blocked = false; answered = ""
            return
        }
        let asked = request, what = kind
        // An empty answer or a dropped connection gets another try: the
        // catalog sometimes has nothing at first and everything a second later.
        // Artists whose country is still being checked are left out ("checking"):
        // asked again a few seconds later they come in, the last ask shows
        // unchecked Latin ones rather than nothing.
        var checking = false
        for attempt in 0..<3 {
            if attempt > 0 { try? await Task.sleep(nanoseconds: checking ? 3_000_000_000 : 1_200_000_000) }
            if Task.isCancelled { return }
            let final = attempt == 2
            do {
                let empty: Bool
                switch what {
                case .tracks:
                    let page = try await APIClient.shared.catalogTracks(q, final: final)
                    guard asked == request else { return }
                    tracks = page.items; empty = page.items.isEmpty; blocked = page.blocked == true
                    checking = page.checking == true
                case .albums:
                    let page = try await APIClient.shared.catalogAlbums(q, final: final)
                    guard asked == request else { return }
                    albums = page.items; empty = page.items.isEmpty; blocked = page.blocked == true
                    checking = page.checking == true
                case .artists:
                    let page = try await APIClient.shared.catalogArtists(q, final: final)
                    guard asked == request else { return }
                    artists = page.items; empty = page.items.isEmpty; blocked = page.blocked == true
                    checking = page.checking == true
                }
                // Blocked: asking again won't change that.
                if blocked { failed = nil; break }
                failed = nil
                if !empty && !checking { break }
                // Something to show already: say so, the rest come in.
                if !empty, asked == request { answered = asked }
            } catch is CancellationError {
                return
            } catch let e as URLError where e.code == .cancelled {
                return
            } catch {
                failed = error.localizedDescription
            }
        }
        if asked == request { answered = asked }
    }
}

/// The latest searches: tap one to search again, hold it to remove it.
private struct RecentSearchesRow: View {
    @ObservedObject var recent: RecentSearches
    let pick: (String) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline) {
                SectionHeader(title: L("Recent searches"), subtitle: nil)
                Button(L("Clear")) { recent.clear() }
                    .font(.grailHand(16))
                    .foregroundStyle(Color.grailText)
                    .accessibilityLabel(L("Clear recent searches"))
            }
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    ForEach(recent.items, id: \.self) { text in
                        Button { pick(text) } label: {
                            Text(text)
                                .font(.grailHand(15))
                                .lineLimit(1)
                                .foregroundStyle(Color.grailInk)
                                .padding(.horizontal, 12)
                                .frame(height: 32)
                                .background(Capsule().fill(Color.grailWindow))
                                .overlay(Capsule().strokeBorder(Color.grailInk, lineWidth: 1.5))
                                .background(Capsule().fill(Color.grailInk).offset(x: 2, y: 2))
                                .contentShape(Capsule())
                        }
                        .contextMenu {
                            Button(role: .destructive) { recent.remove(text) } label: {
                                Label(L("Remove"), systemImage: "trash")
                            }
                        }
                    }
                }
                .padding(.horizontal, 2)
                .padding(.bottom, 4)
            }
        }
        // Each button on its own, not the whole row as one.
        .buttonStyle(.plain)
        .listRowSeparator(.hidden)
    }
}

/// Discover's front page: the web's sections, plus new releases.
private struct DiscoverHome: View {
    @EnvironmentObject private var store: DiscoverStore
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var connectivity: Connectivity
    @EnvironmentObject private var player: LocalPlayer

    private static let preview = 5
    @State private var moods: [MoodPlaylist] = []

    var body: some View {
        Group {
            if let feed = store.feed {
                if !store.releases.isEmpty {
                    PageSection(title: L("New releases"), subtitle: L("From artists in your library")) {
                        AlbumShelf(albums: Array(store.releases.prefix(30)))
                    }
                }
                if !moods.isEmpty {
                    PageSection(title: L("Moods"), subtitle: L("From your library, by how it sounds")) {
                        MoodShelf(moods: moods)
                    }
                }
                StatsTeaser()
                ForEach(feed.sections.filter { !$0.isEmpty }) { section in
                    PageSection(title: section.title, subtitle: section.subtitle) {
                        sectionBody(section)
                    }
                }
            } else if store.loading {
                HStack { Spacer(); ProgressView(L("Building your feed…")); Spacer() }
                    .padding(.vertical, 40).listRowSeparator(.hidden)
            } else if !connectivity.isOnline {
                Note(title: L("Discover needs the server once"),
                     text: L("Connect to the server: your feed is fetched and kept on the phone."))
            } else if let error = store.error {
                Note(title: L("Recommendations are unavailable"), text: error)
            } else {
                Color.clear.frame(height: 1).listRowSeparator(.hidden)
            }
        }
        .task(id: connectivity.isOnline) {
            guard connectivity.isOnline else { return }
            async let feed: Void = store.load()
            if let m = try? await APIClient.shared.moods() { moods = m }
            await feed
        }
    }

    @ViewBuilder private func sectionBody(_ section: FeedSection) -> some View {
        switch section.kind {
        case "artists":
            ArtistShelf(artists: section.artists)
        case "library":
            let picks = section.library.compactMap { library.track($0.id) }
            ForEach(picks) { t in
                TrackRow(track: t).onTapGesture {
                    let playable = picks.filter { player.canPlay($0) }
                    if let i = playable.firstIndex(of: t) { player.play(playable, startAt: i) }
                }
            }
        default:
            ForEach(section.tracks.prefix(Self.preview)) { CatalogTrackRow(track: $0) }
            if section.tracks.count > Self.preview {
                NavigationLink(value: Route.discoverSection(section.id)) {
                    Text(L("See all {0}", section.tracks.count)).foregroundStyle(.tint)
                }
            }
        }
    }
}

// MARK: Moods

/// A mood's colour, as on the web.
private func moodColor(_ full: String) -> Color {
    // "calm-2": another list of the same mood, the same colour.
    let id = full.split(separator: "-").first.map(String.init) ?? full
    switch id {
    case "calm": return Color(red: 0.50, green: 0.72, blue: 0.79)
    case "happy": return .grailYellow
    case "sad": return Color(red: 0.60, green: 0.66, blue: 0.77)
    case "energy": return .grailPink
    case "party": return Color(red: 0.95, green: 0.65, blue: 0.35)
    case "dark": return .grailTape
    default: return .grailWindow
    }
}

private struct MoodShelf: View {
    let moods: [MoodPlaylist]

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 12) {
                ForEach(moods) { mood in
                    NavigationLink(value: Route.mood(mood)) {
                        let ink = mood.id.hasPrefix("dark") ? Color.grailWindow : Color.grailInk
                        VStack(alignment: .leading, spacing: 4) {
                            Text(mood.title).font(.grailHand(22))
                            Text("\(mood.subtitle) · \(mood.items.count)").font(.caption).lineLimit(2)
                            Spacer(minLength: 0)
                        }
                        .foregroundStyle(ink)
                        .frame(width: 150, height: 92, alignment: .topLeading)
                        .padding(12)
                        .background(
                            ZStack {
                                RoundedRectangle(cornerRadius: 12).fill(Color.grailInk).offset(x: 3, y: 3)
                                RoundedRectangle(cornerRadius: 12).fill(moodColor(mood.id))
                                RoundedRectangle(cornerRadius: 12).stroke(Color.grailInk, lineWidth: 2)
                            }
                        )
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 4).padding(.vertical, 6)
        }
        .listRowSeparator(.hidden)
        .listRowInsets(EdgeInsets(top: 0, leading: 12, bottom: 0, trailing: 12))
    }
}

/// `.refreshable`, or nothing while `off`.
private struct RefreshUnless: ViewModifier {
    let off: Bool
    let action: () async -> Void

    func body(content: Content) -> some View {
        // Always the same view: switching it on the second letter rebuilt the
        // page, the search field lost focus and the keyboard went away.
        content.refreshable { if !off { await action() } }
    }
}

struct MoodView: View {
    let mood: MoodPlaylist
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var playlists: PlaylistStore
    @EnvironmentObject private var connectivity: Connectivity
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        let tracks = mood.items.compactMap { library.track($0.id) }
        let playable = tracks.filter { player.canPlay($0) }
        let name = L("{0} mood", mood.title)
        List {
            Group {
                // As Similar tracks: the card, Play and Shuffle; saving is in ⋯.
                VStack(spacing: 10) {
                    TrackListCard(name: name, tracks: tracks)
                        .padding(.bottom, 8)
                    Text(mood.subtitle).font(.callout).foregroundStyle(.secondary)
                    HStack(spacing: 12) {
                        Button { player.play(playable, startAt: 0, whole: true) } label: {
                            Label(L("Play"), systemImage: "play.fill").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(GrailButtonStyle(prominent: true))
                        Button { player.playShuffled(tracks) } label: {
                            Label(L("Shuffle"), systemImage: "shuffle").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(GrailButtonStyle(prominent: false))
                    }
                    .disabled(playable.isEmpty)
                    .padding(.top, 4)
                }
                .frame(maxWidth: .infinity)
                .listRowSeparator(.hidden)

                ForEach(tracks) { track in
                    TrackRow(track: track)
                        .onTapGesture {
                            if let i = playable.firstIndex(of: track) {
                                player.play(playable, startAt: i, whole: true)
                            } else {
                                player.message = track.isPlayableOnDevice
                                    ? L("Not saved on this phone — connect to the server to stream it")
                                    : L("{0} can't play on iPhone yet", track.format)
                            }
                        }
                }
            }
            .listRowBackground(Color.clear)
        }
        .listStyle(.plain)
        // The same keys as the other pages: Grail's back chip and ⋯ chip.
        .grailHeader(mood.title, leading: {
            Button { dismiss() } label: { Image(systemName: "chevron.left").grailChip() }
                .buttonStyle(.plain)
                .accessibilityLabel(L("Back"))
        }, trailing: {
            Menu {
                if connectivity.isOnline {
                    Button {
                        Task {
                            if let id = await playlists.create(name) {
                                await playlists.add(tracks, to: id)
                            }
                        }
                    } label: {
                        Label(L("Save as playlist"), systemImage: "music.note.list")
                    }
                }
                Button { player.enqueue(playable) } label: {
                    Label(L("Add to queue"), systemImage: "text.append")
                }
            } label: {
                Image(systemName: "ellipsis").grailChip()
            }
            .accessibilityLabel(L("More"))
        })
        .withMiniPlayer()
    }
}

struct DiscoverSectionView: View {
    let sectionID: String
    @EnvironmentObject private var store: DiscoverStore

    var body: some View {
        let section = store.section(sectionID)
        List {
            Group {
                if let section {
                    if let s = section.subtitle { Text(s).font(.footnote).foregroundStyle(.secondary) }
                    ForEach(section.tracks) { CatalogTrackRow(track: $0) }
                }
            }
            // Rows sit on the cream page, not on white.
            .listRowBackground(Color.clear)
        }
        .listStyle(.plain)
        .navigationTitle(section?.title ?? "")
        .navigationBarTitleDisplayMode(.inline)
        .withMiniPlayer()
    }
}

// MARK: Pieces

/// What an artist (or album) from a blocked country shows instead of itself.
struct BlockedView: View {
    let name: String
    /// The server's own words (a setting there).
    var message: String?

    var body: some View {
        VStack(spacing: 14) {
            Spacer()
            Image(systemName: "nosign")
                .font(.system(size: 90, weight: .bold))
                .foregroundStyle(.red)
            Text(message ?? L("This artist is hidden on this server"))
                .font(.title2.bold())
                .multilineTextAlignment(.center)
            Text(name).font(.subheadline).foregroundStyle(.secondary)
            Spacer()
            Spacer()
        }
        .padding(.horizontal, 32)
        .frame(maxWidth: .infinity)
        .navigationBarTitleDisplayMode(.inline)
        .withMiniPlayer()
    }
}

/// Search: what was asked for is from a blocked country.
struct BlockedBanner: View {
    let isAdmin: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(L("Looks like what you're looking for is blocked here.")).font(.subheadline.weight(.semibold))
            if isAdmin {
                NavigationLink { AdminView() } label: {
                    Text(L("Blocked countries are in Server admin → Sources and keys")).font(.footnote).underline()
                }
                .buttonStyle(.plain)
            }
        }
        .foregroundStyle(Color.grailInk)
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(
            ZStack {
                RoundedRectangle(cornerRadius: 12).fill(Color.grailInk).offset(x: 3, y: 3)
                RoundedRectangle(cornerRadius: 12).fill(Color.grailPink)
                RoundedRectangle(cornerRadius: 12).stroke(Color.grailInk, lineWidth: 2)
            }
        )
        .padding(.vertical, 4)
        .listRowSeparator(.hidden)
    }
}

struct Note: View {
    let title: String
    let text: String?

    var body: some View {
        VStack(spacing: 8) {
            Text(title).font(.headline)
            if let text { Text(text).font(.footnote).foregroundStyle(.secondary) }
        }
        .multilineTextAlignment(.center)
        .frame(maxWidth: .infinity)
        .padding(.vertical, 40)
        .listRowSeparator(.hidden)
    }
}

/// A titled part of a page. The title is an ordinary row: a List section header
/// pins to the top, and iOS paints a dark band behind it while rows pass under.
struct PageSection<Content: View>: View {
    let title: String
    var subtitle: String?
    @ViewBuilder let content: () -> Content

    var body: some View {
        SectionHeader(title: title, subtitle: subtitle)
            .listRowSeparator(.hidden)
            .listRowBackground(Color.clear)
        content()
    }
}

/// "Similar artists" at the foot of an artist's or an album's page: the
/// artist's catalog page has them (kept from last time, then fresh).
struct SimilarArtistsSection: View {
    let artist: String
    @EnvironmentObject private var connectivity: Connectivity
    @State private var similar: [CatalogArtist] = []

    var body: some View {
        Group {
            if !similar.isEmpty {
                PageSection(title: L("Similar artists"), subtitle: nil) { ArtistShelf(artists: similar) }
            }
        }
        .task(id: connectivity.isOnline) {
            let name = artist.trimmingCharacters(in: .whitespaces)
            guard !name.isEmpty, name.caseInsensitiveCompare(L("Various Artists")) != .orderedSame else { return }
            if similar.isEmpty { similar = APIClient.shared.keptArtistPage(name)?.info.similar ?? [] }
            if connectivity.isOnline, let page = try? await APIClient.shared.artistPage(name) {
                similar = page.info.similar ?? []
            }
        }
    }
}

/// Small print under a part of a list.
private struct PageFooter: View {
    let text: String
    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text).font(.caption).foregroundStyle(.secondary).listRowSeparator(.hidden)
    }
}

struct SectionHeader: View {
    let title: String
    let subtitle: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(title).font(.grailHand(24)).foregroundStyle(Color.grailText)
            if let subtitle { Text(subtitle).font(.caption).foregroundStyle(.secondary) }
        }
        .textCase(nil)
        .padding(.top, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct RemoteCover: View {
    let url: String?
    var size: CGFloat = 48
    var circle = false
    var corner: CGFloat? = nil

    var body: some View {
        let radius = circle ? size / 2 : corner ?? size * 0.12
        AsyncImage(url: url.flatMap(URL.init(string:))) { image in
            image.resizable().scaledToFill()
        } placeholder: {
            Image(systemName: circle ? "person.fill" : "music.note").foregroundStyle(.secondary)
        }
        .frame(width: size, height: size)
        .background(Color.grailWindow)
        .clipShape(RoundedRectangle(cornerRadius: radius))
        // Ink outline and hard shadow, like covers in the library.
        .overlay(RoundedRectangle(cornerRadius: radius)
            .strokeBorder(Color.grailInk, lineWidth: 1.5))
        .background(RoundedRectangle(cornerRadius: radius)
            .fill(Color.grailInk).offset(x: 2, y: 2))
    }
}

/// Horizontal row of artists (round pictures).
struct ArtistShelf: View {
    let artists: [CatalogArtist]

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            LazyHStack(alignment: .top, spacing: 14) {
                ForEach(artists) { a in
                    NavigationLink(value: Route.artist(a.name)) {
                        VStack(spacing: 6) {
                            RemoteCover(url: a.imageURL, size: 92, circle: true)
                            Text(a.name).font(.caption.weight(.medium)).lineLimit(1)
                            if let b = a.because, !b.isEmpty {
                                Text(L("Like {0}", b.prefix(2).joined(separator: ", ")))
                                    .font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                            } else if a.inLibrary == true {
                                Text(L("In library")).font(.caption2).foregroundStyle(.tint)
                            }
                        }
                        .frame(width: 100)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 2)
        }
        .listRowInsets(EdgeInsets(top: 6, leading: 16, bottom: 6, trailing: 16))
        .listRowSeparator(.hidden)
    }
}

/// Horizontal row of album covers.
struct AlbumShelf: View {
    let albums: [CatalogAlbum]
    @EnvironmentObject private var library: LibraryStore

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            LazyHStack(alignment: .top, spacing: 12) {
                ForEach(albums) { a in
                    let have = libraryHas(library, album: a)
                    NavigationLink(value: Route.catalogAlbum(a)) {
                        VStack(alignment: .leading, spacing: 4) {
                            RemoteCover(url: a.imageURL, size: 132)
                                .overlay(alignment: .bottomTrailing) {
                                    if have { InLibraryMark().font(.title2).padding(6) }
                                }
                            Text(a.name).font(.caption.weight(.medium)).lineLimit(1)
                            Text([a.artist, a.year ?? a.releaseDate.map { String($0.prefix(4)) }]
                                    .compactMap { $0 }.joined(separator: " · "))
                                .font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                        }
                        .frame(width: 132)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 2)
        }
        .listRowInsets(EdgeInsets(top: 6, leading: 16, bottom: 6, trailing: 16))
        .listRowSeparator(.hidden)
    }
}

/// A copy search of this track: going, or how many it found (tap to pick one).
private struct FoundButton: View {
    let search: CopySearch
    let open: () -> Void

    var body: some View {
        Button(action: open) {
            Group {
                if search.running {
                    ProgressView().controlSize(.small)
                } else {
                    Label("\(search.found)", systemImage: "list.bullet").labelStyle(.titleAndIcon)
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(Color.grailInk)
                }
            }
            .padding(.horizontal, 10)
            .frame(height: 30)
            .background(Capsule().fill(Color.grailWindow))
            .overlay(Capsule().strokeBorder(Color.grailInk, lineWidth: 1.5))
            .background(Capsule().fill(Color.grailInk).offset(x: 2, y: 2))
        }
        .buttonStyle(.plain)
        .accessibilityLabel(search.running ? L("Searching for copies") : L("{0} copies found, choose one", search.found))
    }
}

/// Get button / state for one catalog item.
private struct GetButton: View {
    let job: GetJob?
    let action: () -> Void
    /// Offered once Soulseek found nothing (tracks only).
    var youtube: (() -> Void)?
    var choose: (() -> Void)?

    var body: some View {
        switch job?.status ?? "" {
        case "searching":
            ProgressView().controlSize(.small)
        case "queued":
            Image(systemName: "arrow.down.circle.dotted").foregroundStyle(.tint)
        case "already":
            Image(systemName: "checkmark.circle").foregroundStyle(.secondary)
        case "blocked":
            Image(systemName: "nosign").foregroundStyle(.red)
        case "not_found", "failed":
            Menu {
                if let m = job?.message { Text(m) }
                Button(L("Try Soulseek again"), systemImage: "arrow.clockwise", action: action)
                if let choose { Button(L("Choose a copy…"), systemImage: "list.bullet", action: choose) }
                if let youtube {
                    Button(L("Get from YouTube (lower quality)"), systemImage: "play.rectangle", action: youtube)
                }
            } label: {
                Image(systemName: "exclamationmark.circle").foregroundStyle(.orange)
            }
        default:
            Button(action: action) {
                Text(L("Get"))
                    .font(.grailHand(16))
                    .foregroundStyle(Color.grailInk)
                    .padding(.horizontal, 14)
                    .frame(height: 30)
                    .background(Capsule().fill(Color.grailYellow))
                    .overlay(Capsule().strokeBorder(Color.grailInk, lineWidth: 1.5))
                    .background(Capsule().fill(Color.grailInk).offset(x: 2, y: 2))
            }
            .buttonStyle(.plain)
        }
    }
}

/// A catalog track. In the library: tap plays it. Not yet: tap previews,
/// Get downloads the best copy; swipe right picks a copy by hand, swipe
/// left previews.
struct CatalogTrackRow: View {
    let track: CatalogTrack
    /// The list it sits in (an artist's tracks): a track you have plays with
    /// the others you have from it after it, as in the library.
    var queue: [CatalogTrack]? = nil
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var getter: GetStore
    @EnvironmentObject private var preview: PreviewPlayer
    @EnvironmentObject private var router: Router
    @EnvironmentObject private var connectivity: Connectivity
    @State private var choosing = false

    var body: some View {
        // Already downloaded: the library's own row (its menu, swipes, saved mark).
        if let local = libraryMatch(library, title: track.title, artist: track.artist) {
            TrackRow(track: local).onTapGesture { play(local) }
        } else {
            catalogRow
        }
    }

    @ViewBuilder private var catalogRow: some View {
        let local = libraryMatch(library, title: track.title, artist: track.artist)
        let previewing = preview.playingID == track.id
        HStack(spacing: 12) {
            ZStack {
                RemoteCover(url: track.coverURL)
                if previewing || preview.loadingID == track.id {
                    Color.black.opacity(0.45).clipShape(RoundedRectangle(cornerRadius: 6))
                    if previewing {
                        Image(systemName: "waveform").foregroundStyle(.white)
                            .symbolEffect(.variableColor.iterative)
                    } else {
                        ProgressView().tint(.white).controlSize(.small)
                    }
                }
            }
            .frame(width: 48, height: 48)
            VStack(alignment: .leading, spacing: 2) {
                Text(track.title).font(.grailHand(18)).foregroundStyle(Color.grailText).lineLimit(1)
                    .foregroundStyle(previewing ? AnyShapeStyle(.tint) : AnyShapeStyle(.primary))
                Text([track.artist, track.album].compactMap { $0 }.joined(separator: " · "))
                    .font(.caption).foregroundStyle(.secondary).lineLimit(1)
                if let r = track.reason, !r.isEmpty {
                    Text(r).font(.caption2).foregroundStyle(.tertiary).lineLimit(1)
                }
            }
            Spacer(minLength: 4)
            if let local {
                Button { play(local) } label: { Image(systemName: "play.circle.fill").font(.title2) }
                    .buttonStyle(.borderless)
            } else if connectivity.isOnline {
                if let s = getter.search(for: GetStore.key(track: track)), s.running || s.found > 0 {
                    FoundButton(search: s) { choosing = true }
                }
                GetButton(job: getter.job(for: GetStore.key(track: track)),
                          action: { getter.get(track) },
                          youtube: getter.youtubeAllowed ? { getter.get(track, youtube: true) } : nil,
                          choose: { choosing = true })
            }
        }
        .contentShape(Rectangle())
        .onTapGesture {
            if let local { play(local) } else if connectivity.isOnline { preview.toggle(track) }
        }
        .swipeActions(edge: .leading, allowsFullSwipe: true) {
            if local == nil && connectivity.isOnline {
                Button { choosing = true } label: { Label(L("Choose copy"), systemImage: "arrow.down.to.line") }
                    .tint(.accentColor)
            }
        }
        .swipeActions(edge: .trailing, allowsFullSwipe: true) {
            if local == nil && connectivity.isOnline {
                Button { preview.toggle(track) } label: {
                    Label(previewing ? L("Stop") : L("Preview"), systemImage: previewing ? "stop.fill" : "play.fill")
                }
                .tint(.purple)
            }
        }
        .contextMenu {
            if local == nil && connectivity.isOnline {
                Button { getter.get(track) } label: { Label(L("Get best copy"), systemImage: "arrow.down.circle") }
                Button { choosing = true } label: { Label(L("Choose a copy…"), systemImage: "list.bullet") }
                Button { preview.toggle(track) } label: { Label(L("Preview"), systemImage: "play") }
            }
            GoToArtists(credit: track.artist, title: track.title)
            if let album = track.catalogAlbum {
                Button { router.go(.catalogAlbum(album)) } label: { Label(L("Go to album"), systemImage: "square.stack") }
            }
        }
        .sheet(isPresented: $choosing) { SourcePickerView(track: track).grailSheet() }
    }

    private func play(_ t: Track) {
        preview.stop(resume: false)
        guard player.canPlay(t) else {
            player.message = t.isPlayableOnDevice ? L("Not saved on this phone — connect to the server to stream it")
                                                  : L("{0} can't play on iPhone yet", t.format)
            return
        }
        var owned: [Track] = []
        for c in queue ?? [] {
            if let m = libraryMatch(library, title: c.title, artist: c.artist), player.canPlay(m),
               !owned.contains(where: { $0.id == m.id }) { owned.append(m) }
        }
        if let i = owned.firstIndex(where: { $0.id == t.id }) { player.play(owned, startAt: i) }
        else { player.play([t], startAt: 0) }
    }
}

struct CatalogAlbumRow: View {
    let album: CatalogAlbum
    @EnvironmentObject private var library: LibraryStore

    var body: some View {
        let have = libraryHas(library, album: album)
        HStack(spacing: 12) {
            RemoteCover(url: album.imageURL, size: 56)
                .opacity(have ? 1 : 0.55)
                .overlay(alignment: .bottomTrailing) {
                    if have { InLibraryMark().font(.body).offset(x: 5, y: 5) }
                }
            VStack(alignment: .leading, spacing: 2) {
                Text(album.name).lineLimit(1).foregroundStyle(have ? .primary : .secondary)
                Text([album.artist, album.recordType.map(recordTypeName),
                      album.year ?? album.releaseDate.map { String($0.prefix(4)) },
                      album.trackCount.map { L("{0} tracks", $0) }]
                        .compactMap { $0 }.joined(separator: " · "))
                    .font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
        }
    }
}

struct CatalogArtistRow: View {
    let artist: CatalogArtist
    @EnvironmentObject private var library: LibraryStore

    var body: some View {
        let have = libraryTracks(library, artist: artist.name).count
        HStack(spacing: 12) {
            RemoteCover(url: artist.imageURL, size: 52, circle: true)
            VStack(alignment: .leading, spacing: 2) {
                Text(artist.name).lineLimit(1)
                Text([artist.fans.map { L("{0} fans", formatCount($0)) },
                      artist.albums.map { L("{0} albums", $0) },
                      have > 0 ? L("{0} in library", have) : nil]
                        .compactMap { $0 }.joined(separator: " · "))
                    .font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
        }
    }
}

func formatCount(_ n: Int) -> String {
    switch n {
    case 1_000_000...: return String(format: "%.1fM", Double(n) / 1_000_000)
    case 1_000...: return String(format: "%.0fK", Double(n) / 1_000)
    default: return "\(n)"
    }
}

// MARK: Artist page

struct ArtistPageView: View {
    let name: String

    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var connectivity: Connectivity
    @EnvironmentObject private var router: Router
    @State private var page: ArtistPage?
    @State private var failed: String?
    @State private var bioOpen = false

    var body: some View {
        if page?.blocked == true {
            BlockedView(name: page?.info.name ?? name, message: page?.message)
        } else {
            content
        }
    }

    private var content: some View {
        let mine = libraryTracks(library, artist: name)
        let fans = page?.info.fans ?? 0
        return List {
            Group {
                VStack(spacing: 8) {
                    ArtistPass(name: page?.info.name ?? name,
                               line: fans > 0 ? L("{0} fans", formatCount(fans)) : "",
                               photoURL: page?.info.imageURL, fallback: mine.first)
                        .padding(.bottom, 6)
                    if let tags = page?.info.tags, !tags.isEmpty {
                        Text(tags.prefix(4).joined(separator: " · ")).font(.caption).foregroundStyle(.secondary)
                    }
                    if !mine.isEmpty {
                        HStack(spacing: 12) {
                            Button {
                                let p = mine.filter { player.canPlay($0) }
                                if !p.isEmpty { player.play(p, startAt: 0, whole: true) }
                            } label: { Label(L("Play"), systemImage: "play.fill").frame(maxWidth: .infinity) }
                            .buttonStyle(GrailButtonStyle(prominent: true))
                            Button { player.playShuffled(mine) } label: {
                                Label(L("Shuffle"), systemImage: "shuffle").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(GrailButtonStyle(prominent: false))
                        }
                        .padding(.top, 4)
                        Button { router.go(.libraryArtist(name)) } label: {
                            HStack(spacing: 6) {
                                Text(L("{0} tracks in your library", mine.count))
                                Image(systemName: "chevron.right").font(.system(size: 10, weight: .bold))
                            }
                            .font(.grailHand(16))
                            .foregroundStyle(Color.grailText)
                            .frame(minHeight: 36)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                }
                .frame(maxWidth: .infinity)
                .listRowSeparator(.hidden)
    
                if let bio = page?.info.bio, !bio.isEmpty {
                    Text(bio).font(.footnote).foregroundStyle(.secondary)
                        .lineLimit(bioOpen ? nil : 4)
                        .onTapGesture { withAnimation { bioOpen.toggle() } }
                }
    
                if page == nil && failed == nil && connectivity.isOnline {
                    HStack { Spacer(); ProgressView(); Spacer() }.listRowSeparator(.hidden)
                } else if let failed {
                    Note(title: L("Artist page is unavailable"), text: failed)
                    Button(L("Try again")) { Task { await load() } }
                        .frame(maxWidth: .infinity).listRowSeparator(.hidden)
                } else if !connectivity.isOnline && page == nil {
                    Note(title: L("Offline"), text: L("The artist page comes from the server. Your tracks are above."))
                }
    
                if let page {
                    if !page.topTracks.isEmpty {
                        PageSection(title: L("Popular"), subtitle: nil) {
                            ForEach(page.topTracks) { CatalogTrackRow(track: $0, queue: page.topTracks) }
                            NavigationLink(value: Route.artistTracks(page.info.name)) {
                                Text(L("All tracks")).foregroundStyle(.tint)
                            }
                        }
                    }
                    if !page.topAlbums.isEmpty {
                        PageSection(title: L("Albums"), subtitle: nil) {
                            AlbumShelf(albums: page.topAlbums)
                            NavigationLink(value: Route.artistAlbums(page.info.name)) {
                                Text(L("All albums and singles")).foregroundStyle(.tint)
                            }
                        }
                    }
                    if let similar = page.info.similar, !similar.isEmpty {
                        PageSection(title: L("Similar artists"), subtitle: nil) { ArtistShelf(artists: similar) }
                    }
                }
            }
            // Rows sit on the cream page, not on white.
            .listRowBackground(Color.clear)
        }
        .listStyle(.plain)
        .navigationBarTitleDisplayMode(.inline)
        .task(id: connectivity.isOnline) {
            // The page as last seen shows at once; a fresh one replaces it.
            if page == nil { page = APIClient.shared.keptArtistPage(name) }
            await load()
        }
        .refreshable { await load() }
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                if connectivity.isOnline {
                    Menu { ArtistBlockButtons(name: page?.info.name ?? name) } label: {
                        Image(systemName: "ellipsis.circle")
                    }
                }
            }
        }
        .withMiniPlayer()
    }

    private func load() async {
        guard connectivity.isOnline else { return }
        do {
            page = try await APIClient.shared.artistPage(name)
            failed = nil
        } catch {
            // A page on screen stays; the error only when there is nothing to show.
            if page == nil { failed = error.localizedDescription }
        }
    }
}

/// Everything an artist released, newest first, grouped by kind.
struct ArtistAlbumsView: View {
    let name: String
    @EnvironmentObject private var connectivity: Connectivity
    @State private var albums: [CatalogAlbum]?
    @State private var failed: String?

    var body: some View {
        let all = albums ?? []
        let groups: [(String, [CatalogAlbum])] = [
            (L("Albums"), all.filter { ($0.recordType ?? "album") == "album" }),
            (L("EPs"), all.filter { $0.recordType == "ep" }),
            (L("Singles"), all.filter { $0.recordType == "single" }),
            (L("Other"), all.filter { !["album", "ep", "single"].contains($0.recordType ?? "album") }),
        ].filter { !$0.1.isEmpty }
        List {
            Group {
                if albums == nil && failed == nil {
                    HStack { Spacer(); ProgressView(); Spacer() }.listRowSeparator(.hidden)
                } else if let failed, albums == nil {
                    Note(title: L("Unavailable right now"), text: failed)
                }
                ForEach(groups, id: \.0) { title, list in
                    PageSection(title: title, subtitle: nil) {
                        ForEach(list) { a in
                            NavigationLink(value: Route.catalogAlbum(a)) { CatalogAlbumRow(album: a) }
                        }
                    }
                }
            }
            // Rows sit on the cream page, not on white.
            .listRowBackground(Color.clear)
        }
        .listStyle(.plain)
        .navigationTitle(name)
        .navigationBarTitleDisplayMode(.inline)
        .task(id: connectivity.isOnline) {
            if albums == nil { albums = APIClient.shared.keptArtistAlbums(name) }
            await load()
        }
        .refreshable { await load() }
        .withMiniPlayer()
    }

    private func load() async {
        guard connectivity.isOnline else { return }
        do {
            albums = try await APIClient.shared.artistAlbums(name)
                .sorted { ($0.releaseDate ?? $0.year ?? "") > ($1.releaseDate ?? $1.year ?? "") }
            failed = nil
        } catch {
            if albums == nil { failed = error.localizedDescription }
        }
    }
}

/// All of an artist's tracks from the catalog.
struct ArtistTracksView: View {
    let name: String
    @EnvironmentObject private var connectivity: Connectivity
    @State private var tracks: [CatalogTrack]?
    @State private var failed: String?

    var body: some View {
        List {
            Group {
                if tracks == nil && failed == nil {
                    HStack { Spacer(); ProgressView(); Spacer() }.listRowSeparator(.hidden)
                } else if let failed, tracks == nil {
                    Note(title: L("Unavailable right now"), text: failed)
                }
                ForEach(tracks ?? []) { CatalogTrackRow(track: $0, queue: tracks) }
            }
            // Rows sit on the cream page, not on white.
            .listRowBackground(Color.clear)
        }
        .listStyle(.plain)
        .navigationTitle(name)
        .navigationBarTitleDisplayMode(.inline)
        .task(id: connectivity.isOnline) {
            if tracks == nil { tracks = APIClient.shared.keptArtistTracks(name) }
            await load()
        }
        .refreshable { await load() }
        .withMiniPlayer()
    }

    private func load() async {
        guard connectivity.isOnline else { return }
        do {
            tracks = try await APIClient.shared.artistTracks(name)
            failed = nil
        } catch {
            if tracks == nil { failed = error.localizedDescription }
        }
    }
}

// MARK: Catalog album

struct CatalogAlbumView: View {
    let album: CatalogAlbum

    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var getter: GetStore
    @EnvironmentObject private var preview: PreviewPlayer
    @EnvironmentObject private var connectivity: Connectivity
    @EnvironmentObject private var router: Router
    @State private var detail: CatalogAlbumDetail?
    @State private var failed = false
    @State private var choosing = false

    var body: some View {
        if detail?.blocked == true {
            BlockedView(name: album.artist, message: detail?.message)
        } else {
            content
        }
    }

    private var content: some View {
        let entries = detail?.tracks ?? []
        let local = entries.map { libraryMatch(library, title: $0.title, artist: $0.artist ?? album.artist) }
        let have = local.compactMap { $0 }
        return List {
            Group {
                VStack(spacing: 10) {
                    AlbumHero(title: album.name, artist: album.artist,
                              line: [album.year ?? album.releaseDate.map { String($0.prefix(4)) },
                                     album.recordType.map(recordTypeName),
                                     entries.isEmpty ? nil : L("{0} of {1} in the library", have.count, entries.count)]
                                .compactMap { $0 }.joined(separator: " · "),
                              tracks: have,
                              openArtist: { router.go(.artist(album.artist)) }) { side in
                        RemoteCover(url: detail?.imageURL ?? album.imageURL, size: side, corner: 0)
                    }
                    HStack(spacing: 12) {
                        if !have.isEmpty {
                            Button {
                                let playable = have.filter { player.canPlay($0) }
                                if !playable.isEmpty { player.play(playable, startAt: 0, whole: true) }
                            } label: { Label(L("Play"), systemImage: "play.fill").frame(maxWidth: .infinity) }
                            .buttonStyle(GrailButtonStyle(prominent: false))
                        }
                        if have.count < max(entries.count, 1) && connectivity.isOnline {
                            getAlbumButton
                        }
                    }
                    .padding(.top, 4)
                }
                .frame(maxWidth: .infinity)
                .listRowSeparator(.hidden)
    
                if detail == nil && !failed {
                    HStack { Spacer(); ProgressView(); Spacer() }
                } else if failed {
                    Text(L("The tracklist is unavailable right now")).foregroundStyle(.secondary)
                }
                ForEach(Array(entries.enumerated()), id: \.offset) { i, e in
                    AlbumEntryRow(entry: e, index: i, album: album, cover: detail?.imageURL ?? album.imageURL,
                                  local: local[i], albumTracks: have)
                }
                SimilarArtistsSection(artist: album.artist)
            }
            // Rows sit on the cream page, not on white.
            .listRowBackground(Color.clear)
        }
        .listStyle(.plain)
        .navigationBarTitleDisplayMode(.inline)
        .task(id: connectivity.isOnline) {
            if detail == nil { detail = APIClient.shared.keptCatalogAlbum(album) }
            await loadDetail()
        }
        .refreshable { await loadDetail() }
        .sheet(isPresented: $choosing) { AlbumCopyPicker(album: album).grailSheet() }
        .withMiniPlayer()
    }

    private func loadDetail() async {
        guard connectivity.isOnline else { return }
        do {
            detail = try await APIClient.shared.catalogAlbum(album)
            failed = false
        } catch {
            if detail == nil { failed = true }
        }
    }

    @ViewBuilder private var getAlbumButton: some View {
        let job = getter.job(for: GetStore.key(album: album))
        // Only a running search locks it: once queued, another copy or the
        // missing tracks can still be asked for (a person may never send).
        let busy = job?.status == "searching"
        Menu {
            Button { getter.get(album) } label: { Label(L("Best copy"), systemImage: "sparkles") }
            Button { choosing = true } label: { Label(L("Choose a copy…"), systemImage: "list.bullet") }
        } label: {
            Group {
                switch job?.status ?? "" {
                case "searching": Label(L("Looking…"), systemImage: "magnifyingglass")
                case "queued": Label(L("Downloading"), systemImage: "arrow.down.circle.dotted")
                case "already": Label(L("In library"), systemImage: "checkmark")
                case "blocked": Label(L("Blocked"), systemImage: "nosign")
                case "not_found", "failed": Label(L("Try again"), systemImage: "arrow.clockwise")
                default: Label(L("Get album"), systemImage: "arrow.down.circle")
                }
            }
            // One line: a long translation ("Отримати альбом") shrinks a
            // little rather than wrapping off-centre beside Play.
            .labelStyle(.titleAndIcon)
            .lineLimit(1)
            .minimumScaleFactor(0.7)
            .frame(maxWidth: .infinity)
        } primaryAction: {
            getter.get(album)
        }
        .buttonStyle(.borderedProminent)
        .disabled(busy)
    }
}

/// "album" / "single" / "ep" / "compile" from the catalog, as words.
func recordTypeName(_ kind: String) -> String {
    switch kind {
    case "album": return L("Album")
    case "single": return L("Single")
    case "ep": return L("EP")
    case "compile", "compilation": return L("Compilation")
    default: return kind.capitalized
    }
}

/// One line of a catalog album's tracklist.
private struct AlbumEntryRow: View {
    let entry: CatalogAlbumDetail.Entry
    let index: Int
    let album: CatalogAlbum
    let cover: String?
    let local: Track?
    let albumTracks: [Track]

    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var getter: GetStore
    @EnvironmentObject private var preview: PreviewPlayer
    @EnvironmentObject private var connectivity: Connectivity
    @State private var choosing = false

    var body: some View {
        let asTrack = CatalogTrack(title: entry.title, artist: entry.artist ?? album.artist, album: album.name,
                                   albumID: album.deezerID, duration: entry.duration, coverURL: cover)
        let previewing = preview.playingID == asTrack.id
        HStack(spacing: 12) {
            Text("\(entry.rank ?? index + 1)").font(.grailHand(16))
                .foregroundStyle(Color.grailPink).frame(width: 24, alignment: .trailing)
            Text(entry.title).font(.grailHand(18)).lineLimit(1)
                .foregroundStyle(previewing ? AnyShapeStyle(.tint)
                                 : local == nil ? AnyShapeStyle(.secondary) : AnyShapeStyle(Color.grailText))
            Spacer()
            if previewing {
                Image(systemName: "waveform").foregroundStyle(.tint).symbolEffect(.variableColor.iterative)
            } else if preview.loadingID == asTrack.id {
                ProgressView().controlSize(.small)
            }
            if local != nil { Image(systemName: "checkmark").font(.caption).foregroundStyle(.tint) }
            if let d = entry.duration { Text(formatTime(d)).font(.grailHand(14)).foregroundStyle(.secondary) }
        }
        .contentShape(Rectangle())
        .onTapGesture {
            if let local {
                preview.stop(resume: false)
                let playable = albumTracks.filter { player.canPlay($0) }
                player.play(playable, startAt: playable.firstIndex(of: local) ?? 0)
            } else if connectivity.isOnline {
                preview.toggle(asTrack)
            }
        }
        .swipeActions(edge: .leading, allowsFullSwipe: true) {
            // In the library: the same as a library row, play it next.
            if let local, player.canPlay(local) {
                Button { player.playNext(local) } label: {
                    Label(L("Play next"), systemImage: "text.line.first.and.arrowtriangle.forward")
                }
                .tint(.indigo)
            } else if local == nil && connectivity.isOnline {
                Button { choosing = true } label: { Label(L("Choose copy"), systemImage: "arrow.down.to.line") }
                    .tint(.accentColor)
            }
        }
        .swipeActions(edge: .trailing, allowsFullSwipe: true) {
            if let local, player.canPlay(local) {
                Button { player.enqueue([local]) } label: { Label(L("Add to queue"), systemImage: "text.append") }
                    .tint(Color.grailShell)
            } else if local == nil && connectivity.isOnline {
                Button { preview.toggle(asTrack) } label: {
                    Label(previewing ? L("Stop") : L("Preview"), systemImage: previewing ? "stop.fill" : "play.fill")
                }
                .tint(.purple)
            }
        }
        .contextMenu {
            if let local {
                TrackMenu(track: local)
            } else if connectivity.isOnline {
                Button { getter.get(asTrack) } label: { Label(L("Get best copy"), systemImage: "arrow.down.circle") }
                Button { choosing = true } label: { Label(L("Choose a copy…"), systemImage: "list.bullet") }
            }
        }
        .sheet(isPresented: $choosing) { SourcePickerView(track: asTrack).grailSheet() }
    }
}

// MARK: Picking a copy by hand

/// Every copy Soulseek and YouTube have of a track; tap one to download it.
struct SourcePickerView: View {
    let track: CatalogTrack

    @EnvironmentObject private var getter: GetStore
    @EnvironmentObject private var player: LocalPlayer
    @Environment(\.dismiss) private var dismiss
    @State private var busy: Int?

    // The search lives in GetStore: closing this sheet doesn't stop it.
    private var search: CopySearch? { getter.search(for: GetStore.key(track: track)) }
    private var results: [SourceResult]? { search?.results }
    private var failed: String? { search?.failed }

    var body: some View {
        NavigationStack {
            List {
                if results == nil && failed == nil {
                    VStack(spacing: 10) {
                        ProgressView()
                        Text(L("Searching Soulseek and YouTube… up to a minute"))
                            .font(.footnote).foregroundStyle(.secondary)
                        Text(L("You can close this: the search keeps going, and its results wait under Downloads (↓ at the top)."))
                            .font(.caption).foregroundStyle(.secondary).multilineTextAlignment(.center)
                    }
                    .frame(maxWidth: .infinity).padding(.vertical, 40).listRowSeparator(.hidden)
                } else if let failed {
                    Note(title: L("Search failed"), text: failed)
                    Button(L("Try again")) { getter.searchCopies(track) }.frame(maxWidth: .infinity)
                } else if results?.isEmpty == true {
                    Note(title: L("Nothing found"), text: L("Neither Soulseek nor YouTube has it right now."))
                }
                let all = results ?? []
                let soulseek = all.filter { $0.source != "youtube" }
                let youtube = all.filter { $0.source == "youtube" }
                if !soulseek.isEmpty {
                    Section("Soulseek") { ForEach(soulseek) { row($0) } }
                }
                if !youtube.isEmpty {
                    Section {
                        ForEach(youtube) { row($0) }
                    } header: {
                        Text("YouTube")
                    } footer: {
                        Text(L("Sound from a video, re-encoded: lower quality than a real copy."))
                    }
                }
            }
            .navigationTitle(track.title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button(L("Close")) { dismiss() } } }
            .task { getter.searchCopies(track) }
            .onAppear { getter.watching = GetStore.key(track: track) }
            .onDisappear { getter.watching = nil }
        }
    }

    private func row(_ r: SourceResult) -> some View {
        Button {
            busy = r.id
            Task {
                do {
                    player.message = try await APIClient.shared.download(r)
                    getter.picked(GetStore.key(track: track))
                    await getter.refresh()
                    dismiss()
                } catch {
                    player.message = error.localizedDescription
                }
                busy = nil
            }
        } label: {
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 6) {
                        FormatBadge(format: r.format)
                        Text(qualityText(r)).font(.caption).foregroundStyle(.secondary)
                    }
                    Text(r.fileName ?? r.title).font(.subheadline).lineLimit(2).foregroundStyle(.primary)
                    Text([r.source == "youtube" ? "YouTube" : r.peer,
                          r.wording,
                          r.duration.map { formatTime($0) },
                          r.sizeMB.map { String(format: "%.1f MB", $0) },
                          r.availability]
                            .compactMap { $0 }.joined(separator: " · "))
                        .font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                }
                Spacer()
                if busy == r.id {
                    ProgressView()
                } else {
                    VStack(alignment: .trailing, spacing: 2) {
                        Text("\(r.score)").font(.caption.monospacedDigit().bold())
                            .foregroundStyle(r.score >= 70 ? Color.green : r.score >= 40 ? Color.orange : Color.secondary)
                        if let c = r.confidence { Text(L(c.prefix(1).uppercased() + c.dropFirst())).font(.caption2).foregroundStyle(.secondary) }
                    }
                }
            }
        }
        .disabled(busy != nil)
    }

    private func qualityText(_ r: SourceResult) -> String {
        var parts: [String] = []
        if let b = r.bitDepth, let s = r.sampleRate {
            parts.append("\(b)-bit/\(String(format: "%g", Double(s) / 1000)) kHz")
        } else if let b = r.bitrate {
            parts.append("\(b) kbps")
        }
        if r.quality > 0 { parts.append(String(repeating: "★", count: min(r.quality, 5))) }
        return parts.joined(separator: " ")
    }
}

private struct FormatBadge: View {
    let format: String

    var body: some View {
        Text(format.isEmpty ? "?" : format)
            .font(.caption.bold())
            .padding(.horizontal, 6).padding(.vertical, 2)
            .background(format.uppercased() == "FLAC" ? Color.green.opacity(0.2) : Color.secondary.opacity(0.15),
                        in: Capsule())
    }
}

/// Copies of an album on Soulseek (peers' folders); tap one to download it.
struct AlbumCopyPicker: View {
    let album: CatalogAlbum

    @EnvironmentObject private var getter: GetStore
    @EnvironmentObject private var player: LocalPlayer
    @Environment(\.dismiss) private var dismiss
    @State private var busy: Int?

    private var search: CopySearch? { getter.search(for: GetStore.key(album: album)) }
    private var copies: [AlbumCopy]? { search?.copies }
    private var failed: String? { search?.failed }

    var body: some View {
        NavigationStack {
            List {
                if copies == nil && failed == nil {
                    VStack(spacing: 10) {
                        ProgressView()
                        Text(L("Searching Soulseek… up to a minute")).font(.footnote).foregroundStyle(.secondary)
                        Text(L("You can close this: the search keeps going, and its results wait under Downloads (↓ at the top)."))
                            .font(.caption).foregroundStyle(.secondary).multilineTextAlignment(.center)
                    }
                    .frame(maxWidth: .infinity).padding(.vertical, 40).listRowSeparator(.hidden)
                } else if let failed {
                    Note(title: L("Search failed"), text: failed)
                    Button(L("Try again")) { getter.searchCopies(album) }.frame(maxWidth: .infinity)
                } else if copies?.isEmpty == true {
                    Note(title: L("No copies right now"), text: L("Nobody on Soulseek shares this album at the moment."))
                }
                ForEach(copies ?? []) { c in
                    Button { take(c) } label: { copyRow(c) }
                        .disabled(busy != nil)
                }
            }
            .navigationTitle(album.name)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button(L("Close")) { dismiss() } } }
            .task {
                getter.searchCopies(album)
            }
            .onAppear { getter.watching = GetStore.key(album: album) }
            .onDisappear { getter.watching = nil }
        }
    }

    private func copyRow(_ c: AlbumCopy) -> some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    FormatBadge(format: c.format)
                    if let m = c.matched, let e = c.expected {
                        Text(c.exact ? L("Exact tracklist") : L("{0} of {1} tracks", m, e))
                            .font(.caption).foregroundStyle(c.exact || m == e ? Color.green : Color.orange)
                    } else {
                        Text(L("{0} files", c.trackCount)).font(.caption).foregroundStyle(.secondary)
                    }
                }
                Text(c.folderName).font(.subheadline).lineLimit(2).foregroundStyle(.primary)
                Text([c.username, String(format: "%.0f MB", c.sizeMB), c.availability]
                        .compactMap { $0 }.joined(separator: " · "))
                    .font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                if !c.missing.isEmpty {
                    Text(L("Missing: {0}", c.missing.prefix(3).joined(separator: ", ") + (c.missing.count > 3 ? "…" : "")))
                        .font(.caption2).foregroundStyle(.orange).lineLimit(1)
                }
            }
            Spacer()
            if busy == c.id { ProgressView() }
        }
    }

    private func take(_ c: AlbumCopy) {
        busy = c.id
        Task {
            do {
                let year = album.year ?? album.releaseDate.map { String($0.prefix(4)) }
                player.message = try await APIClient.shared.download(c, artist: album.artist, album: album.name, year: year)
                getter.picked(GetStore.key(album: album))
                await getter.refresh()
                dismiss()
            } catch {
                player.message = error.localizedDescription
            }
            busy = nil
        }
    }
}

// MARK: Server downloads

/// Searches still open (pick a copy from them) and Gets in progress on top,
/// then what the server is downloading (everyone's, like the web's queue).
struct DownloadsView: View {
    @EnvironmentObject fileprivate var getter: GetStore
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var player: LocalPlayer
    @State fileprivate var openTrack: CatalogTrack?
    @State fileprivate var openAlbum: CatalogAlbum?

    @Environment(\.dismiss) private var dismiss
    @State private var showAllDone = false
    @State private var confirmClear = false
    /// The failed download whose choices are open.
    @State private var acting: DownloadItem?

    private var active: [DownloadItem] { getter.queue.filter(\.isActive) }
    /// Active downloads, the tracks of one album together.
    private var activeGroups: [[DownloadItem]] {
        var order: [String] = [], groups: [String: [DownloadItem]] = [:]
        for item in active {
            // One copy a group: the same album from two people is two.
            let key = item.album.map { "\(item.artist ?? "")\u{1F}\($0)\u{1F}\(item.person ?? "")" } ?? "#\(item.id)"
            if groups[key] == nil { order.append(key) }
            groups[key, default: []].append(item)
        }
        return order.compactMap { groups[$0] }
    }
    /// The library's track a finished download became (by what was asked
    /// for, else by the file's own title and artist).
    private func inLibrary(_ item: DownloadItem) -> Track? {
        guard item.status == "completed" || item.status == "done" else { return nil }
        let t = item.asTrack
        return libraryMatch(library, title: t.title, artist: t.artist)
    }

    /// Plays a finished download, then the ones after it in the list.
    private func playDone(_ item: DownloadItem) {
        let list = done.compactMap { d in inLibrary(d).map { (d.id, $0) } }
        guard let at = list.firstIndex(where: { $0.0 == item.id }) else { return }
        let tracks = list.map(\.1).filter { player.canPlay($0) }
        guard let start = tracks.firstIndex(where: { $0.id == list[at].1.id }) else { return }
        player.play(tracks, startAt: start)
    }

    /// Cancels the album's downloads and opens its page with the copy picker.
    fileprivate func anotherAlbumCopy(_ items: [DownloadItem]) {
        Task {
            await getter.cancel(items)
            let first = items[0]
            openAlbum = CatalogAlbum(name: first.album ?? "", artist: first.artist ?? "", deezerID: nil,
                                     imageURL: nil, recordType: nil, trackCount: nil, year: nil)
        }
    }
    /// The waiting download whose choices are open.
    @State fileprivate var actingActive: DownloadItem?
    /// The album being downloaded whose choices are open.
    @State fileprivate var actingAlbum: [DownloadItem]?
    private var failed: [DownloadItem] { getter.queue.filter { $0.status == "failed" }.reversed() }
    private var done: [DownloadItem] { getter.queue.filter { !$0.isActive && $0.status != "failed" }.reversed() }
    private var canClear: Bool { !failed.isEmpty || !done.isEmpty || getter.searches.contains { !$0.running } }

    private var gets: [(key: String, job: GetJob)] {
        getter.jobs.filter { !$0.value.isDone }.map { ($0.key, $0.value) }.sorted { $0.key < $1.key }
    }

    @ViewBuilder private var activeSection: some View {
            if !active.isEmpty {
                PageSection(title: L("Downloading"), subtitle: L("Tap one to cancel it or choose another copy")) {
                    ForEach(activeGroups, id: \.first!.id) { group in
                        if group.count > 1 {
                            Button { actingAlbum = group } label: {
                                AlbumDownloadHeader(items: group).contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                                Button(role: .destructive) { Task { await getter.cancel(group) } } label: {
                                    Label(L("Cancel the album"), systemImage: "xmark")
                                }
                            }
                            .swipeActions(edge: .leading) {
                                Button { anotherAlbumCopy(group) } label: {
                                    Label(L("Another copy"), systemImage: "person.2")
                                }
                                .tint(Color.grailPink)
                            }
                        }
                        ForEach(group) { item in
                            Button { actingActive = item } label: {
                                DownloadRow(item: item, inAlbum: group.count > 1).contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .padding(.leading, group.count > 1 ? 34 : 0)
                            .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                                Button(role: .destructive) { Task { await getter.cancel([item]) } } label: {
                                    Label(L("Cancel"), systemImage: "xmark")
                                }
                            }
                            .swipeActions(edge: .leading) {
                                if item.waitingOn != nil {
                                    Button { getter.elsewhere(item) } label: {
                                        Label(L("Another copy"), systemImage: "person.2")
                                    }
                                    .tint(Color.grailPink)
                                }
                            }
                        }
                    }
                }
            }
    }

    var body: some View {
        List {
            Group {
                if !getter.searches.isEmpty {
                    PageSection(title: L("Searches"), subtitle: L("Tap one to pick a copy")) {
                        ForEach(getter.searches) { s in
                            Button {
                                if let t = s.track { openTrack = t } else if let a = s.album { openAlbum = a }
                            } label: {
                                HStack(spacing: 12) {
                                    Image(systemName: s.album != nil ? "square.stack" : "music.note")
                                        .foregroundStyle(.secondary).frame(width: 22)
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(s.title).lineLimit(1).foregroundStyle(.primary)
                                        Text(s.artist).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                                    }
                                    Spacer()
                                    if s.running {
                                        ProgressView()
                                    } else if s.failed != nil {
                                        Text(L("Failed")).font(.caption).foregroundStyle(.red)
                                    } else if s.found == 0 {
                                        Text(L("Nothing found")).font(.caption).foregroundStyle(.secondary)
                                    } else {
                                        Text(L("{0} found", s.found)).font(.caption.weight(.semibold)).foregroundStyle(.tint)
                                        Image(systemName: "chevron.right").font(.caption).foregroundStyle(.tertiary)
                                    }
                                }
                            }
                            .swipeActions {
                                Button(role: .destructive) { getter.forget(s) } label: { Label(L("Remove"), systemImage: "xmark") }
                            }
                        }
                    }
                }
    
                if !gets.isEmpty {
                    PageSection(title: L("Looking for the best copy")) {
                        ForEach(gets, id: \.key) { g in
                            HStack(spacing: 12) {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(getter.labels[g.key] ?? "—").lineLimit(1)
                                    Text(g.job.message ?? L("Searching…")).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                                }
                                Spacer()
                                ProgressView()
                            }
                        }
                    }
                }
    
                activeSection

                if !failed.isEmpty {
                    PageSection(title: L("Failed"), subtitle: L("Tap one to try again or find it at someone else")) {
                        ForEach(failed) { item in
                            Button { acting = item } label: {
                                DownloadRow(item: item, looking: getter.isLookingElsewhere(item))
                                    .contentShape(Rectangle())
                            }
                                .buttonStyle(.plain)
                                .disabled(getter.isLookingElsewhere(item))
                                .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                                    Button(role: .destructive) { Task { await getter.remove(item) } } label: {
                                        Label(L("Remove"), systemImage: "xmark")
                                    }
                                }
                                .swipeActions(edge: .leading) {
                                    Button { Task { await getter.retry(item) } } label: {
                                        Label(L("Retry"), systemImage: "arrow.clockwise")
                                    }
                                    .tint(Color.grailShell)
                                    Button { getter.elsewhere(item) } label: {
                                        Label(L("Someone else"), systemImage: "person.2")
                                    }
                                    .tint(Color.grailPink)
                                }
                        }
                        if failed.count > 1 {
                            Button(L("Find all {0} at someone else", failed.count)) {
                                for item in failed where item.isSoulseek { getter.elsewhere(item) }
                            }
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(Color.grailText)
                        }
                    }
                }

                if !done.isEmpty {
                    PageSection(title: L("Done")) {
                        ForEach(showAllDone ? done : Array(done.prefix(5))) { item in
                            Button { playDone(item) } label: {
                                DownloadRow(item: item, playable: inLibrary(item) != nil).contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                                .swipeActions {
                                    Button(role: .destructive) { Task { await getter.remove(item) } } label: {
                                        Label(L("Remove"), systemImage: "xmark")
                                    }
                                }
                        }
                        if done.count > 5 {
                            Button(showAllDone ? L("Show fewer") : L("Show all {0}", done.count)) {
                                withAnimation { showAllDone.toggle() }
                            }
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(Color.grailText)
                        }
                        PageFooter(L("Done downloads leave this list after 2 days, failed ones after a week. The music stays in your library."))
                    }
                }

                if getter.queue.isEmpty && getter.searches.isEmpty && gets.isEmpty {
                    Text(L("Nothing downloading")).foregroundStyle(.secondary)
                }
            }
            // Rows sit on the cream page, not on white.
            .listRowBackground(Color.clear)
        }
        .listStyle(.plain)
        .grailPaper()
        .modifier(ActiveChoices(view: self))
        .sheet(item: $openTrack) { SourcePickerView(track: $0).grailSheet() }
        .sheet(item: $openAlbum) { AlbumCopyPicker(album: $0).grailSheet() }
        .grailHeader(L("Downloads"), leading: {
            Button { dismiss() } label: { Image(systemName: "chevron.left").grailChip() }
                .buttonStyle(.plain)
                .accessibilityLabel(L("Back"))
        }, trailing: {
            if canClear {
                Button { confirmClear = true } label: { Text(L("Clear")).grailChip() }
                    .buttonStyle(.plain)
            }
        })
        .confirmationDialog(acting?.title ?? "", isPresented: Binding(get: { acting != nil },
                                                                       set: { if !$0 { acting = nil } }),
                            titleVisibility: .visible, presenting: acting) { item in
            Button(item.person.map { L("Try {0} again", $0) } ?? L("Try again")) { Task { await getter.retry(item) } }
            if item.isSoulseek {
                Button(L("Find it at someone else")) { getter.elsewhere(item) }
            }
            Button(L("Choose a copy…")) { openTrack = item.asTrack }
            Button(L("Remove from the list"), role: .destructive) { Task { await getter.remove(item) } }
        } message: { item in
            Text(item.error ?? L("The download failed."))
        }
        .confirmationDialog(L("Clear the finished and failed downloads from this list?"), isPresented: $confirmClear,
                            titleVisibility: .visible) {
            Button(L("Clear list"), role: .destructive) { Task { await getter.clearFinished() } }
        } message: {
            Text(L("The music stays in your library."))
        }
        .task { await getter.refresh() }
        .refreshable { await getter.refresh() }
    }
}

/// The choices of a waiting download and of an album being downloaded, kept
/// out of DownloadsView.body so the compiler can check it in time.
private struct ActiveChoices: ViewModifier {
    let view: DownloadsView

    func body(content: Content) -> some View {
        content
            .confirmationDialog(view.actingActive?.title ?? "", isPresented: Binding(get: { view.actingActive != nil },
                                                                                 set: { if !$0 { view.actingActive = nil } }),
                                titleVisibility: .visible, presenting: view.actingActive) { item in
                if item.isSoulseek {
                    Button(L("Find it at someone else")) { view.getter.switchCopy(item) }
                }
                Button(L("Choose a copy…")) {
                    Task { await view.getter.cancel([item]); view.openTrack = item.asTrack }
                }
                Button(L("Cancel download"), role: .destructive) { Task { await view.getter.cancel([item]) } }
            } message: { item in
                Text(item.person.map { L("Waiting for {0} to send it.", $0) } ?? L("Waiting for its turn."))
            }
            .confirmationDialog(view.actingAlbum?.first?.album ?? "", isPresented: Binding(get: { view.actingAlbum != nil },
                                                                                       set: { if !$0 { view.actingAlbum = nil } }),
                                titleVisibility: .visible, presenting: view.actingAlbum) { items in
                Button(L("Choose another copy of the album…")) { view.anotherAlbumCopy(items) }
                Button(L("Cancel the album"), role: .destructive) { Task { await view.getter.cancel(items) } }
            } message: { items in
                Text(items.first?.person.map { L("{0} tracks wait for {1} to send them.", items.count, $0) }
                     ?? L("{0} tracks", items.count))
            }
    }
}

/// The album a group of downloads belongs to: its name, artist, how many
/// tracks and from whom; tapping it opens the album's choices.
/// "For Anna" when someone else in Grail asked for it.
private func askedBy(_ item: DownloadItem, _ me: String?) -> String? {
    guard let who = item.addedBy, !who.isEmpty, who != me else { return nil }
    return L("for {0}", who)
}

private struct AlbumDownloadHeader: View {
    let items: [DownloadItem]
    @EnvironmentObject private var connectivity: Connectivity

    var body: some View {
        let first = items[0]
        HStack(spacing: 12) {
            Image(systemName: "square.stack").foregroundStyle(Color.grailPink).frame(width: 22)
            VStack(alignment: .leading, spacing: 2) {
                Text(first.album ?? "—").font(.grailHand(19)).foregroundStyle(Color.grailText).lineLimit(1)
                Text([first.artist, L("Album"), L("{0} tracks", items.count), first.person.map { L("from {0}", $0) },
                      askedBy(first, connectivity.user?.username)]
                        .compactMap { $0 }.joined(separator: " · "))
                    .font(.caption).foregroundStyle(.secondary).lineLimit(1)
                // What this copy is: its quality, its size, how the person sends.
                Text(copyLine(items)).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                // Waiting in that person's queue: the whole album is, another
                // copy is chosen for the album (⋯), not track by track.
                if let waiting = items.first(where: { $0.waitingOn != nil }), let who = waiting.waitingOn {
                    Text(waiting.queuePlace.map { L("In {0}'s queue, place {1} · swipe for another copy of the album", who, $0) }
                         ?? L("In {0}'s queue · swipe for another copy of the album", who))
                        .font(.caption2).foregroundStyle(Color.grailPink).lineLimit(2)
                }
            }
            Spacer()
            Image(systemName: "ellipsis").font(.system(size: 14, weight: .semibold)).grailChip()
        }
    }
}

/// "FLAC 24/96 · 412 MB · 1.2 MB/s · free slot": a copy on its way, from
/// its files and what slskd says of the person.
func copyLine(_ items: [DownloadItem]) -> String {
    let qualities = Set(items.compactMap(\.quality))
    let total = items.compactMap(\.size).reduce(0, +)
    var parts: [String] = []
    if qualities.count == 1, let q = qualities.first { parts.append(q) } else if !qualities.isEmpty { parts.append(L("mixed quality")) }
    if total > 0 { parts.append(byteSize(total)) }
    if let peer = items.lazy.compactMap(\.peer).first {
        if let s = peer.speed, s > 0 { parts.append(L("{0}/s", byteSize(s))) }
        if peer.freeSlot == true {
            parts.append(L("free slot"))
        } else if let q = peer.queueLength, q > 0 {
            parts.append(L("{0} waiting there", q))
        }
    }
    return parts.joined(separator: " · ")
}

/// One download: title, artist · album · format, its error if it failed,
/// progress or status on the right.
private struct DownloadRow: View {
    let item: DownloadItem
    /// The server is searching for it at other people.
    var looking = false
    /// Under its album's header: artist and album are said there.
    var inAlbum = false
    /// Finished and in the library: a tap plays it.
    var playable = false
    @EnvironmentObject private var connectivity: Connectivity

    var body: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text(item.title ?? "—").font(.grailHand(17)).foregroundStyle(Color.grailText).lineLimit(1)
                Text((inAlbum ? [item.quality, item.size.map(byteSize)]
                      : [item.artist, item.album, item.quality, item.isActive ? item.size.map(byteSize) : nil,
                         askedBy(item, connectivity.user?.username)]).compactMap { $0 }
                        .joined(separator: " · "))
                    .font(.caption).foregroundStyle(.secondary).lineLimit(1)
                if let err = item.error, item.status == "failed" {
                    Text(err).font(.caption2).foregroundStyle(.red).lineLimit(2)
                } else if item.isActive, !inAlbum, let who = item.waitingOn {
                    Text(item.queuePlace.map { L("In {0}'s queue, place {1} · swipe for another copy", who, $0) }
                         ?? L("In {0}'s queue · swipe for another copy", who))
                        .font(.caption2).foregroundStyle(Color.grailPink).lineLimit(2)
                }
            }
            Spacer()
            if looking {
                ProgressView()
            } else if item.isActive, let p = item.progress, p > 0 {
                ProgressView(value: min(p, 100), total: 100).frame(width: 60).tint(Color.grailPink)
            } else if item.isActive {
                Text(L("Waiting")).font(.caption).foregroundStyle(.secondary)
            } else if item.status == "failed" {
                Image(systemName: "arrow.clockwise").font(.system(size: 14, weight: .semibold)).grailChip()
            } else if item.status == "completed" {
                Image(systemName: playable ? "play.circle" : "checkmark.circle").foregroundStyle(Color.grailShell)
            } else {
                Text(item.status.capitalized).font(.caption).foregroundStyle(.secondary)
            }
        }
    }
}
