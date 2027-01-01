import SwiftUI

struct PlaylistsView: View {
    @Environment(\.deckHeight) private var deckHeight
    @EnvironmentObject private var playlists: PlaylistStore
    @EnvironmentObject private var connectivity: Connectivity

    @State private var creating = false
    @State private var newName = ""
    @State private var pendingDelete: Playlist?

    @State private var query = ""

    private var shown: [Playlist] {
        let q = query.trimmingCharacters(in: .whitespaces)
        return q.isEmpty ? playlists.playlists : playlists.playlists.filter { $0.name.looselyContains(q) }
    }

    var body: some View {
        GrailStack(tab: .playlists) {
            ScrollView {
                Group {
                    if playlists.playlists.isEmpty {
                        VStack(spacing: 8) {
                            Text(playlists.syncing ? L("Loading playlists…") : L("No playlists yet")).font(.headline)
                            Text(connectivity.isOnline
                                 ? L("Tap + to make one, then add tracks from a track's menu (long press).")
                                 : L("Connect to the server once: playlists are copied to the phone."))
                                .font(.footnote).foregroundStyle(.secondary)
                        }
                        .multilineTextAlignment(.center)
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 40)
                    }
                    if shown.isEmpty && !playlists.playlists.isEmpty {
                        Note(title: L("Nothing found"), text: nil)
                    }
                    LazyVGrid(columns: [GridItem(.flexible(), spacing: 14), GridItem(.flexible(), spacing: 14)],
                              spacing: 14) {
                        ForEach(shown) { p in
                            NavigationLink(value: p.id) { Mixtape(playlist: p) }
                                .buttonStyle(.plain)
                                .contextMenu {
                                    if connectivity.isOnline {
                                        Button(L("Delete playlist"), systemImage: "trash", role: .destructive) {
                                            pendingDelete = p
                                        }
                                    }
                                }
                        }
                    }
                    .padding(.horizontal, 14)
                    .padding(.top, 6)
                    .padding(.bottom, 20)
                }
            }
            .navigationDestination(for: Int.self) { PlaylistDetailView(playlistID: $0).grailScreen(deckHeight: deckHeight) }
            .grailTabHeader(L("Playlists"), search: $query, prompt: L("Playlist")) {
                if connectivity.isOnline {
                    Button { newName = ""; creating = true } label: { Image(systemName: "plus").grailChip() }
                        .accessibilityLabel(L("New playlist"))
                }
            }
            .alert(L("New playlist"), isPresented: $creating) {
                TextField(L("Name"), text: $newName)
                Button(L("Create")) {
                    let name = newName
                    Task { await playlists.create(name) }
                }
                Button(L("Cancel"), role: .cancel) {}
            }
            .confirmationDialog(L("Delete “{0}”?", pendingDelete?.name ?? ""),
                                isPresented: Binding(get: { pendingDelete != nil },
                                                     set: { if !$0 { pendingDelete = nil } }),
                                titleVisibility: .visible) {
                Button(L("Delete playlist"), role: .destructive) {
                    if let p = pendingDelete { Task { await playlists.delete(p.id) } }
                    pendingDelete = nil
                }
            } message: {
                Text(L("The tracks stay in the library."))
            }
            .refreshable { await playlists.sync() }
            .withMiniPlayer()
        }
    }
}

/// A playlist as a cassette in its case, like Now Playing's: the cassette
/// resting inside the clear box, and a paper strip stuck along the bottom of the
/// box with the playlist's name handwritten on it and the track count.
private struct Mixtape: View {
    let playlist: Playlist
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var downloads: DownloadStore

    private static let strips: [Color] = [.grailWindow, .grailYellow, .grailPink]

