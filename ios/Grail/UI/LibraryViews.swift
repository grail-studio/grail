import SwiftUI

enum LibraryFilter: String, CaseIterable, Identifiable {
    case all = "All" // shown
    case saved = "On phone" // shown
    case liked = "Liked" // shown
    var id: Self { self }
}

enum TrackSort: String, CaseIterable, Identifiable {
    case added = "Recently added", title = "Title", artist = "Artist", album = "Album", year = "Year" // shown
    var id: Self { self }

    func sorted(_ tracks: [Track]) -> [Track] {
        func less(_ a: String, _ b: String) -> Bool { a.localizedCaseInsensitiveCompare(b) == .orderedAscending }
        switch self {
        case .added: return tracks.sorted { ($0.added ?? 0) > ($1.added ?? 0) }
        case .title: return tracks.sorted { less($0.displayTitle, $1.displayTitle) }
        case .artist: return tracks.sorted {
            $0.artist.caseInsensitiveCompare($1.artist) == .orderedSame
                ? ($0.album, $0.disc ?? 0, $0.trackNumber ?? 0) < ($1.album, $1.disc ?? 0, $1.trackNumber ?? 0)
                : less($0.artist, $1.artist) }
        case .album: return tracks.sorted {
            $0.album.caseInsensitiveCompare($1.album) == .orderedSame
                ? ($0.disc ?? 0, $0.trackNumber ?? 0) < ($1.disc ?? 0, $1.trackNumber ?? 0)
                : less($0.album, $1.album) }
        case .year: return tracks.sorted { ($0.year ?? 0, $0.added ?? 0) > ($1.year ?? 0, $1.added ?? 0) }
        }
    }
}

enum AlbumSort: String, CaseIterable, Identifiable {
    case added = "Recently added", title = "Title", artist = "Artist", year = "Year" // shown
    var id: Self { self }

    func sorted(_ albums: [Album]) -> [Album] {
        func less(_ a: String, _ b: String) -> Bool { a.localizedCaseInsensitiveCompare(b) == .orderedAscending }
        switch self {
        case .added:
            // Worked out once per album, not at every comparison.
            return albums.map { ($0, $0.tracks.compactMap(\.added).max() ?? 0) }
                .sorted { $0.1 > $1.1 }.map(\.0)
        case .title: return albums.sorted { less($0.title, $1.title) }
        case .artist: return albums.sorted {
            $0.artist.caseInsensitiveCompare($1.artist) == .orderedSame
                ? ($0.year ?? 0) < ($1.year ?? 0) : less($0.artist, $1.artist) }
        case .year: return albums.sorted { ($0.year ?? 0) > ($1.year ?? 0) }
        }
    }
}

/// Sort picker for a toolbar menu.
private struct SortPicker<S: Hashable & Identifiable & RawRepresentable & CaseIterable>: View
    where S.RawValue == String, S.AllCases: RandomAccessCollection {
    @Binding var sort: S

    var body: some View {
        Picker(selection: $sort) {
            ForEach(S.allCases) { Text(L($0.rawValue)).tag($0) }
        } label: {
            Label(L("Sort: {0}", L(sort.rawValue)), systemImage: "arrow.up.arrow.down")
        }
        .pickerStyle(.menu)
    }
}

// MARK: Tracks

struct TracksView: View {
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var downloads: DownloadStore
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var connectivity: Connectivity

    @State private var filter: LibraryFilter = .all
    @State private var query = ""
    @AppStorage("sort.tracks") private var sort: TrackSort = .added
    @State private var selecting = false
    @State private var selected = Set<Int>()
    @State private var confirmDelete = false
    @State private var deleting = false

    private var visible: [Track] {
        let all = library.tracks(sortedBy: sort)
        let key = query.searchKey
        if filter == .all && key.isEmpty { return all }
        return all.filter { t in
            switch filter {
            case .all: break
            case .saved: if !downloads.isSaved(t.id) { return false }
            case .liked: if !library.isLiked(t.id) { return false }
            }
            return library.matches(t, key: key)
        }
    }

