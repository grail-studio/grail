import SwiftUI

/// Artists taken out by hand: hidden by this person (only for them), and,
/// for the admin, blocked for everyone. The server leaves them out of what
/// it answers; after a change the library is fetched again.
@MainActor
final class ArtistBlocks: ObservableObject {
    static let shared = ArtistBlocks()

    @Published private(set) var hidden: [String] = []
    @Published private(set) var blocked: [String] = []

    private struct Lists: Decodable { let hidden: [String]; let blocked: [String] }
    private struct Hidden: Decodable { let hidden: [String] }
    private struct Blocked: Decodable { let blocked: [String] }

    func load() async {
        if let l = try? await APIClient.shared.get("/api/artists/hidden", as: Lists.self) {
            hidden = l.hidden
            blocked = l.blocked
        }
    }

    func hide(_ name: String, _ on: Bool = true, library: LibraryStore) async {
        if let data = try? await APIClient.shared.request("/api/artists/hide", method: "POST",
                                                          json: ["name": name, "hidden": on]),
           let h = try? JSONDecoder().decode(Hidden.self, from: data) {
            hidden = h.hidden
        }
        await library.sync(force: true)
    }

    func block(_ name: String, _ on: Bool = true, library: LibraryStore) async {
        if let data = try? await APIClient.shared.request("/api/artists/block", method: "POST",
                                                          json: ["name": name, "blocked": on]),
           let b = try? JSONDecoder().decode(Blocked.self, from: data) {
            blocked = b.blocked
        }
        await library.sync(force: true)
    }
}

/// The two entries of an artist's ⋯ menu: hide for me, and for the admin
/// block for everyone. Online only.
struct ArtistBlockButtons: View {
    let name: String
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var connectivity: Connectivity
    @ObservedObject private var blocks = ArtistBlocks.shared

    var body: some View {
        if connectivity.isOnline {
            Divider()
            Button(role: .destructive) {
                Task { await blocks.hide(name, library: library) }
            } label: { Label(L("Hide artist"), systemImage: "eye.slash") }
            if connectivity.user?.isAdmin == true {
                Button(role: .destructive) {
                    Task { await blocks.block(name, library: library) }
                } label: { Label(L("Block for everyone"), systemImage: "nosign") }
            }
        }
    }
}

/// Settings: the hidden (and, for the admin, blocked) artists, each with a
/// way back.
struct ArtistBlocksSection: View {
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var connectivity: Connectivity
    @ObservedObject private var blocks = ArtistBlocks.shared

    var body: some View {
        Section {
            if blocks.hidden.isEmpty {
                Text(L("Nothing yet.")).foregroundStyle(.secondary)
            }
            ForEach(blocks.hidden, id: \.self) { name in
                row(name, action: L("Show this artist again")) { await blocks.hide(name, false, library: library) }
            }
        } header: {
            Text(L("Hidden artists"))
        } footer: {
            Text(L("Hidden artists are left out of your library, search, Discover, moods and radio. Only for you."))
        }
        .task { await blocks.load() }
        if connectivity.user?.isAdmin == true, !blocks.blocked.isEmpty {
            Section {
                ForEach(blocks.blocked, id: \.self) { name in
                    row(name, action: L("Unblock")) { await blocks.block(name, false, library: library) }
                }
            } header: {
                Text(L("Blocked for everyone"))
            } footer: {
                Text(L("Blocked artists are never downloaded, shown or played, for anyone."))
            }
        }
    }

    private func row(_ name: String, action: String, _ undo: @escaping () async -> Void) -> some View {
        HStack {
            Text(name).lineLimit(1)
            Spacer()
            Button(action) { Task { await undo() } }.font(.footnote)
        }
    }
}