    var body: some View {
        let tracks = playlist.trackIDs.compactMap { library.track($0) }
        let saved = !tracks.isEmpty && tracks.allSatisfy { downloads.isSaved($0.id) }
        GeometryReader { geo in
            let w = geo.size.width
            let pad = w * CassetteCase.inset
            let strip = w * 0.15
            ZStack(alignment: .bottom) {
                CassetteCaseBack(width: w)
                CassetteView(width: w * 0.9, angle: Double(playlist.id % 360), progress: 0.35)
                    .drawingGroup()
                    .offset(y: -pad * 0.5)
                CassetteCase(track: nil, width: w, card: false)
                // The name strip, stuck on the front of the box.
                HStack(spacing: 6) {
                    Text(playlist.name)
                        .font(.grailHand(strip * 0.62))
                        .lineLimit(1)
                        .minimumScaleFactor(0.6)
                    Spacer(minLength: 4)
                    if saved {
                        Image(systemName: "arrow.down.circle.fill")
                            .font(.system(size: strip * 0.38))
                            .accessibilityLabel(L("On phone"))
                    }
                    Text("\(tracks.count)")
                        .font(.grailHand(strip * 0.45))
                        .accessibilityLabel(L("{0} tracks", tracks.count))
                }
                .foregroundStyle(Color.grailInk)
                .padding(.horizontal, strip * 0.35)
                .frame(height: strip)
                .background(Self.strips[abs(playlist.id) % Self.strips.count].overlay { Grain() })
                .clipShape(RoundedRectangle(cornerRadius: strip * 0.15, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: strip * 0.15, style: .continuous)
                    .strokeBorder(Color.grailInk, lineWidth: 1.5))
                .shadow(color: .black.opacity(0.15), radius: 1.5, y: 1)
                .padding(.horizontal, pad * 1.6)
                .padding(.bottom, pad * 1.4)
            }
            .frame(width: w, height: w * CassetteCase.aspect, alignment: .bottom)
        }
        .aspectRatio(1 / CassetteCase.aspect, contentMode: .fit)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
    }
}

/// The playlist's cover: the paper insert of a cassette, filled in by hand.
/// The name on the printed band, the first ten songs in two columns on ruled
/// lines, and Grail's signature. Drawn from the playlist itself, so it is
/// always up to date and needs no network. Paper is paper: the same at night.
struct TrackListCard: View {
    let name: String
    let tracks: [Track]

    private static let perColumn = 5
    private static let quiet = Color.grailInk.opacity(0.6)

    /// The first ten songs, each once.
    private var songs: [Track] {
        var seen = Set<String>()
        var out: [Track] = []
        for t in tracks where out.count < Self.perColumn * 2 {
            let key = "\(t.displayTitle.lowercased())\u{1F}\(t.artist.lowercased())"
            if seen.insert(key).inserted { out.append(t) }
        }
        return out
    }

