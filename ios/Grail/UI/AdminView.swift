import SwiftUI
import UIKit

/// Settings → Server admin: everything the web's admin pages can do, plus
/// what was scattered over the web app (sharing, lyrics). Admins only.
struct AdminView: View {
    @StateObject private var runner = AdminRunner()
    @State private var settings: ServerSettings?
    @State private var hasSources: Bool?
    @State private var update: APIClient.UpdateStatus?

    // Every row is there from the start (greyed until what it needs has
    // loaded), so the menu doesn't grow and jump while it loads.
    var body: some View {
        AdminPage(L("Server admin"), runner) {
            Section {
                NavigationLink { AdminUpdateView() } label: {
                    LabeledContent {
                        if let update {
                            Text(update.available ? L("{0} is out", update.latest) : update.version == "dev" ? L("from source") : update.version == "unknown" ? L("an older version") : update.version)
                                .foregroundStyle(update.available ? Color.accentColor : .secondary)
                        } else {
                            ProgressView().controlSize(.small)
                        }
                    } label: {
                        Label(L("Updates"), systemImage: "arrow.triangle.2.circlepath")
                    }
                }
            }
            Section {
                NavigationLink { AdminPeopleView() } label: { Label(L("People"), systemImage: "person.2") }
                NavigationLink { AdminSpeakersView() } label: { Label(L("Speakers"), systemImage: "hifispeaker") }
            }
            if hasSources != false {
                Section {
                    NavigationLink { AdminSourcesView() } label: { Label(L("Sources: Soulseek and YouTube"), systemImage: "arrow.down.circle") }
                        .disabled(hasSources == nil)
                }
            }
            Section {
                NavigationLink { AdminSharingView() } label: { Label(L("Sharing on Soulseek"), systemImage: "arrow.up.circle") }
                NavigationLink { AdminLyricsView() } label: { Label(L("Lyrics for the library"), systemImage: "text.quote") }
                NavigationLink { AdminBlockedView() } label: { Label(L("Blocked artists"), systemImage: "nosign") }
                NavigationLink { AdminScanView() } label: { Label(L("Scan the music folder"), systemImage: "folder") }
                    .disabled(settings == nil)
            }
            Section {
                NavigationLink { if let settings { AdminSoulseekView(settings: settings) } } label: { Label(L("Soulseek account"), systemImage: "person.badge.key") }
                NavigationLink { if let settings { AdminSettingsView(settings: settings) } } label: { Label(L("Sources and keys"), systemImage: "key") }
                NavigationLink { if let settings { AdminFileView(settings: settings) } } label: { Label(L("Settings file"), systemImage: "doc.text") }
            }
            .disabled(settings == nil)
        } load: {
            // All three at once: the slowest one sets how long it takes.
            async let sources = try? APIClient.shared.sources()
            async let status = try? APIClient.shared.updateStatus()
            async let loaded = APIClient.shared.serverSettings()
            hasSources = await sources != nil
            update = await status
            settings = try await loaded
        }
    }
}

/// The server's version and the newest release: update now, or let it
/// update by itself at night (updates.py on the server).
private struct AdminUpdateView: View {
    @StateObject private var runner = AdminRunner()
    @State private var status: APIClient.UpdateStatus?
    @State private var asking = false
    @State private var waiting = false