    var body: some View {
        GrailStack(tab: .tracks) {
            let rows = visible
            List {
                Group {
                    GrailSegmented(selection: $filter)
                    .listRowSeparator(.hidden)
                    if filter == .all, query.isEmpty, !selecting { ComingSection() }
                    if rows.count != library.tracks.count {
                        LibraryCount(shown: rows.count, total: library.tracks.count, noun: "track")
                    }
    
                    if rows.isEmpty {
                        EmptyLibraryNote(filter: filter, searching: !query.isEmpty)
                    } else if !selecting {
                        // Play or shuffle exactly what's listed (filter, search, sort).
                        HStack(spacing: 12) {
                            Button {
                                if let first = rows.firstIndex(where: { player.canPlay($0) }) {
                                    player.play(rows, startAt: first, whole: true)
                                }
                            } label: {
                                Label(L("Play"), systemImage: "play.fill").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(GrailButtonStyle(prominent: true))
                            Button { player.playShuffled(rows) } label: {
                                Label(L("Shuffle"), systemImage: "shuffle").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(GrailButtonStyle(prominent: false))
                        }
                        .listRowSeparator(.hidden)
                    }
                    ForEach(rows) { track in
                        if selecting {
                            Button { toggle(track.id) } label: {
                                HStack(spacing: 12) {
                                    Image(systemName: selected.contains(track.id) ? "checkmark.circle.fill" : "circle")
                                        .font(.title3)
                                        .foregroundStyle(selected.contains(track.id) ? Color.accentColor : .secondary)
                                    TrackRow(track: track)
                                }
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        } else {
                            TrackRow(track: track)
                                .onTapGesture { play(track, in: rows) }
                        }
                    }
                }
                // Rows sit on the cream page, not on white.
                .listRowBackground(Color.clear)
            }
            .listStyle(.plain)
            .grailHeader(selecting ? L("{0} selected", selected.count) : L("Tracks"),
                         search: $query, prompt: library.tracks.isEmpty ? L("Title, artist, album") : L("Search {0} tracks", library.tracks.count), leading: {
                if selecting {
                    Button(selected.count == rows.count ? L("None") : L("All")) {
                        selected = selected.count == rows.count ? [] : Set(rows.map(\.id))
                    }
                    .grailChip()
                } else {
                    ConnectionBadge()
                    RadioMenu()
                }
            }, trailing: {
                if selecting {
                    Button(L("Done")) { selecting = false; selected = [] }.bold().grailChip()
                } else {
                    DownloadsButton()
                    SettingsButton()
                }
            }, tools: {
                if !selecting {
                    Menu {
                        SortPicker(sort: $sort)
                        if connectivity.user?.isAdmin == true && connectivity.isOnline {
                            Button { selecting = true } label: {
                                Label(L("Select to delete…"), systemImage: "checkmark.circle")
                            }
                        }
                        if connectivity.isOnline {
                            Button { downloads.save(rows) } label: {
                                Label(L("Save these {0} to phone", rows.count), systemImage: "arrow.down.circle")
                            }
                        }
                    } label: {
                        Image(systemName: "ellipsis").grailChip()
                    }
                    .accessibilityLabel(L("More"))
                }
            })
            // In select mode a delete key above the recorder (the system
            // bottom bar would sit under it).
            .safeAreaInset(edge: .bottom, spacing: 0) {
                if selecting {
                    Button(role: .destructive) { confirmDelete = true } label: {
                        HStack(spacing: 8) {
                            if deleting { ProgressView().tint(.white) } else { Image(systemName: "trash") }
                            Text(selected.isEmpty ? L("Select tracks to delete") : L("Delete {0} from server", selected.count))
                        }
                        .font(.grailHand(18))
                        .foregroundStyle(.white)
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 10)
                        .background(RoundedRectangle(cornerRadius: 12).fill(Color.red.opacity(selected.isEmpty ? 0.45 : 1)))
                        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.grailInk, lineWidth: 2))
                        .background(RoundedRectangle(cornerRadius: 12).fill(Color.grailInk).offset(x: 2, y: 2))
                    }
                    .buttonStyle(.plain)
                    .disabled(selected.isEmpty || deleting || !connectivity.isOnline)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 8)
                }
            }
            .confirmationDialog(L("Delete {0} tracks from the server?", selected.count), isPresented: $confirmDelete,
                                titleVisibility: .visible) {
                Button(L("Delete for good"), role: .destructive) {
                    let doomed = library.tracks.filter { selected.contains($0.id) }
                    deleting = true
                    Task {
                        player.message = await library.deleteFromServer(doomed, downloads: downloads, player: player)
                        deleting = false
                        selected = []
                        selecting = false
                    }
                }
            } message: {
                Text(L("The files are removed from the server's disk, with their lyrics, likes and playlist entries. This can't be undone."))
            }
            .refreshable { await library.sync(force: true) }
            .withMiniPlayer()
        }
    }

    private func toggle(_ id: Int) {
        if selected.contains(id) { selected.remove(id) } else { selected.insert(id) }
    }

    private func play(_ track: Track, in rows: [Track]) {
        let playable = rows.filter { player.canPlay($0) }
        guard let i = playable.firstIndex(of: track) else {
            player.message = track.isPlayableOnDevice
                ? L("Not saved on this phone — connect to the server to stream it")
                : L("{0} can't play on iPhone yet", track.format)
            return
        }
        player.play(playable, startAt: i)
    }
}