    var body: some View {
        let songs = self.songs
        let shape = RoundedRectangle(cornerRadius: 10, style: .continuous)
        VStack(spacing: 0) {
            band
            HStack(alignment: .top, spacing: 10) {
                column(songs, from: 0)
                GrailRule(vertical: true)
                    .stroke(Color.grailInk, style: StrokeStyle(lineWidth: 1.5, lineCap: .round, dash: [0.01, 6]))
                    .frame(width: 1.5)
                column(songs, from: Self.perColumn)
            }
            .fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 12)
            .padding(.top, 8)
            footer
        }
        .background(Color.grailWindow)
        .overlay(Image("Paper").resizable(resizingMode: .tile).allowsHitTesting(false))
        .clipShape(shape)
        .overlay(shape.strokeBorder(Color.grailInk, lineWidth: 2))
        .background(shape.fill(Color.grailInk).offset(x: 3, y: 3))
        .frame(maxWidth: 380)
        // Printed matter keeps its size; the rows below follow the system's.
        .dynamicTypeSize(.large)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(name), \(countText)")
    }

    private var band: some View {
        HStack(spacing: -14) {
            Text(name)
                .font(.grailHand(27))
                .foregroundStyle(Color.grailWindow)
                .lineLimit(1)
                .minimumScaleFactor(0.55)
                .padding(.leading, 14)
                .padding(.trailing, 20)
                .frame(maxWidth: .infinity, alignment: .leading)
            GrailSlash().fill(Color.grailYellow).frame(width: 32)
            GrailSlash().fill(Color.grailWindow).frame(width: 32)
            Text("\(tracks.count)")
                .font(.grailHand(20))
                .foregroundStyle(Color.grailInk)
                .padding(.leading, 22)
                .padding(.trailing, 12)
                .frame(maxHeight: .infinity)
                .background(GrailSlash(straightEnd: true).fill(Color.grailPink))
        }
        .frame(height: 50)
        .background(Color.grailInk)
    }

    /// Five lines, written on or still blank, as on a real insert.
    private func column(_ songs: [Track], from start: Int) -> some View {
        VStack(spacing: 0) {
            ForEach(start..<(start + Self.perColumn), id: \.self) { i in
                HStack(alignment: .firstTextBaseline, spacing: 5) {
                    Text("\(i + 1)")
                        .font(.grailHand(12))
                        .foregroundStyle(Color.grailPink)
                        .frame(width: 15, alignment: .trailing)
                    let title = i < songs.count ? Self.short(songs[i].displayTitle, by: songs[i].artist) : " "
                    let artist = i < songs.count ? Self.short(songs[i].artist) : " "
                    // A long title goes on two smaller lines instead of losing its end.
                    ViewThatFits(in: .horizontal) {
                        VStack(alignment: .leading, spacing: 0) {
                            Text(title).font(.grailHand(15)).lineLimit(1).fixedSize(horizontal: true, vertical: false)
                            Text(artist).font(.grailHand(11)).foregroundStyle(Self.quiet).lineLimit(1)
                        }
                        VStack(alignment: .leading, spacing: -2) {
                            Text(title).font(.grailHand(12)).lineLimit(2).minimumScaleFactor(0.85)
                            Text(artist).font(.grailHand(10)).foregroundStyle(Self.quiet).lineLimit(1)
                        }
                    }
                    .foregroundStyle(Color.grailInk)
                    Spacer(minLength: 0)
                }
                .opacity(i < songs.count ? 1 : 0)
                .frame(height: 40)
                .overlay(alignment: .bottom) {
                    GrailRule().stroke(Color.grailInk.opacity(0.7),
                                       style: StrokeStyle(lineWidth: 1, lineCap: .round, dash: [0.01, 3]))
                        .frame(height: 1)
                }
            }
        }
        .frame(maxWidth: .infinity)
    }

    private var footer: some View {
        HStack {
            Text(tracksLine(tracks))
                .font(.grailHand(12))
                .foregroundStyle(Self.quiet)
            Spacer()
            GrailSignature()
                .padding(.trailing, 6)
        }
        .padding(.horizontal, 12)
        .frame(height: 40)
        .overlay(alignment: .top) {
            Rectangle().fill(Color.grailInk).frame(height: 1.2).padding(.horizontal, 12)
        }
        .padding(.top, 8)
    }

    /// Without "(feat. …)" and YouTube's " - Topic": there's little room.
    /// Without "(feat. …)", and for a title without what a file name left in
    /// it: "04 - Moderat - Ghostmother" by Moderat is "Ghostmother".
    private static func short(_ text: String, by artist: String = "") -> String {
        var cut = text.replacingOccurrences(of: #"\s*[\(\[](feat|ft)\.?\s[^\)\]]*[\)\]]|\s+-\s+Topic$"#, with: "",
                                            options: [.regularExpression, .caseInsensitive])
        if !artist.isEmpty {
            let bare = cut.replacingOccurrences(of: #"^\d{1,3}\s*[-.]\s*"#, with: "", options: .regularExpression)
            let prefix = artist + " - "
            if bare.lowercased().hasPrefix(prefix.lowercased()) { cut = String(bare.dropFirst(prefix.count)) }
        }
        return cut.isEmpty ? text : cut
    }

    private var countText: String { L("{0} tracks", tracks.count) }
}

struct PlaylistDetailView: View {
    let playlistID: Int

    @EnvironmentObject private var playlists: PlaylistStore
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var downloads: DownloadStore
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var connectivity: Connectivity
    @Environment(\.dismiss) private var dismiss

    @State private var renaming = false
    @State private var newName = ""
    @State private var confirmDelete = false