    var body: some View {
        AdminPage(L("Updates"), runner) {
            if let s = status {
                Section {
                    LabeledContent(L("This server"), value: s.version == "dev" ? L("built from source") : s.version == "unknown" ? L("an older version") : s.version)
                    if !s.latest.isEmpty { LabeledContent(L("Newest release"), value: s.latest) }
                    if let url = URL(string: s.releaseURL), !s.releaseURL.isEmpty {
                        Link(L("What's new"), destination: url)
                    }
                } footer: {
                    if waiting || s.updating {
                        Text(L("Updating… the server is back in a minute or two."))
                    } else if !s.available {
                        Text(L("Up to date."))
                    }
                }
                if s.canUpdate {
                    Section {
                        if s.available && !(waiting || s.updating) {
                            Button(L("Update now")) { asking = true }
                        }
                        Toggle(L("Update by itself"), isOn: Binding(get: { s.auto }, set: { on in
                            runner.run({
                                _ = try await APIClient.shared.saveServerSettings(["auto_update": on ? "true" : "false"])
                                status = try await APIClient.shared.updateStatus()
                            })
                        }))
                    } footer: {
                        Text(L("By itself: a new release is installed at night, between 4 and 5."))
                    }
                } else {
                    Section {
                        Text(s.manual).font(.system(.footnote, design: .monospaced)).textSelection(.enabled)
                    } header: {
                        Text(L("Update by hand"))
                    } footer: {
                        Text(L("In Grail's folder on the server. Running the installer again once adds the Update key here."))
                    }
                }
            }
        } load: {
            status = try await APIClient.shared.updateStatus(fresh: true)
        }
        .confirmationDialog(L("Update Grail now?"), isPresented: $asking, titleVisibility: .visible) {
            Button(L("Update now")) {
                runner.run({
                    try await APIClient.shared.startUpdate()
                    waiting = true
                })
            }
        } message: {
            Text(L("The server restarts: music stops for a minute or two."))
        }
    }
}

/// Which sources Get and the catalog search use: the same switches as the
/// web's Settings → Sources.
private struct AdminSourcesView: View {
    @StateObject private var runner = AdminRunner()
    @State private var sources: APIClient.Sources?

    var body: some View {
        AdminPage(L("Sources"), runner) {
            if let sources {
                Section {
                    Toggle(isOn: binding("soulseek")) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("Soulseek")
                            Text(sources.soulseek.connected ? L("Connected as {0}", sources.soulseek.user ?? "") : L("Not connected"))
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
                    Toggle(isOn: binding("youtube")) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("YouTube")
                            Text(L("Only when you choose it: lossy, as a fallback."))
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
                } footer: {
                    Text(L("Off: Grail doesn't search or download there, for everyone on this server."))
                }
            }
        } load: {
            sources = try await APIClient.shared.sources()
        }
    }

    private func binding(_ name: String) -> Binding<Bool> {
        Binding(get: { sources?.sources[name] ?? false }, set: { on in
            runner.run({ sources = try await APIClient.shared.setSource(name, on: on) })
        })
    }
}

// MARK: The frame every admin page has

/// Runs a page's calls one at a time and keeps the last error.
@MainActor
final class AdminRunner: ObservableObject {
    @Published var busy = false
    @Published var error: String?
    @Published var note: String?

    /// `work`, then `after` (the page's reload) whether it worked or not, so
    /// the switches show what the server really has.
    func run(note: String? = nil, _ work: @escaping () async throws -> Void, after: (() async throws -> Void)? = nil) {
        guard !busy else { return }
        busy = true
        error = nil
        self.note = nil
        Task {
            do {
                try await work()
                if let note { self.note = note }
            } catch { self.error = error.localizedDescription }
            try? await after?()
            busy = false
        }
    }
}

private struct AdminPage<Content: View>: View {
    private let title: String
    @ObservedObject private var runner: AdminRunner
    private let content: () -> Content
    private let load: () async throws -> Void
    @Environment(\.dismiss) private var dismiss

    init(_ title: String, _ runner: AdminRunner, @ViewBuilder content: @escaping () -> Content,
         load: @escaping () async throws -> Void) {
        self.title = title
        self.runner = runner
        self.content = content
        self.load = load
    }

    var body: some View {
        Form {
            Group {
                if let error = runner.error {
                    Text(error).font(.footnote).foregroundStyle(.red)
                } else if let note = runner.note {
                    Label(note, systemImage: "checkmark").font(.footnote)
                }
                content()
            }
            .listRowBackground(Color.grailCard)
            .foregroundStyle(Color.grailText)
        }
        .disabled(runner.busy)
        .scrollContentBackground(.hidden)
        .scrollDismissesKeyboard(.interactively)
        .background(PaperBackground().ignoresSafeArea())
        .grailHeader(title, leading: {
            Button { dismiss() } label: { Image(systemName: "chevron.left").grailChip() }
                .buttonStyle(.plain)
                .accessibilityLabel(L("Back"))
        }, trailing: {
            if runner.busy { ProgressView() }
        })
        .task { await reload() }
        .refreshable { await reload() }
    }