private struct EmptyLibraryNote: View {
    let filter: LibraryFilter
    let searching: Bool
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var connectivity: Connectivity

    var body: some View {
        VStack(spacing: 8) {
            if library.tracks.isEmpty {
                Text(connectivity.isOnline ? L("Loading the library…") : L("No library on this phone yet"))
                    .font(.headline)
                Text(L("Connect to the server once: the library is copied to the phone and stays browsable offline."))
                    .font(.footnote).foregroundStyle(.secondary)
            } else if searching {
                Text(L("Nothing found")).font(.headline)
            } else if filter == .saved {
                Text(L("Nothing saved yet")).font(.headline)
                Text(L("Swipe a track left, or use ⋯ on an album, to keep it on the phone."))
                    .font(.footnote).foregroundStyle(.secondary)
            } else {
                Text(L("Nothing here")).font(.headline)
            }
        }
        .multilineTextAlignment(.center)
        .frame(maxWidth: .infinity)
        .padding(.vertical, 40)
        .listRowSeparator(.hidden)
    }
}

// MARK: Albums

struct AlbumsView: View {
    @Environment(\.deckHeight) private var deckHeight
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var downloads: DownloadStore

    @State private var filter: LibraryFilter = .all
    @State private var query = ""
    @AppStorage("sort.albums") private var sort: AlbumSort = .added

    private var visible: [Album] {
        let all = library.albums(sortedBy: sort)
        let key = query.searchKey
        if filter == .all && key.isEmpty { return all }
        return all.filter { album in
            switch filter {
            case .all: break
            case .saved: if !album.tracks.contains(where: { downloads.isSaved($0.id) }) { return false }
            case .liked: if !album.tracks.contains(where: { library.isLiked($0.id) }) { return false }
            }
            return library.matches(album, key: key)
        }
    }

    var body: some View {
        GrailStack(tab: .albums) {
            let albums = visible
            List {
                Group {
                    GrailSegmented(selection: $filter)
                    .listRowSeparator(.hidden)
                    if albums.count != library.albums.count {
                        LibraryCount(shown: albums.count, total: library.albums.count, noun: "album")
                    }
    
                    if albums.isEmpty {
                        EmptyLibraryNote(filter: filter, searching: !query.isEmpty)
                    }
                    ForEach(albums) { album in
                        AlbumSpine(album: album)
                            // A hidden link: the whole spine opens the album, no chevron.
                            .background(NavigationLink(value: album) { EmptyView() }.opacity(0))
                            .listRowInsets(EdgeInsets(top: 2, leading: 12, bottom: 2, trailing: 14))
                            .listRowSeparator(.hidden)
                    }
                }
                // Rows sit on the cream page, not on white.
                .listRowBackground(Color.clear)
            }
            .listStyle(.plain)
            .navigationDestination(for: Album.self) { AlbumDetailView(albumID: $0.id).grailScreen(deckHeight: deckHeight) }
            .grailTabHeader(L("Albums"), search: $query, prompt: library.albums.isEmpty ? L("Album or artist") : L("Search {0} albums", library.albums.count)) {
                Menu { SortPicker(sort: $sort) } label: {
                    Image(systemName: "arrow.up.arrow.down").grailChip()
                }
                .accessibilityLabel(L("Sort"))
            }
            .refreshable { await library.sync(force: true) }
            .withMiniPlayer()
        }
    }
}

/// An album as the spine of a cassette on a shelf: a slice of the cover at the
/// edge, then the insert with the title in handwriting, the artist in capitals
/// and the year. Only the shell is coloured (the app's colours, fixed per
/// album); the insert is always the same light label.
struct AlbumSpine: View {
    let album: Album
    @EnvironmentObject private var downloads: DownloadStore

    private static let shells: [Color] = [.grailShell, .grailPink, .grailYellow]

