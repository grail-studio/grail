import SwiftUI

struct SettingsView: View {
    @EnvironmentObject private var connectivity: Connectivity
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var downloads: DownloadStore
    @ObservedObject private var live = DownloadProgress.shared
    @EnvironmentObject private var player: LocalPlayer
    @Environment(\.dismiss) private var dismiss
    @AppStorage(SilentCarrier.settingKey) private var lockScreen = true
    @AppStorage(VolumeButtons.settingKey) private var volumeButtons = false
    @AppStorage(AppTheme.settingKey) private var theme: AppTheme = .system

    @State private var serverText = AppConfig.serverURL?.absoluteString ?? ""
    @State private var username = ""
    @State private var password = ""
    @State private var busy = false
    @State private var error: String?
    @State private var confirmRemoveAll = false
    @ObservedObject private var uploads = UploadStore.shared
    @State private var pickingMusic = false

    var body: some View {
        NavigationStack {
            Form {
                Group {
                Section {
                    TextField("https://music.example.com", text: $serverText)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .onSubmit(saveServer)
                    HStack {
                        Text("Status")
                        Spacer()
                        Text(statusText).foregroundStyle(.secondary)
                    }
                    Button("Check now", action: saveServer)
                } header: {
                    Text("Server")
                } footer: {
                    Text("When the server can't be reached, the app plays what is saved on the phone.")
                }

                Section("Account") {
                    switch connectivity.state {
                    case .online:
                        LabeledContent("Signed in as", value: connectivity.user?.username ?? "")
                        Button("Sign out", role: .destructive) {
                            Task {
                                await APIClient.shared.logout()
                                RecentSearches.shared.clear()
                                connectivity.setSignedIn(nil)
                            }
                        }
                    case .signedOut:
                        TextField("Username", text: $username)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                            .textContentType(.username)
                        SecureField("Password", text: $password)
                            .textContentType(.password)
                        Button {
                            signIn()
                        } label: {
                            if busy { ProgressView() } else { Text("Sign in") }
                        }
                        .disabled(busy || username.isEmpty || password.isEmpty)
                    default:
                        Text(connectivity.user.map { "Signed in as \($0.username) — server not reachable now" }
                             ?? "Connect to the server to sign in")
                            .foregroundStyle(.secondary)
                    }
                    if let error {
                        Text(error).foregroundStyle(.red).font(.footnote)
                    }
                }

                if connectivity.isOnline, connectivity.user?.isAdmin == true {
                    Section {
                        NavigationLink { AdminView() } label: { Label("Server admin", systemImage: "wrench.and.screwdriver") }
                    } footer: {
                        Text("People, speakers, sharing and the server's library.")
                    }
                }

                Section("Library") {
                    LabeledContent("Tracks", value: "\(library.tracks.count)")
                    LabeledContent("Albums", value: "\(library.albums.count)")
                    LabeledContent("Last synced", value: library.lastSync.map {
                        $0.formatted(.relative(presentation: .named))
                    } ?? "never")
                    Button {
                        Task { await library.sync(force: true) }
                    } label: {
                        if library.syncing { ProgressView() } else { Text("Sync now") }
                    }
                    .disabled(!connectivity.isOnline || library.syncing)
                    if let e = library.lastError {
                        Text(e).foregroundStyle(.red).font(.footnote)
                    }
                }

                if connectivity.isOnline {
                    Section {
                        Button {
                            pickingMusic = true
                        } label: {
                            Label("Choose files or a folder", systemImage: "square.and.arrow.up")
                        }
                        .disabled(uploads.sending)
                        if uploads.sending {
                            VStack(alignment: .leading, spacing: 6) {
                                ProgressView(value: uploads.fraction)
                                    .tint(Color.grailPink)
                                Text(uploads.progressText)
                                    .font(.footnote).foregroundStyle(.secondary)
                            }
                        }
                        if let m = uploads.message {
                            Text(m).font(.footnote).foregroundStyle(.secondary)
                        }
                        if let s = uploads.status {
                            if let now = s.current {
                                Text("Filing \((now as NSString).lastPathComponent)" + (s.waiting > 1 ? " · \(s.waiting - 1) more waiting" : ""))
                                    .font(.footnote).foregroundStyle(.secondary)
                            }
                            ForEach(s.log.prefix(6)) { e in
                                HStack(alignment: .firstTextBaseline, spacing: 10) {
                                    Text(e.label)
                                        .font(.caption)
                                        .foregroundStyle(uploadTint(e.status))
                                        .frame(width: 74, alignment: .leading)
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(e.name).lineLimit(1)
                                        if let sub = e.status == "added" ? e.album : e.message, !sub.isEmpty {
                                            Text(sub).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                                        }
                                    }
                                }
                            }
                        }
                    } header: {
                        Text("Add music")
                    } footer: {
                        Text("Music from Files on this phone goes to the server, whole albums too. Grail identifies each track, tags it, adds the cover and files it into the library. Keep the app open while it sends.")
                    }
                    .task { await uploads.refresh() }
                }

                Section("Appearance") {
                    Picker("Theme", selection: $theme) {
                        ForEach(AppTheme.allCases) { Text($0.rawValue).tag($0) }
                    }
                    .pickerStyle(.segmented)
                    .onChange(of: theme) { AppTheme.apply() }
                }

                Section {
                    Toggle("Speaker on the lock screen", isOn: $lockScreen)
                        .onChange(of: lockScreen) { player.followRemote() }
                    Toggle("Volume buttons turn the speaker", isOn: $volumeButtons)
                        .onChange(of: volumeButtons) { player.followRemote() }
                        .disabled(!lockScreen)
                } header: {
                    Text("Speakers and jams")
                } footer: {
                    Text("Shows what a speaker or a jam plays on the lock screen, with working buttons. With the volume buttons on the speaker, the phone's own volume can't be changed while it plays. Not while headphones are connected, so they can't stop the speaker. The phone plays silence meanwhile, which uses a little battery.")
                }

                Section("On this phone") {
                    LabeledContent("Saved tracks", value: "\(downloads.saved.count)")
                    LabeledContent("Space used", value: ByteCountFormatter.string(fromByteCount: downloads.totalBytes, countStyle: .file))
                    if !live.value.isEmpty {
                        LabeledContent("Downloading", value: "\(live.value.count)")
                    }
                    if !downloads.failed.isEmpty {
                        Button("Retry \(downloads.failed.count) failed") {
                            downloads.retryFailed(library.tracks)
                        }
                        .disabled(!connectivity.isOnline)
                    }
                    Button("Save all liked tracks") {
                        downloads.save(library.tracks.filter { library.isLiked($0.id) })
                    }
                    .disabled(!connectivity.isOnline)
                    Button("Remove all saved tracks", role: .destructive) { confirmRemoveAll = true }
                        .disabled(downloads.saved.isEmpty && live.value.isEmpty)
                }

                Section {
                    LabeledContent("Plays waiting to sync", value: "\(PlayJournal.shared.unsentCount)")
                } footer: {
                    Text("Plays made on the phone, online or not, reach the server (for the radio) whenever it is reachable.")
                }

                Section {
                    LabeledContent("Version", value: About.version)
                    LabeledContent("Made by") {
                        HStack(spacing: 8) {
                            Text(About.developer)
                            UkraineFlag()
                        }
                    }
                    NavigationLink {
                        ScrollView {
                            Text(About.why)
                                .font(.body)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding()
                        }
                        .navigationTitle("Why “Grail”?")
                    } label: {
                        Label("Why “Grail”?", systemImage: "sparkles")
                    }
                    Link(destination: About.email) {
                        Label("Write to us", systemImage: "envelope")
                    }
                    if let coffee = About.coffee {
                        Link(destination: coffee) {
                            Label("Buy me a coffee", systemImage: "cup.and.saucer")
                        }
                    }
                    Link(destination: About.source) {
                        Label("Source code", systemImage: "chevron.left.forwardslash.chevron.right")
                    }
                } header: {
                    Text("About")
                } footer: {
                    Text("Grail is free and open source (AGPL-3.0). Ideas, bugs and questions are welcome by email or on GitHub.")
                }
                }
                // Cards in the app's colours, light or dark, instead of system ones.
                .listRowBackground(Color.grailCard)
                .foregroundStyle(Color.grailText)
            }
            .scrollContentBackground(.hidden)
            .background(PaperBackground().ignoresSafeArea())
            .grailHeader("Settings", leading: { ConnectionBadge() }) {
                Button { dismiss() } label: { Text("Done").font(.grailHand(17)).grailChip() }
                    .keyboardShortcut(.defaultAction)
            }
            .fileImporter(isPresented: $pickingMusic, allowedContentTypes: UploadStore.pickerTypes,
                          allowsMultipleSelection: true) { result in
                if case .success(let urls) = result { uploads.send(urls) }
            }
            .confirmationDialog("Remove all \(downloads.saved.count) saved tracks from this phone?",
                                isPresented: $confirmRemoveAll, titleVisibility: .visible) {
                Button("Remove all", role: .destructive) { downloads.removeAll() }
            }
        }
    }

    private func uploadTint(_ status: String) -> Color {
        switch status {
        case "added": return .green
        case "duplicate": return .secondary
        default: return .red
        }
    }

    private var statusText: String {
        switch connectivity.state {
        case .checking: return "Checking…"
        case .notConfigured: return "Not set"
        case .offline: return "Unreachable"
        case .signedOut: return "Reachable, not signed in"
        case .online: return "Connected"
        }
    }

    private func saveServer() {
        error = nil
        guard let url = AppConfig.normalize(serverText) else {
            error = "That doesn't look like a server address"
            return
        }
        if url != AppConfig.serverURL {
            AppConfig.serverURL = url
            serverText = url.absoluteString
        }
        connectivity.checkNow()
    }

    private func signIn() {
        busy = true
        error = nil
        Task {
            defer { busy = false }
            do {
                let user = try await APIClient.shared.login(username: username, password: password)
                password = ""
                connectivity.setSignedIn(user)
                await library.sync(force: true)
            } catch {
                self.error = error.localizedDescription
            }
        }
    }
}