    private func reload() async {
        do {
            try await load()
        } catch is CancellationError {
        } catch let e as URLError where e.code == .cancelled {
        } catch { runner.error = error.localizedDescription }
    }
}

// MARK: People

private struct AdminPeopleView: View {
    @StateObject private var runner = AdminRunner()
    @EnvironmentObject private var connectivity: Connectivity
    @State private var users: [AdminUser] = []
    @State private var name = ""
    @State private var password = ""
    @State private var admin = false
    @State private var renewing: AdminUser?
    @State private var newPassword = ""
    @State private var deleting: AdminUser?

    var body: some View {
        AdminPage(L("People"), runner) {
            ForEach(users) { u in
                Section {
                    LabeledContent(u.username, value: u.id == connectivity.user?.id ? L("You") : "")
                        .font(.headline)
                    Toggle(L("Admin"), isOn: Binding(get: { u.isAdmin }, set: { on in
                        runner.run({ try await APIClient.shared.adminSetAdmin(u.id, on) }, after: load)
                    }))
                    // Without this they'd lock themselves out of this page by accident.
                    .disabled(u.id == connectivity.user?.id)
                    Button(L("New password…")) { newPassword = ""; renewing = u }
                    if u.id != connectivity.user?.id {
                        Button(L("Delete {0}", u.username), role: .destructive) { deleting = u }
                            .foregroundStyle(.red)
                    }
                }
            }
            Section(L("Add someone")) {
                TextField(L("Username"), text: $name)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
                SecureField(L("Password, 6 characters or more"), text: $password)
                    .textContentType(.newPassword)
                Toggle(L("Admin"), isOn: $admin)
                Button(L("Add")) {
                    let who = name.trimmingCharacters(in: .whitespaces)
                    runner.run(note: L("{0} can sign in now", who), {
                        try await APIClient.shared.adminAddUser(name: who, password: password, isAdmin: admin)
                        name = ""; password = ""; admin = false
                    }, after: load)
                }
                .disabled(name.trimmingCharacters(in: .whitespaces).isEmpty || password.count < 6)
            }
        } load: { try await load() }
        .alert(L("New password for {0}", renewing?.username ?? ""),
               isPresented: Binding(get: { renewing != nil }, set: { if !$0 { renewing = nil } }),
               presenting: renewing) { u in
            SecureField(L("6 characters or more"), text: $newPassword)
            Button(L("Save")) {
                let text = newPassword
                runner.run(note: L("Password changed"), { try await APIClient.shared.adminSetPassword(u.id, text) })
            }
            Button(L("Cancel"), role: .cancel) {}
        }
        .confirmationDialog(L("Delete {0}?", deleting?.username ?? ""),
                            isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } }),
                            titleVisibility: .visible, presenting: deleting) { u in
            Button(L("Delete {0}", u.username), role: .destructive) {
                runner.run({ try await APIClient.shared.adminDeleteUser(u.id) }, after: load)
            }
        } message: { _ in
            Text(L("Their playlists and likes are removed. Tracks they downloaded stay in the library."))
        }
    }

    private func load() async throws { users = try await APIClient.shared.adminUsers() }
}

// MARK: Speakers

private struct AdminSpeakersView: View {
    @StateObject private var runner = AdminRunner()
    @State private var speakers: [AdminSpeaker] = []
    @State private var users: [AdminUser] = []
    @State private var live: [String: Speaker] = [:]
    @State private var pending: [PendingSpeaker] = []
    @State private var found: FoundSpeakers?
    @State private var searching = false
    @State private var adding: FoundSpeakers.Item?
    @State private var addingName = ""
    @State private var name = ""
    @State private var renewing: AdminSpeaker?
    @State private var deleting: AdminSpeaker?