    var body: some View {
        // Stable per album, so a spine keeps its colour across launches.
        let n = album.id.unicodeScalars.reduce(0) { ($0 &* 31 &+ Int($1.value)) & 0xFFFF }
        let shell = Self.shells[n % Self.shells.count]
        let insert = Color.grailWindow
        let saved = !album.tracks.isEmpty && album.tracks.allSatisfy { downloads.isSaved($0.id) }
        HStack(spacing: 0) {
            CoverView(track: album.cover, size: 34, corner: 0)
                .frame(width: 26, height: 34)
                .clipped()
                .overlay(alignment: .trailing) { Rectangle().fill(Color.grailInk).frame(width: 1.5) }
            HStack(spacing: 8) {
                Text(album.title)
                    .font(.grailHand(16))
                    .foregroundStyle(Color.grailInk)
                    .lineLimit(1)
                    .frame(maxWidth: .infinity, alignment: .leading)
                Text(album.artist.uppercased())
                    .font(.system(size: 10, weight: .semibold))
                    .tracking(0.3)
                    .foregroundStyle(Color.grailInk.opacity(0.8))
                    .lineLimit(1)
                    .frame(maxWidth: 120, alignment: .trailing)
                    .fixedSize(horizontal: false, vertical: true)
                if let year = album.year {
                    Text(String(year)).font(.grailHand(12)).foregroundStyle(Color.grailInk)
                }
                if saved {
                    Circle().fill(Color.grailYellow)
                        .overlay(Circle().strokeBorder(Color.grailInk, lineWidth: 1))
                        .frame(width: 8, height: 8)
                        .accessibilityLabel(L("On phone"))
                }
            }
            .padding(.horizontal, 8)
            .frame(maxHeight: .infinity)
            .background(RoundedRectangle(cornerRadius: 2).fill(insert))
            .padding(EdgeInsets(top: 3, leading: 4, bottom: 3, trailing: 3))
        }
        .frame(height: 34)
        .background(shell)
        .clipShape(RoundedRectangle(cornerRadius: 4, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 4, style: .continuous).strokeBorder(Color.grailInk, lineWidth: 1.5))
        .background(RoundedRectangle(cornerRadius: 4, style: .continuous).fill(Color.grailInk).offset(x: 2, y: 2))
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
    }
}

struct AlbumDetailView: View {
    let albumID: String

    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var downloads: DownloadStore
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var connectivity: Connectivity

    @EnvironmentObject private var router: Router

    @Environment(\.dismiss) private var dismiss
    @State private var confirmDelete = false

    /// Looked up live, so a library sync updates an open album.
    private var album: Album? { library.albums.first { $0.id == albumID } }

