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
    @AppStorage("levelLoudness") private var levelLoudness = true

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
                        Text(L("Status"))
                        Spacer()
                        Text(statusText).foregroundStyle(.secondary)
                    }
                    Button(L("Check now"), action: saveServer)
                } header: {
                    Text(L("Server"))
                } footer: {
                    Text(L("When the server can't be reached, the app plays what is saved on the phone."))
                }

                Section(L("Account")) {
                    switch connectivity.state {
                    case .online:
                        LabeledContent(L("Signed in as"), value: connectivity.user?.username ?? "")
                        Button(L("Sign out"), role: .destructive) {
                            Task {
                                await APIClient.shared.logout()
                                RecentSearches.shared.clear()
                                connectivity.setSignedIn(nil)
                            }
                        }
                    case .signedOut:
                        TextField(L("Username"), text: $username)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                            .textContentType(.username)
                        SecureField(L("Password"), text: $password)
                            .textContentType(.password)
                        Button {
                            signIn()
                        } label: {
                            if busy { ProgressView() } else { Text(L("Sign in")) }
                        }
                        .disabled(busy || username.isEmpty || password.isEmpty)
                    default:
                        Text(connectivity.user.map { L("Signed in as {0} — server not reachable now", $0.username) }
                             ?? L("Connect to the server to sign in"))
                            .foregroundStyle(.secondary)
                    }
                    if let error {
                        Text(error).foregroundStyle(.red).font(.footnote)
                    }
                }

                if connectivity.isOnline, connectivity.user?.isAdmin == true {
                    Section {
                        NavigationLink { AdminView() } label: { Label(L("Server admin"), systemImage: "wrench.and.screwdriver") }
                    } footer: {
                        Text(L("People, speakers, sharing and the server's library."))
                    }
                }

                Section(L("Library")) {
                    LabeledContent(L("Tracks"), value: "\(library.tracks.count)")
                    LabeledContent(L("Albums"), value: "\(library.albums.count)")
                    LabeledContent(L("Last synced"), value: library.lastSync.map {
                        $0.formatted(.relative(presentation: .named))
                    } ?? L("Never"))
                    Button {
                        Task { await library.sync(force: true) }
                    } label: {
                        if library.syncing { ProgressView() } else { Text(L("Sync now")) }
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
                            Label(L("Choose files or a folder"), systemImage: "square.and.arrow.up")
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
                                Text(L("Filing {0}", (now as NSString).lastPathComponent) + (s.waiting > 1 ? L(" · {0} more waiting", s.waiting - 1) : ""))
                                    .font(.footnote).foregroundStyle(.secondary)
                            }
                            if !s.log.isEmpty {
                                Button(L("Clear list")) { Task { await uploads.clear() } }
                                    .font(.footnote)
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
                        Text(L("Add music"))
                    } footer: {
                        Text(L("Music from Files on this phone goes to the server, whole albums too. Grail identifies each track, tags it, adds the cover and files it into the library. Keep the app open while it sends."))
                    }
                    .task { await uploads.refresh() }
                }

                Section(L("Appearance")) {
                    Picker(L("Theme"), selection: $theme) {
                        ForEach(AppTheme.allCases) { Text(L($0.rawValue)).tag($0) }
                    }
                    .pickerStyle(.segmented)
                    .onChange(of: theme) { AppTheme.apply() }
                    Picker(L("Language"), selection: Binding(get: { I18n.shared.choice },
                                                             set: { I18n.shared.choice = $0 })) {
                        Text(L("As the phone")).tag("")
                        ForEach(I18n.shared.languages) { Text($0.name).tag($0.code) }
                    }
                }

                if connectivity.isOnline { ArtistBlocksSection() }

                Section {
                    Toggle(L("Even out loudness"), isOn: $levelLoudness)
                        .onChange(of: levelLoudness) { player.applyLevel() }
                } footer: {
                    Text(L("Loud recordings are turned down so one track isn't much louder than the next."))
                }

                Section {
                    Toggle(L("Speaker on the lock screen"), isOn: $lockScreen)
                        .onChange(of: lockScreen) { player.followRemote() }
                    Toggle(L("Volume buttons turn the speaker"), isOn: $volumeButtons)
                        .onChange(of: volumeButtons) { player.followRemote() }
                        .disabled(!lockScreen)
                } header: {
                    Text(L("Speakers and jams"))
                } footer: {
                    Text(L("Shows what a speaker or a jam plays on the lock screen, with working buttons. With the volume buttons on the speaker, the phone's own volume can't be changed while it plays. Not while headphones are connected, so they can't stop the speaker. The phone plays silence meanwhile, which uses a little battery."))
                }

                Section(L("On this phone")) {
                    LabeledContent(L("Saved tracks"), value: "\(downloads.saved.count)")
                    LabeledContent(L("Space used"), value: ByteCountFormatter.string(fromByteCount: downloads.totalBytes, countStyle: .file))
                    if !live.value.isEmpty {
                        LabeledContent(L("Downloading"), value: "\(live.value.count)")
                    }
                    if !downloads.failed.isEmpty {
                        Button(L("Retry {0} failed", downloads.failed.count)) {
                            downloads.retryFailed(library.tracks)
                        }
                        .disabled(!connectivity.isOnline)
                    }
                    Button(L("Save all liked tracks")) {
                        downloads.save(library.tracks.filter { library.isLiked($0.id) })
                    }
                    .disabled(!connectivity.isOnline)
                    Button(L("Remove all saved tracks"), role: .destructive) { confirmRemoveAll = true }
                        .disabled(downloads.saved.isEmpty && live.value.isEmpty)
                }

                Section {
                    LabeledContent(L("Plays waiting to sync"), value: "\(PlayJournal.shared.unsentCount)")
                } footer: {
                    Text(L("Plays made on the phone, online or not, reach the server (for the radio) whenever it is reachable."))
                }

                Section {
                    LabeledContent(L("Version"), value: About.version)
                    LabeledContent(L("Made by")) {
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
                        .navigationTitle(L("Why “Grail”?"))
                    } label: {
                        Label(L("Why “Grail”?"), systemImage: "sparkles")
                    }
                    Link(destination: About.email) {
                        Label(L("Write to us"), systemImage: "envelope")
                    }
                    if let coffee = About.coffee {
                        Link(destination: coffee) {
                            Label(L("Buy me a coffee"), systemImage: "cup.and.saucer")
                        }
                    }
                    Link(destination: About.source) {
                        Label(L("Source code"), systemImage: "chevron.left.forwardslash.chevron.right")
                    }
                } header: {
                    Text(L("About"))
                } footer: {
                    Text(L("Grail is free and open source (AGPL-3.0). Ideas, bugs and questions are welcome by email or on GitHub."))
                }
                }
                // Cards in the app's colours, light or dark, instead of system ones.
                .listRowBackground(Color.grailCard)
                .foregroundStyle(Color.grailText)
            }
            .scrollContentBackground(.hidden)
            .background(PaperBackground().ignoresSafeArea())
            .grailHeader(L("Settings"), leading: { ConnectionBadge() }) {
                Button { dismiss() } label: { Text(L("Done")).font(.grailHand(17)).grailChip() }
                    .keyboardShortcut(.defaultAction)
            }
            .fileImporter(isPresented: $pickingMusic, allowedContentTypes: UploadStore.pickerTypes,
                          allowsMultipleSelection: true) { result in
                if case .success(let urls) = result { uploads.send(urls) }
            }
            .confirmationDialog(L("Remove all {0} saved tracks from this phone?", downloads.saved.count),
                                isPresented: $confirmRemoveAll, titleVisibility: .visible) {
                Button(L("Remove all"), role: .destructive) { downloads.removeAll() }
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
        case .checking: return L("Checking…")
        case .notConfigured: return L("Not set")
        case .offline: return L("Unreachable")
        case .signedOut: return L("Reachable, not signed in")
        case .online: return L("Connected")
        }
    }

    private func saveServer() {
        error = nil
        guard let url = AppConfig.normalize(serverText) else {
            error = L("That doesn't look like a server address")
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
        .accessibilityLabel(L("Ukraine"))
    }
}

/// Who makes Grail and where to reach them (Settings → About).
enum About {
    static var developer: String { L("Grail Studio") }
    static let email = URL(string: "mailto:grailstudio.dev@gmail.com?subject=Grail")!
    /// Buy Me a Coffee page; nil hides the row.
    static let coffee: URL? = URL(string: "https://buymeacoffee.com/grailstudio")
    static let source = URL(string: "https://github.com/grail-studio/grail")!
    static var why: String { L("Record collectors call the release they hunt for longest, the rare pressing or the one perfect copy, their grail. Grail is built around that hunt: it searches Soulseek for the best copy of a record, lossless when there is one, and adds it to a library that is yours and lives on your own machine. Every album you keep is a small grail you found.") }

    static var version: String {
        let info = Bundle.main.infoDictionary
        let v = info?["CFBundleShortVersionString"] as? String ?? "?"
        let b = info?["CFBundleVersion"] as? String
        return b.map { "\(v) (\($0))" } ?? v
    }
}