    var body: some View {
        AdminPage(L("Speakers"), runner) {
            Section {
                Button { Task { await search() } } label: {
                    HStack {
                        Label(searching ? L("Searching…") : L("Search for speakers"), systemImage: "magnifyingglass")
                        Spacer()
                        if searching { ProgressView() }
                    }
                }
                .disabled(searching)
                ForEach(fresh) { item in
                    HStack {
                        VStack(alignment: .leading) {
                            Text(item.name)
                            Text("\(item.place) · \(item.detail)")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button { addingName = item.name; adding = item } label: {
                            // The page colours its text: on the filled button that would be ink on ink.
                            Text(L("Add")).foregroundStyle(.white)
                        }
                        .buttonStyle(.borderedProminent)
                    }
                }
            } footer: {
                if let found, !searching {
                    if !found.finder {
                        Text(L("The speaker finder isn't running on the server. Run the installer once more in Grail's folder: it brings the setup up to date and keeps your music."))
                    } else if fresh.isEmpty {
                        Text(L("Nothing new found. The speaker has to be on and in the same network as the server; a Bluetooth one in pairing mode and near the server."))
                    }
                }
            }
            if !pending.isEmpty {
                Section(L("Wants to connect")) {
                    ForEach(pending) { p in
                        HStack {
                            VStack(alignment: .leading) {
                                Text(p.name)
                                Text(L("Code {0}", p.code)).font(.caption).foregroundStyle(.secondary)
                            }
                            Spacer()
                            Button(L("Dismiss")) { answer(p, false) }.buttonStyle(.bordered)
                            Button { answer(p, true) } label: { Text(L("Add")).foregroundStyle(.white) }
                                .buttonStyle(.borderedProminent)
                        }
                    }
                }
            }
            ForEach(speakers) { sp in
                Section {
                    LabeledContent(sp.name, value: status(sp)).font(.headline)
                    DisclosureGroup(L("Who may use it")) {
                        ForEach(users) { u in
                            Toggle(u.username, isOn: Binding(
                                get: { u.isAdmin || sp.members.contains(u.id) },
                                set: { on in
                                    let members = on ? sp.members + [u.id] : sp.members.filter { $0 != u.id }
                                    runner.run({ try await APIClient.shared.adminSetMembers(sp.id, members) }, after: load)
                                }))
                            .disabled(u.isAdmin)
                        }
                    }
                    if let line = command(sp) {
                        Button(L("Copy the start command")) {
                            // Has the speaker's token in it: gone from the clipboard in 5 minutes, and only on this phone.
                            UIPasteboard.general.setItems([["public.utf8-plain-text": line]],
                                                          options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(300)])
                            runner.note = L("Copied, for 5 minutes")
                        }
                    }
                    Button(L("New token…")) { renewing = sp }
                    Button(L("Delete {0}", sp.name), role: .destructive) { deleting = sp }
                        .foregroundStyle(.red)
                }
            }
            Section {
                TextField(L("Name, e.g. Kitchen"), text: $name)
                Button(L("Add")) {
                    let text = name.trimmingCharacters(in: .whitespaces)
                    runner.run(note: L("Added. Start it with its command"), {
                        try await APIClient.shared.adminAddSpeaker(name: text)
                        name = ""
                    }, after: load)
                }
                .disabled(name.trimmingCharacters(in: .whitespaces).isEmpty)
            } header: {
                Text(L("Add by hand"))
            } footer: {
                Text(L("Easier: start the speaker with only the server's address. It shows a code and appears at the top of this page. Admins may use every speaker."))
            }
        } load: { try await load() }
        .alert(L("Name in the app"), isPresented: Binding(get: { adding != nil }, set: { if !$0 { adding = nil } }),
               presenting: adding) { item in
            TextField(L("Name"), text: $addingName)
            Button(L("Add")) {
                let name = addingName
                runner.run(note: L("Added. It connects in a few seconds"), {
                    try await APIClient.shared.addFoundSpeaker(uid: item.uid, name: name)
                }, after: {
                    found = try? await APIClient.shared.foundSpeakers()
                    try await load()
                })
            }
            Button(L("Cancel"), role: .cancel) {}
        }
        .confirmationDialog(L("New token for {0}?", renewing?.name ?? ""),
                            isPresented: Binding(get: { renewing != nil }, set: { if !$0 { renewing = nil } }),
                            titleVisibility: .visible, presenting: renewing) { sp in
            Button(L("Issue a new token"), role: .destructive) {
                runner.run(note: L("Start the speaker with its new command"), { try await APIClient.shared.adminNewToken(sp.id) }, after: load)
            }
        } message: { _ in
            Text(L("The speaker stops working until it is started with the new one."))
        }
        .confirmationDialog(L("Delete {0}?", deleting?.name ?? ""),
                            isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } }),
                            titleVisibility: .visible, presenting: deleting) { sp in
            Button(L("Delete {0}", sp.name), role: .destructive) {
                runner.run({ try await APIClient.shared.adminDeleteSpeaker(sp.id) }, after: load)
            }
        }
    }

    private var fresh: [FoundSpeakers.Item] { (found?.speakers ?? []).filter { !$0.added } }

    /// The server looks around for a few seconds; show what turns up meanwhile.
    private func search() async {
        searching = true
        defer { searching = false }
        do {
            try await APIClient.shared.searchSpeakers()
            for _ in 0..<18 {
                try await Task.sleep(for: .seconds(2))
                found = try await APIClient.shared.foundSpeakers()
                if found?.finder == false { return }
            }
        } catch { runner.error = error.localizedDescription }
    }

    private func answer(_ p: PendingSpeaker, _ approve: Bool) {
        runner.run(note: approve ? L("{0} connects in a few seconds", p.name) : nil,
                   { try await APIClient.shared.answerSpeaker(code: p.code, approve: approve) }, after: load)
    }

    private func status(_ sp: AdminSpeaker) -> String {
        guard let l = live[sp.id], l.online else { return L("Offline") }
        return l.playingFor.map { L("For {0}", $0) } ?? L("Online")
    }

    private func command(_ sp: AdminSpeaker) -> String? {
        guard let token = sp.token, let server = AppConfig.serverURL?.absoluteString else { return nil }
        let name = sp.name.replacingOccurrences(of: "'", with: "'\\''")
        return "python -m player.cast_client --server \(server) --name '\(name)' --token \(token)"
    }

    private func load() async throws {
        let api = APIClient.shared
        speakers = try await api.adminSpeakers()
        users = try await api.adminUsers()
        live = Dictionary(((try? await api.speakers()) ?? []).map { ($0.id, $0) }, uniquingKeysWith: { a, _ in a })
        pending = (try? await api.pendingSpeakers()) ?? []
    }
}