    var body: some View {
        if let playlist = playlists.playlist(playlistID) {
            let tracks = playlist.trackIDs.compactMap { library.track($0) }
            let playable = tracks.filter { player.canPlay($0) }
            let savedCount = tracks.filter { downloads.isSaved($0.id) }.count
            List {
                Group {
                    VStack(spacing: 10) {
                        TrackListCard(name: playlist.name, tracks: tracks)
                            .padding(.bottom, 8)
                        HStack(spacing: 12) {
                            Button {
                                if !playable.isEmpty { player.play(playable, startAt: 0, whole: true) }
                            } label: {
                                Label(L("Play"), systemImage: "play.fill").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(GrailButtonStyle(prominent: true))
                            Button {
                                player.playShuffled(tracks)
                            } label: {
                                Label(L("Shuffle"), systemImage: "shuffle").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(GrailButtonStyle(prominent: false))
                        }
                        .disabled(playable.isEmpty)
                        .padding(.top, 4)
                    }
                    .frame(maxWidth: .infinity)
                    .listRowSeparator(.hidden)
                    .moveDisabled(true)
                    .deleteDisabled(true)
    
                    // A playlist can hold the same track twice: rows are keyed by position.
                    ForEach(Array(tracks.enumerated()), id: \.offset) { _, track in
                        TrackRow(track: track, playlistID: playlist.id)
                            .onTapGesture {
                                if let i = playable.firstIndex(of: track) {
                                    player.play(playable, startAt: i)
                                } else {
                                    player.message = track.isPlayableOnDevice
                                        ? L("Not saved on this phone — connect to the server to stream it")
                                        : L("{0} can't play on iPhone yet", track.format)
                                }
                            }
                    }
                    .onMove { from, to in
                        var ids = tracks.map(\.id)
                        ids.move(fromOffsets: from, toOffset: to)
                        Task { await playlists.reorder(playlist.id, to: ids) }
                    }
                    .onDelete { offsets in
                        for id in Set(offsets.map { tracks[$0].id }) {
                            Task { await playlists.remove(id, from: playlist.id) }
                        }
                    }
                    .moveDisabled(!connectivity.isOnline)
                    .deleteDisabled(!connectivity.isOnline)
                }
                // Rows sit on the cream page, not on white.
                .listRowBackground(Color.clear)
            }
            .listStyle(.plain)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                if connectivity.isOnline && !tracks.isEmpty {
                    ToolbarItem(placement: .topBarTrailing) { EditButton() }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Menu {
                        if connectivity.isOnline && savedCount < tracks.count {
                            Button { downloads.save(tracks) } label: {
                                Label(L("Save playlist to phone"), systemImage: "arrow.down.circle")
                            }
                        }
                        if savedCount > 0 {
                            Button(role: .destructive) { downloads.remove(tracks.map(\.id)) } label: {
                                Label(L("Remove from phone"), systemImage: "trash")
                            }
                        }
                        Button { player.enqueue(playable) } label: {
                            Label(L("Add to queue"), systemImage: "text.append")
                        }
                        if connectivity.isOnline {
                            Divider()
                            Button { newName = playlist.name; renaming = true } label: {
                                Label(L("Rename"), systemImage: "pencil")
                            }
                            Button(role: .destructive) { confirmDelete = true } label: {
                                Label(L("Delete playlist"), systemImage: "trash")
                            }
                        }
                    } label: {
                        Image(systemName: "ellipsis.circle")
                    }
                }
            }
            .alert(L("Rename playlist"), isPresented: $renaming) {
                TextField(L("Name"), text: $newName)
                Button(L("Save")) {
                    let name = newName
                    Task { await playlists.rename(playlist.id, to: name) }
                }
                Button(L("Cancel"), role: .cancel) {}
            }
            .confirmationDialog(L("Delete “{0}”?", playlist.name), isPresented: $confirmDelete,
                                titleVisibility: .visible) {
                Button(L("Delete playlist"), role: .destructive) {
                    Task {
                        await playlists.delete(playlist.id)
                        dismiss()
                    }
                }
            } message: {
                Text(L("The tracks stay in the library."))
            }
            .withMiniPlayer()
        } else {
            ContentUnavailableView(L("Playlist not found"), systemImage: "music.note.list")
        }
    }
}

/// "Add to playlist" submenu for a track menu or an album menu.
struct AddToPlaylistMenu: View {
    let tracks: [Track]
    @EnvironmentObject private var playlists: PlaylistStore
    @EnvironmentObject private var connectivity: Connectivity

