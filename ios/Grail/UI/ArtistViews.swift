import SwiftUI

/// An artist of the library: everything under one album-artist name.
struct LibraryArtist: Identifiable, Hashable {
    let name: String
    let albums: Int
    let tracks: Int
    let cover: Track?
    let added: Double
    let trackIDs: [Int]
    var id: String { name }
}

enum ArtistSort: String, CaseIterable, Identifiable {
    case name = "Name", tracks = "Most tracks", added = "Recently added" // shown
    var id: Self { self }
}

struct ArtistsView: View {
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var downloads: DownloadStore
    @State private var query = ""
    @State private var savedOnly = false
    @AppStorage("sort.artists") private var sort: ArtistSort = .name

    var body: some View {
        GrailStack(tab: .artists) {
            let key = query.searchKey
            let rows = library.artists.filter { a in
                (key.isEmpty || a.name.searchKey.contains(key))
                    && (!savedOnly || a.trackIDs.contains { downloads.isSaved($0) })
            }
            .sorted {
                switch sort {
                case .name: return $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending
                case .tracks: return $0.tracks > $1.tracks
                case .added: return $0.added > $1.added
                }
            }
            List {
                Group {
                    if rows.isEmpty { Note(title: query.isEmpty ? L("No artists yet") : L("Nothing found"), text: nil) }
                    ForEach(rows) { a in
                        NavigationLink(value: Route.libraryArtist(a.name)) {
                            // Each artist as a pin badge: round photo in an ink ring
                            // with a hard shadow, the name in handwriting.
                            HStack(spacing: 14) {
                                CoverView(track: a.cover, size: 48, corner: 24)
                                    .overlay(Circle().strokeBorder(Color.grailInk, lineWidth: 1.5))
                                    .background(Circle().fill(Color.grailInk).offset(x: 2, y: 2))
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(a.name).font(.grailHand(18)).foregroundStyle(Color.grailText).lineLimit(1)
                                    Text(L("{0} albums", a.albums) + " · " + L("{0} tracks", a.tracks))
                                        .font(.caption).foregroundStyle(.secondary)
                                }
                            }
                            .padding(.vertical, 2)
                        }
                    }
                }
                // Rows sit on the cream page, not on white.
                .listRowBackground(Color.clear)
            }
            .listStyle(.plain)
            .grailTabHeader(L("Artists"), search: $query, prompt: L("Artist")) {
                Menu {
                    Picker(L("Sort"), selection: $sort) {
                        ForEach(ArtistSort.allCases) { Text(L($0.rawValue)).tag($0) }
                    }
                    Toggle(L("Only saved on phone"), isOn: $savedOnly)
                } label: {
                    Image(systemName: "arrow.up.arrow.down").grailChip()
                }
                .accessibilityLabel(L("Sort"))
            }
            .refreshable { await library.sync(force: true) }
            .withMiniPlayer()
        }
    }
}

/// An artist in the library: their albums and tracks, and the catalog page
/// (everything else they made) when the server is reachable.
struct LibraryArtistView: View {
    let name: String

    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var downloads: DownloadStore
    @EnvironmentObject private var connectivity: Connectivity
    @EnvironmentObject private var router: Router
    /// Their photo, from the catalog page; a cover stands in until then.
    @State private var photo: String?

    var body: some View {
        let tracks = libraryTracks(library, artist: name)
        let albumKeys = Set(tracks.filter { $0.displayAlbumArtist.lowercased() == name.lowercased() }.map(\.albumKey))
        let albums = library.albums.filter { albumKeys.contains($0.id) }
            .sorted { ($0.year ?? 0) > ($1.year ?? 0) }
        let playable = tracks.filter { player.canPlay($0) }
        List {
            Group {
                VStack(spacing: 10) {
                    ArtistPass(name: name,
                               line: [albums.isEmpty ? nil : L("{0} albums", albums.count),
                                      L("{0} tracks", tracks.count)]
                                .compactMap { $0 }.joined(separator: " · "),
                               photoURL: photo, fallback: albums.first?.cover ?? tracks.first)
                        .padding(.bottom, 6)
                    HStack(spacing: 12) {
                        Button {
                            if !playable.isEmpty { player.play(playable, startAt: 0, whole: true) }
                        } label: { Label(L("Play"), systemImage: "play.fill").frame(maxWidth: .infinity) }
                        .buttonStyle(GrailButtonStyle(prominent: true))
                        Button { player.playShuffled(tracks) } label: {
                            Label(L("Shuffle"), systemImage: "shuffle").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(GrailButtonStyle(prominent: false))
                    }
                    .disabled(playable.isEmpty)
                    if connectivity.isOnline {
                        Button { router.go(.artist(name)) } label: {
                            HStack(spacing: 6) {
                                Text(L("Find more by {0}", name)).lineLimit(1)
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
    
                if !albums.isEmpty {
                    PageSection(title: L("Albums"), subtitle: nil) {
                        ForEach(albums) { album in
                            // On the shelf, as on the Albums tab.
                            AlbumSpine(album: album)
                                .background(NavigationLink(value: Route.album(album.id)) { EmptyView() }.opacity(0))
                                .listRowInsets(EdgeInsets(top: 2, leading: 16, bottom: 2, trailing: 18))
                                .listRowSeparator(.hidden)
                        }
                    }
                }
                PageSection(title: L("Tracks"), subtitle: nil) {
                    ForEach(tracks) { t in
                        TrackRow(track: t).onTapGesture {
                            if let i = playable.firstIndex(of: t) { player.play(playable, startAt: i) }
                            else { player.message = L("Not saved on this phone — connect to the server to stream it") }
                        }
                    }
                }
                SimilarArtistsSection(artist: name)
            }
            // Rows sit on the cream page, not on white.
            .listRowBackground(Color.clear)
        }
        .listStyle(.plain)
        .navigationBarTitleDisplayMode(.inline)
        .task(id: connectivity.isOnline) {
            if photo == nil { photo = APIClient.shared.keptArtistPage(name)?.info.imageURL }
            if photo == nil && connectivity.isOnline {
                photo = (try? await APIClient.shared.artistPage(name))?.info.imageURL
            }
        }
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Menu {
                    if connectivity.isOnline {
                        Button { downloads.save(tracks) } label: {
                            Label(L("Save all to phone"), systemImage: "arrow.down.circle")
                        }
                    }
                    Button { player.enqueue(playable) } label: { Label(L("Add to queue"), systemImage: "text.append") }
                    AddToPlaylistMenu(tracks: tracks)
                    ArtistBlockButtons(name: name)
                } label: {
                    Image(systemName: "ellipsis.circle")
                }
            }
        }
        .withMiniPlayer()
    }
}