// MARK: Sharing, lyrics, library

private struct AdminSharingView: View {
    @StateObject private var runner = AdminRunner()
    @State private var status: SharingStatus?

    var body: some View {
        AdminPage(L("Sharing"), runner) {
            Section {
                if let status {
                    Toggle(L("Share on Soulseek"), isOn: Binding(get: { status.enabled }, set: { on in
                        runner.run({ self.status = try await APIClient.shared.setSharing(on) }, after: load)
                    }))
                    LabeledContent(L("Files shared"), value: "\(status.fileCount)")
                    if status.enabled {
                        Button(L("Update from the playlist")) {
                            runner.run(note: L("Updated"), { self.status = try await APIClient.shared.syncSharing() })
                        }
                    }
                }
            } footer: {
                Text(L("Only the tracks in the playlist “Shared” are offered to other people, never the whole library. Off removes them all from sharing."))
            }
        } load: { try await load() }
    }

    private func load() async throws { status = try await APIClient.shared.sharing() }
}

private struct AdminLyricsView: View {
    @StateObject private var runner = AdminRunner()
    @State private var state: LyricsBackfill?
    @State private var soulseek = false

    var body: some View {
        AdminPage(L("Lyrics"), runner) {
            Section {
                if let state, state.running {
                    ProgressView(value: Double(state.done ?? 0), total: Double(max(state.total ?? 1, state.done ?? 0, 1))) {
                        Text(L("Looking: {0} of {1}", state.done ?? 0, state.total ?? 0))
                    }
                } else {
                    Toggle(L("Look on Soulseek too"), isOn: $soulseek)
                    Button(L("Find the missing lyrics")) {
                        runner.run({ state = try await APIClient.shared.startLyricsBackfill(soulseek: soulseek) })
                    }
                    if let done = state?.done, let total = state?.total {
                        LabeledContent(L("Last time"), value: L("{0} of {1} checked", done, total))
                    }
                }
            } footer: {
                Text(L("Goes through the library's tracks without lyrics. It runs on the server: you can close the app. With Soulseek it takes much longer."))
            }
        } load: { try await load() }
        .task(id: state?.running) {
            while state?.running == true, !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 3_000_000_000)
                if !Task.isCancelled { try? await load() }
            }
        }
    }

    private func load() async throws { state = try await APIClient.shared.lyricsBackfill() }
}