    var body: some View {
        if connectivity.isOnline && !playlists.playlists.isEmpty && !tracks.isEmpty {
            Menu {
                ForEach(playlists.playlists) { p in
                    Button(p.name) { Task { await playlists.add(tracks, to: p.id) } }
                }
            } label: {
                Label(L("Add to playlist"), systemImage: "text.badge.plus")
            }
        }
    }
}

/// "Similar tracks": a playlist made on the spot, the track and what in the
/// library is like it. The server keeps the list until the library changes.
struct SimilarView: View {
    let trackID: Int

    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var playlists: PlaylistStore
    @EnvironmentObject private var connectivity: Connectivity

    @State private var found: [Track]?
    @State private var failed = false
    /// The same, from outside the library: to listen to and get.
    @State private var elsewhere: [CatalogTrack] = []

    var body: some View {
        Group {
            if let seed = library.track(trackID), let found {
                list(seed, found)
            } else if failed || library.track(trackID) == nil {
                ContentUnavailableView {
                    Label(L("Couldn't look for similar tracks"), systemImage: "sparkles")
                } actions: {
                    if library.track(trackID) != nil {
                        Button(L("Try again")) { Task { await load() } }
                    }
                }
            } else {
                ProgressView(L("Looking through the library…"))
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .navigationBarTitleDisplayMode(.inline)
        .task { if found == nil { await load() } }
        .withMiniPlayer()
    }

    private func load() async {
        failed = false
        if elsewhere.isEmpty, let seed = library.track(trackID) {
            let artist = seed.displayAlbumArtist.caseInsensitiveCompare(L("Various Artists")) == .orderedSame
                ? seed.artist : seed.displayAlbumArtist
            Task { elsewhere = (try? await APIClient.shared.similarElsewhere(artist: artist)) ?? [] }
        }
        do {
            let got = try await APIClient.shared.similarTracks(to: trackID)
            found = got.map { library.track($0.id) ?? $0 }.filter { $0.id != trackID }
        } catch {
            failed = true
        }
    }

    @ViewBuilder
    private func list(_ seed: Track, _ found: [Track]) -> some View {
        let tracks = [seed] + found
        let playable = tracks.filter { player.canPlay($0) }
        let name = L("Like {0}", seed.displayTitle)
        List {
            Group {
                VStack(spacing: 10) {
                    TrackListCard(name: name, tracks: tracks)
                        .padding(.bottom, 8)
                    HStack(spacing: 12) {
                        Button {
                            player.playSimilar(to: seed, found)
                        } label: {
                            Label(L("Play"), systemImage: "play.fill").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(GrailButtonStyle(prominent: true))
                        Button {
                            player.playShuffled(tracks)
                        } label: {
                            Label(L("Shuffle"), systemImage: "shuffle").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(GrailButtonStyle(prominent: false))
                    }
                    .disabled(playable.isEmpty)
                    .padding(.top, 4)
                    if found.isEmpty {
                        Text(L("Nothing like it in the library yet"))
                            .font(.callout).foregroundStyle(.secondary)
                    }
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

                let outside = elsewhere.filter { libraryMatch(library, title: $0.title, artist: $0.artist) == nil }
                if !outside.isEmpty {
                    Text(L("Not in your library")).font(.headline)
                        .padding(.top, 12)
                        .listRowSeparator(.hidden)
                    ForEach(outside) { CatalogTrackRow(track: $0) }
                }
            }
            .listRowBackground(Color.clear)
        }
        .listStyle(.plain)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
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
                    Image(systemName: "ellipsis.circle")
                }
            }
        }
    }
}