/// A flat flag of Ukraine (the emoji waves on iPhone).
struct UkraineFlag: View {
    var body: some View {
        VStack(spacing: 0) {
            Color(red: 0, green: 0.341, blue: 0.718)
            Color(red: 1, green: 0.843, blue: 0)
        }
        .frame(width: 24, height: 16)
        .clipShape(RoundedRectangle(cornerRadius: 2))
        .accessibilityLabel("Ukraine")
    }
}

/// Who makes Grail and where to reach them (Settings → About).
enum About {
    static let developer = "Grail Studio"
    static let email = URL(string: "mailto:grailstudio.dev@gmail.com?subject=Grail")!
    /// Buy Me a Coffee page; nil hides the row.
    static let coffee: URL? = URL(string: "https://buymeacoffee.com/grailstudio")
    static let source = URL(string: "https://github.com/grail-studio/grail")!
    static let why = "Record collectors call the release they hunt for longest, the rare pressing or the one perfect copy, their grail. Grail is built around that hunt: it searches Soulseek for the best copy of a record, lossless when there is one, and adds it to a library that is yours and lives on your own machine. Every album you keep is a small grail you found."

    static var version: String {
        let info = Bundle.main.infoDictionary
        let v = info?["CFBundleShortVersionString"] as? String ?? "?"
        let b = info?["CFBundleVersion"] as? String
        return b.map { "\(v) (\($0))" } ?? v
    }
}