private struct AdminBlockedView: View {
    @StateObject private var runner = AdminRunner()
    @EnvironmentObject private var library: LibraryStore
    @State private var scan: BlockedScan?
    @State private var kept = Set<String>()
    @State private var checking = false
    @State private var confirm = false

    private var ids: [Int] {
        Array(Set((scan?.artists ?? []).filter { !kept.contains($0.name) }.flatMap { $0.tracks.map(\.id) }))
    }

    var body: some View {
        AdminPage(L("Blocked artists"), runner) {
            Section {
                Button(L("Check the library")) { check() }.disabled(checking)
                if let scan {
                    if scan.unchecked > 0 && checking {
                        LabeledContent(L("Checking artists"), value: L("{0} of {1}", scan.checked, scan.total))
                    } else if scan.unchecked == 0 && scan.artists.isEmpty {
                        Text(L("Nothing found"))
                    }
                }
            } footer: {
                Text(L("New downloads by artists from a blocked country are refused. This finds what got into the library earlier."))
            }
            if let scan, !scan.artists.isEmpty {
                Section {
                    ForEach(scan.artists) { a in
                        DisclosureGroup("\(a.name) · \(a.tracks.count)\(kept.contains(a.name) ? " · stays" : "")") {
                            Toggle(L("Delete"), isOn: Binding(
                                get: { !kept.contains(a.name) },
                                set: { on in if on { kept.remove(a.name) } else { kept.insert(a.name) } }))
                            ForEach(a.tracks) { t in
                                Text([t.artist, t.title, t.album].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · "))
                                    .font(.caption)
                            }
                        }
                    }
                    Button(L("Delete {0} tracks from the server…", ids.count), role: .destructive) { confirm = true }
                        .foregroundStyle(.red)
                        .disabled(checking || ids.isEmpty)
                }
            }
        } load: {}
        .confirmationDialog(L("Delete {0} tracks for good?", ids.count), isPresented: $confirm, titleVisibility: .visible) {
            Button(L("Delete {0} tracks", ids.count), role: .destructive) { delete(ids) }
        } message: {
            Text(L("The files are removed from the server's disk for everyone."))
        }
    }

    /// Unknown artists are looked up on the server in the background: ask
    /// again until all of them are checked.
    private func check() {
        checking = true
        runner.error = nil
        runner.note = nil
        Task {
            defer { checking = false }
            do {
                while !Task.isCancelled {
                    let fresh = try await APIClient.shared.blockedTracks()
                    scan = fresh
                    if fresh.unchecked == 0 { return }
                    try await Task.sleep(nanoseconds: 3_000_000_000)
                }
            } catch { runner.error = error.localizedDescription }
        }
    }

    private func delete(_ ids: [Int]) {
        runner.run({
            let result = try await APIClient.shared.deleteTracks(ids)
            runner.note = L("Deleted {0} tracks", result.deleted.count)
            if !result.errors.isEmpty { throw AdminFailure(text: L("{0} could not be deleted: {1}", result.errors.count, result.errors[0])) }
        }, after: {
            scan = try await APIClient.shared.blockedTracks()
            await library.sync(force: true)
        })
    }
}

private struct AdminFailure: LocalizedError {
    let text: String
    var errorDescription: String? { text }
}

private struct AdminScanView: View {
    @StateObject private var runner = AdminRunner()
    @State private var scan: LibraryScan?
    @State private var started = false

