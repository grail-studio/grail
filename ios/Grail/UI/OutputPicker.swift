import SwiftUI

/// Where the music plays: this iPhone, one of your browsers, or a speaker.
/// Picking one sends the current queue and place to it; the phone becomes
/// the remote. "This iPhone" takes the music back.
struct OutputPicker: View {
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var connectivity: Connectivity
    @EnvironmentObject private var jam: JamStore
    @Environment(\.dismiss) private var dismiss

    @State private var speakers: [Speaker] = []
    @State private var devices: [PlayerDevice] = []
    @State private var loading = true
    @State private var busy: String?
    /// A speaker someone else is listening on: the choice is open.
    @State private var asking: Speaker?

    var body: some View {
        NavigationStack {
            List {
                if let host = player.remote?.speakerName, player.jamHostID != nil {
                    Section {
                        Label(L("You're in {0}", host), systemImage: "person.2.fill").foregroundStyle(.tint)
                        Text(canPick ? L("Choose where it plays for everyone.")
                                     : L("The host chooses where it plays. Leave the jam to play your own music here or on a speaker."))
                            .font(.footnote).foregroundStyle(.secondary)
                        Button(role: .destructive) {
                            Task { await jam.leave(); dismiss() }
                        } label: {
                            Label(L("Leave the jam"), systemImage: "rectangle.portrait.and.arrow.right")
                        }
                    }
                    if canPick {
                        Section(L("Speakers")) {
                            if speakers.isEmpty {
                                Text(loading ? L("Looking for speakers…") : L("No speakers here.")).foregroundStyle(.secondary)
                            }
                            ForEach(speakers) { sp in
                                Button {
                                    pick(sp)
                                } label: {
                                    row(icon: "hifispeaker", name: sp.name,
                                        detail: sp.here == true ? L("Playing this jam") : detail(sp),
                                        selected: sp.here == true, working: busy == sp.id)
                                }
                                .disabled(!sp.online || sp.here == true || busy != nil)
                            }
                        }
                    }
                } else {
                Section {
                    Button {
                        Task {
                            busy = "phone"
                            await player.playOnPhone()
                            busy = nil
                            dismiss()
                        }
                    } label: {
                        row(icon: "iphone", name: L("This iPhone"),
                            detail: nil, selected: player.remote == nil, working: busy == "phone")
                    }
                    .disabled(player.remote == nil)
                }

                if !devices.isEmpty {
                    Section(L("Your devices")) {
                        ForEach(devices) { d in
                            Button {
                                Task {
                                    busy = d.id
                                    await player.playOn(device: d)
                                    busy = nil
                                    if player.remote?.speakerID == "device:\(d.id)" { dismiss() }
                                }
                            } label: {
                                row(icon: "laptopcomputer", name: d.name,
                                    detail: d.isActive ? L("Playing") : L("Browser"),
                                    selected: player.remote?.speakerID == "device:\(d.id)", working: busy == d.id)
                            }
                            .disabled(busy != nil)
                        }
                    }
                }

                Section(L("Speakers")) {
                    if !connectivity.isOnline {
                        Text(L("Speakers show up when the server is reachable.")).foregroundStyle(.secondary)
                    } else if loading && speakers.isEmpty {
                        HStack { ProgressView(); Text(L("Looking for speakers…")).foregroundStyle(.secondary) }
                    } else if speakers.isEmpty {
                        Text(L("No speakers yet. Start one on a computer with speakers; an admin adds it from the web app's device list."))
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                    ForEach(speakers) { sp in
                        Button {
                            pick(sp)
                        } label: {
                            row(icon: "hifispeaker", name: sp.name, detail: detail(sp),
                                selected: player.remote?.speakerID == sp.id, working: busy == sp.id)
                        }
                        .disabled(!sp.online || busy != nil)
                    }
                }
                }
            }
            .navigationTitle(L("Play on"))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button(L("Done")) { dismiss() } }
            }
            .confirmationDialog(asking.map { L("{0} is listening on {1}", $0.busyWith ?? L("Someone"), $0.name) } ?? "",
                                isPresented: Binding(get: { asking != nil }, set: { if !$0 { asking = nil } }),
                                titleVisibility: .visible, presenting: asking) { sp in
                Button(sp.busyWith.map { L("Join {0}'s jam", $0) } ?? L("Join their jam")) {
                    Task {
                        busy = sp.id
                        await jam.join(speaker: sp)
                        busy = nil
                        if player.jamHostID != nil { dismiss() } else { await load() }
                    }
                }
                Button(L("Stop their music, play mine"), role: .destructive) { play(sp, take: true) }
                Button(L("Cancel"), role: .cancel) {}
            } message: { _ in
                Text(L("In a jam you share one queue and both control it. Your own queue waits until you leave."))
            }
            .task { await load() }
            .refreshable { await load() }
        }
        .presentationDetents([.medium, .large])
    }

    private func pick(_ sp: Speaker) {
        if sp.busyWith != nil && sp.here != true { asking = sp } else { play(sp, take: false) }
    }

    private func play(_ sp: Speaker, take: Bool) {
        Task {
            busy = sp.id
            if player.jamHostID != nil {
                await player.playJam(on: sp, take: take)
                await load()
            } else {
                await player.playOn(sp, take: take)
                if player.remote?.speakerID == sp.id { dismiss() } else { await load() }
            }
            busy = nil
            // Someone started listening there since the list was loaded.
            if !take, let now = speakers.first(where: { $0.id == sp.id }), now.busyWith != nil { asking = now }
        }
    }

    /// A guest whose host lets guests choose the speaker.
    private var canPick: Bool { player.jamHostID != nil && jam.state.joined?.canPick != false }

    private func load() async {
        loading = true
        defer { loading = false }
        guard connectivity.isOnline else { return }
        async let sp = try? APIClient.shared.speakers(room: player.remote?.room ?? "me")
        async let dev = try? APIClient.shared.devices()
        if let list = await sp { speakers = list }
        // Browsers seen in the last minute; not this phone, not the speakers (listed above).
        if let list = await dev {
            devices = list.filter { !$0.isCastClient && $0.deviceID != AppConfig.deviceID && ($0.ageSec ?? 0) < 60 }
        }
    }

    private func detail(_ sp: Speaker) -> String {
        if !sp.online { return L("Offline") }
        if player.remote?.speakerID == sp.id { return L("Playing your music") }
        if let who = sp.playingFor { return L("Playing for {0}", who) }
        return L("Ready")
    }

    private func row(icon: String, name: String, detail: String?, selected: Bool, working: Bool) -> some View {
        HStack(spacing: 12) {
            Image(systemName: icon).font(.title3).frame(width: 28)
                .foregroundStyle(selected ? AnyShapeStyle(.tint) : AnyShapeStyle(.secondary))
            VStack(alignment: .leading, spacing: 2) {
                Text(name).foregroundStyle(.primary)
                if let detail { Text(detail).font(.caption).foregroundStyle(.secondary) }
            }
            Spacer()
            if working {
                ProgressView()
            } else if selected {
                Image(systemName: "checkmark").foregroundStyle(.tint)
            }
        }
        .contentShape(Rectangle())
    }
}

/// The button that opens the picker; filled while a speaker plays.
struct OutputButton: View {
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var connectivity: Connectivity
    @State private var open = false

    var body: some View {
        if connectivity.isOnline || player.remote != nil {
            Button { open = true } label: {
                Image(systemName: player.remote == nil ? "hifispeaker" : "hifispeaker.fill")
                    .font(.title3)
                    .foregroundStyle(player.remote == nil ? AnyShapeStyle(.secondary) : AnyShapeStyle(.tint))
            }
            .accessibilityLabel(L("Play on a speaker"))
            .sheet(isPresented: $open) { OutputPicker().grailSheet() }
        }
    }
}

/// Speaker volume while the phone is the remote.
struct RemoteVolume: View {
    @ObservedObject var session: RemoteSession
    @EnvironmentObject private var player: LocalPlayer

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "speaker.fill").font(.caption).foregroundStyle(.secondary)
            Slider(value: Binding(get: { session.volume }, set: { player.setRemoteVolume($0) }), in: 0...1)
            Image(systemName: "speaker.wave.3.fill").font(.caption).foregroundStyle(.secondary)
        }
    }
}