    var body: some View {
        if let album {
            let playable = album.tracks.filter { player.canPlay($0) }
            let savedCount = album.tracks.filter { downloads.isSaved($0.id) }.count
            List {
                Group {
                    VStack(spacing: 10) {
                        AlbumHero(title: album.title, artist: album.artist,
                                  line: (album.year.map { "\($0) · " } ?? "") + tracksLine(album.tracks, formats: true),
                                  tracks: album.tracks,
                                  openArtist: { router.go(.libraryArtist(album.artist)) }) { side in
                            CoverView(track: album.cover, size: side, corner: 0)
                        }
                        HStack(spacing: 12) {
                            Button {
                                if !playable.isEmpty { player.play(playable, startAt: 0, whole: true) }
                            } label: {
                                Label(L("Play"), systemImage: "play.fill").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(GrailButtonStyle(prominent: true))
                            Button {
                                player.playShuffled(album.tracks)
                            } label: {
                                Label(L("Shuffle"), systemImage: "shuffle").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(GrailButtonStyle(prominent: false))
                        }
                        .disabled(playable.isEmpty)
                        .padding(.top, 4)
                        if connectivity.isOnline {
                            // The whole album as released, with what the library lacks to get.
                            Button {
                                router.go(.catalogAlbum(CatalogAlbum(name: album.title, artist: album.artist,
                                                                     deezerID: nil, imageURL: nil,
                                                                     recordType: nil, trackCount: nil,
                                                                     year: album.year.map { String($0) })))
                            } label: {
                                HStack(spacing: 6) {
                                    Text(L("Full album")).lineLimit(1)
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
    
                    ForEach(Array(album.tracks.enumerated()), id: \.element.id) { i, track in
                        TrackRow(track: track, showCover: false, showNumber: true, place: i + 1)
                            .ruledRow()
                            .onTapGesture {
                                if let i = playable.firstIndex(of: track) {
                                    player.play(playable, startAt: i)
                                } else {
                                    player.message = L("Not saved on this phone — connect to the server to stream it")
                                }
                            }
                    }
                    SimilarArtistsSection(artist: album.artist)
                }
                // Rows sit on the cream page, not on white.
                .listRowBackground(Color.clear)
            }
            .listStyle(.plain)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Menu {
                        if connectivity.isOnline && savedCount < album.tracks.count {
                            Button { downloads.save(album.tracks) } label: {
                                Label(L("Save album to phone"), systemImage: "arrow.down.circle")
                            }
                        }
                        if savedCount > 0 {
                            Button(role: .destructive) { downloads.remove(album.tracks.map(\.id)) } label: {
                                Label(L("Remove from phone"), systemImage: "trash")
                            }
                        }
                        Button { player.enqueue(playable) } label: {
                            Label(L("Add to queue"), systemImage: "text.append")
                        }
                        AddToPlaylistMenu(tracks: album.tracks)
                        if connectivity.user?.isAdmin == true && connectivity.isOnline {
                            Button(role: .destructive) { confirmDelete = true } label: {
                                Label(L("Delete album from server"), systemImage: "trash")
                            }
                        }
                    } label: {
                        Image(systemName: "ellipsis.circle")
                    }
                }
            }
            .confirmationDialog(L("Delete “{0}” from the server?", album.title), isPresented: $confirmDelete,
                                titleVisibility: .visible) {
                Button(L("Delete {0} tracks for good", album.tracks.count), role: .destructive) {
                    let doomed = album.tracks
                    Task {
                        player.message = await library.deleteFromServer(doomed, downloads: downloads, player: player)
                        dismiss()
                    }
                }
            } message: {
                Text(L("The files are removed from the server's disk. This can't be undone."))
            }
            .withMiniPlayer()
        } else {
            ContentUnavailableView(L("Album not found"), systemImage: "square.stack")
        }
    }
}

// MARK: Counts and track info

/// "12 of 748 tracks", over a list narrowed by a filter or a search; the
/// whole count sits in the search field's prompt.
struct LibraryCount: View {
    let shown: Int
    let total: Int
    let noun: String

    var body: some View {
        Text(noun == "album"
             ? (shown == total ? L("{0} albums", total) : L("{0} of {1} albums", shown, total))
             : (shown == total ? L("{0} tracks", total) : L("{0} of {1} tracks", shown, total)))
            .font(.caption)
            .foregroundStyle(.secondary)
            .frame(maxWidth: .infinity, alignment: .center)
            .listRowSeparator(.hidden)
    }
}

/// Everything known about one track: the file and its quality, the tags,
/// where it came from, and how it sounds once the server has listened to it.
struct TrackInfoView: View {
    let trackID: Int

    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var downloads: DownloadStore
    @EnvironmentObject private var connectivity: Connectivity

    @State private var info: TrackInfo?
    @State private var loading = false

    var body: some View {
        Group {
            if let track = library.track(trackID) {
                list(track)
            } else {
                ContentUnavailableView(L("Not in the library"), systemImage: "music.note")
            }
        }
        .navigationTitle(L("Track info"))
        .navigationBarTitleDisplayMode(.inline)
        .task { await load() }
        .withMiniPlayer()
    }

    private func load() async {
        guard info == nil, connectivity.isOnline else { return }
        loading = true
        info = try? await APIClient.shared.trackInfo(trackID)
        loading = false
    }

    @ViewBuilder
    private func list(_ t: Track) -> some View {
        List {
            Section {
                VStack(alignment: .leading, spacing: 4) {
                    Text(t.displayTitle).font(.title3.bold())
                    Text(t.artist).foregroundStyle(.secondary)
                    if !t.album.isEmpty { Text(t.album).font(.caption).foregroundStyle(.secondary) }
                }
                .padding(.vertical, 4)
            }

            Section(L("File")) {
                row(L("Format"), t.format.isEmpty ? nil : t.format)
                row(L("Quality"), quality(t))
                row(L("Channels"), info?.channels.map { $0 == 1 ? L("Mono") : $0 == 2 ? L("Stereo") : "\($0)" })
                row(L("Length"), t.duration > 0 ? formatTime(t.duration) : nil)
                row(L("Size"), info?.size.map { ByteCountFormatter.string(fromByteCount: $0, countStyle: .file) })
                row(L("File"), info?.file ?? (t.path as NSString).lastPathComponent)
            }

            if let verdict = info?.qualityVerdict, !verdict.isEmpty {
                Section {
                    row(L("Check"), verdictText(verdict))
                    row(L("Highest sound"), info?.qualityCutoffHz.map { String(format: "%.1f kHz", Double($0) / 1000) })
                } header: {
                    Text(L("Quality check"))
                } footer: {
                    let u = verdict.uppercased()
                    if u.hasPrefix("SUSPICIOUS") || u.hasPrefix("LOW") {
                        Text(L("The high frequencies stop early: this file was probably made from a lower-quality copy."))
                    } else if u.hasPrefix("CORRUPTED") {
                        Text(L("Part of the file can't be read: it's worth getting again."))
                    }
                }
            }

            Section(L("Tags")) {
                row(L("Year"), t.year.map(String.init))
                row(L("Track"), t.trackNumber.map { n in t.disc.map { $0 > 1 ? L("{0} · disc {1}", n, $0) : "\(n)" } ?? "\(n)" })
                row(L("Genre"), info?.genre)
                row(L("Label"), info?.label)
            }

            Section(L("In the library")) {
                row(L("Added"), t.added.map { Date(timeIntervalSince1970: $0).formatted(date: .abbreviated, time: .shortened) })
                row(L("Added by"), info?.addedBy)
                row(L("From"), info?.source.map { $0 == "soulseek" ? "Soulseek" : $0 == "youtube" ? "YouTube" : $0.capitalized })
                row(L("On this phone"), downloads.isSaved(t.id) ? L("Saved") : StreamCache.shared.has(t.id) ? L("Kept for a while") : L("No"))
            }

            if let s = info?.sound {
                Section {
                    meter(L("Energy"), s.energy)
                    meter(L("Mood (dark → bright)"), s.brightness)
                    meter(L("Danceable"), s.danceable)
                    meter(L("Relaxed"), s.relaxed)
                    meter(L("Happy"), s.happy)
                    meter(L("Sad"), s.sad)
                    meter(L("Aggressive"), s.aggressive)
                    if let styles = s.styles, !styles.isEmpty {
                        row(L("Styles"), styles.joined(separator: ", "))
                    }
                } header: {
                    Text(L("Sound"))
                } footer: {
                    Text(L("Heard by the server's sound models; used for Similar tracks and the radio."))
                }
            } else if loading {
                Section { ProgressView().frame(maxWidth: .infinity) }
            } else if !connectivity.isOnline {
                Section {
                    Text(L("Connect to the server for the quality check, the source and how it sounds."))
                        .font(.footnote).foregroundStyle(.secondary)
                }
            }
        }
    }

    private func quality(_ t: Track) -> String? {
        var parts: [String] = []
        if let d = info?.bitdepth, d > 0, ["FLAC", "ALAC", "WAVE", "AIFF"].contains(t.format.uppercased()) {
            parts.append("\(d)-bit")
        }
        if let r = info?.samplerate, r > 0 {
            parts.append(String(format: r % 1000 == 0 ? "%.0f kHz" : "%.1f kHz", Double(r) / 1000))
        }
        if let b = info?.bitRate, b > 0 { parts.append("\(b) kbps") }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    private func verdictText(_ v: String) -> String {
        let u = v.uppercased()
        if u.hasPrefix("OK") { return L("Full range") }
        if u.hasPrefix("BORDERLINE") { return L("Like a good MP3 (256–320 kbps)") }
        if u.hasPrefix("SUSPICIOUS") { return L("Probably converted") }
        if u.hasPrefix("LOW") { return L("Low quality") }
        if u.hasPrefix("CORRUPTED") { return L("Damaged") }
        return v
    }

    @ViewBuilder
    private func row(_ name: String, _ value: String?) -> some View {
        if let value, !value.isEmpty {
            LabeledContent(name) {
                Text(value).multilineTextAlignment(.trailing).textSelection(.enabled)
            }
        }
    }

    @ViewBuilder
    private func meter(_ name: String, _ value: Double?) -> some View {
        if let value {
            VStack(alignment: .leading, spacing: 4) {
                Text(name).font(.subheadline)
                ProgressView(value: value).tint(Color.grailPink)
            }
            .padding(.vertical, 2)
        }
    }
}