    var body: some View {
        AdminPage(L("Music folder"), runner) {
            Section {
                if scan?.running == true {
                    HStack { Text(L("Scanning…")); Spacer(); ProgressView() }
                } else {
                    Button(L("Scan now")) {
                        started = true
                        runner.run({ scan = try await APIClient.shared.startLibraryScan() })
                    }
                    if started, let scan {
                        Text(scan.added.map { $0 == 0 ? L("Nothing new") : L("Added {0} tracks", $0) } ?? L("The scan failed: see the server's log"))
                    }
                }
            } footer: {
                Text(L("Adds music copied into the library folder by hand. Nothing is moved or renamed."))
            }
        } load: { try await load() }
        .task(id: scan?.running) {
            while scan?.running == true, !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 2_000_000_000)
                if !Task.isCancelled { try? await load() }
            }
        }
    }

    private func load() async throws { scan = try await APIClient.shared.libraryScan() }
}

// MARK: Server settings

private struct AdminSoulseekView: View {
    @StateObject private var runner = AdminRunner()
    @State var settings: ServerSettings
    @State private var username = ""
    @State private var password = ""
    @State private var askNew = false
    @State private var created: APIClient.NewSoulseekAccount?

    private func item(_ key: String) -> ServerSettings.Item? { settings.settings.first { $0.key == key } }
    private var locked: Bool { item("soulseek_username")?.fromEnv == true }

    var body: some View {
        AdminPage(L("Soulseek account"), runner) {
            Section {
                LabeledContent(L("Status"), value: status)
                TextField(L("Username"), text: $username)
                    .textInputAutocapitalization(.never).autocorrectionDisabled().disabled(locked)
                SecureField(item("soulseek_password")?.isSet == true ? L("Saved; leave empty to keep") : L("Password"), text: $password)
                    .disabled(locked)
                Button(L("Save and connect")) {
                    runner.run(note: L("Connected"), {
                        try await APIClient.shared.soulseekLogin(username: username.trimmingCharacters(in: .whitespaces), password: password)
                        password = ""
                    }, after: load)
                }
                .disabled(locked || username.trimmingCharacters(in: .whitespaces).isEmpty)
            } footer: {
                Text(locked ? L("Set by the server's environment; change it there.")
                            : L("A name nobody has yet creates a new account on first login."))
            }
            if !locked {
                Section {
                    Button(L("Make a new account")) { askNew = true }
                    if let created {
                        LabeledContent(L("Username"), value: created.username).textSelection(.enabled)
                        LabeledContent(L("Password"), value: created.password).textSelection(.enabled)
                    }
                } footer: {
                    Text(created == nil ? L("Grail picks a free name and a password, and connects with them.")
                                        : L("Note the password down: it isn't shown again."))
                }
            }
        } load: {
            try await load()
            if username.isEmpty { username = item("soulseek_username")?.value ?? "" }
        }
        .confirmationDialog(L("Make a new Soulseek account for this server and switch to it?"),
                            isPresented: $askNew, titleVisibility: .visible) {
            Button(L("Make it")) {
                runner.run(note: L("Connected"), {
                    let acc = try await APIClient.shared.soulseekNewAccount()
                    created = acc
                    username = acc.username
                    password = ""
                }, after: load)
            }
        } message: {
            Text(L("The current login is replaced."))
        }
    }

    private var status: String {
        let s = settings.soulseek
        if !s.reachable { return L("slskd is not reachable") }
        if s.loggedIn { return L("Connected as {0}", s.username) }
        if s.connecting { return L("Connecting…") }
        return s.error.isEmpty ? L("Not connected") : s.error
    }

    private func load() async throws {
        if let fresh = try await APIClient.shared.serverSettings() { settings = fresh }
    }
}

/// Every setting the server describes, whatever they are; the Soulseek login
/// has its own page because saving it also connects.
private struct AdminSettingsView: View {
    @StateObject private var runner = AdminRunner()
    @State var settings: ServerSettings
    /// What was changed here and not saved yet.
    @State private var edited: [String: String] = [:]

    private var groups: [(id: String, label: String, items: [ServerSettings.Item])] {
        var out: [(id: String, label: String, items: [ServerSettings.Item])] = []
        for s in settings.settings where s.group != "soulseek" && s.group != "updates" {
            if let i = out.firstIndex(where: { $0.id == s.group }) { out[i].items.append(s) }
            else { out.append((s.group, s.groupLabel, [s])) }
        }
        return out
    }

    var body: some View {
        AdminPage(L("Sources and keys"), runner) {
            ForEach(groups, id: \.id) { group in
                Section(group.label) {
                    ForEach(group.items) { s in
                        VStack(alignment: .leading, spacing: 6) {
                            field(s).disabled(s.fromEnv)
                            let note = s.fromEnv ? L("Set by the server's environment ({0})", s.env ?? "") : s.help
                            if !note.isEmpty { Text(note).font(.caption).foregroundStyle(.secondary) }
                            if s.secret && s.isSet && !s.fromEnv {
                                Button(L("Remove the saved one"), role: .destructive) {
                                    runner.run(note: L("Removed"), {
                                        settings = try await APIClient.shared.saveServerSettings([:], clear: [s.key])
                                        edited[s.key] = nil
                                    })
                                }
                                .buttonStyle(.borderless).font(.caption).foregroundStyle(.red)
                            }
                        }
                    }
                }
            }
            Section {
                Button(L("Save")) {
                    runner.run(note: L("Saved"), {
                        settings = try await APIClient.shared.saveServerSettings(edited)
                        edited = [:]
                    })
                }
                .disabled(edited.isEmpty)
            }
        } load: {
            if let fresh = try await APIClient.shared.serverSettings() { settings = fresh }
        }
    }

    private func text(_ s: ServerSettings.Item) -> Binding<String> {
        Binding(get: { edited[s.key] ?? s.value },
                set: { edited[s.key] = $0 == s.value ? nil : $0 })
    }

    @ViewBuilder private func field(_ s: ServerSettings.Item) -> some View {
        switch s.kind {
        case "bool":
            Toggle(s.label, isOn: Binding(get: { text(s).wrappedValue == "true" },
                                          set: { text(s).wrappedValue = $0 ? "true" : "false" }))
        case "choice":
            Picker(s.label, selection: text(s)) {
                ForEach(s.choices, id: \.self) { Text(s.choiceLabel($0)).tag($0) }
            }
        default:
            Text(s.label)
            if s.secret {
                SecureField(s.isSet ? L("Saved; leave empty to keep") : L("Not set"), text: text(s))
            } else {
                TextField(L("Not set"), text: text(s), axis: .vertical)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
            }
        }
    }
}

private struct AdminFileView: View {
    @StateObject private var runner = AdminRunner()
    @State var settings: ServerSettings
    @State private var text = ""
    @State private var shown = false

    var body: some View {
        AdminPage(L("Settings file"), runner) {
            Section {
                if shown {
                    TextEditor(text: $text)
                        .font(.system(.footnote, design: .monospaced))
                        .textInputAutocapitalization(.never).autocorrectionDisabled()
                        .scrollContentBackground(.hidden)
                        .frame(minHeight: 280)
                    Button(L("Save the file")) {
                        runner.run(note: L("Saved"), {
                            settings = try await APIClient.shared.saveSettingsFile(text)
                            text = settings.raw
                        })
                    }
                    .disabled(text == settings.raw)
                } else {
                    Button(L("Show the file")) { text = settings.raw; shown = true }
                }
            } footer: {
                Text(L("{0} on the server. It holds passwords and keys as plain text.", settings.file))
            }
        } load: {
            // Not over something being edited.
            if !shown, let fresh = try await APIClient.shared.serverSettings() { settings = fresh }
        }
    }
}
