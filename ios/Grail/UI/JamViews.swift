import SwiftUI

/// Opens the jam sheet. Filled while you're in a jam or have guests; a dot
/// when an invitation waits.
struct JamButton: View {
    @EnvironmentObject private var jam: JamStore
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var connectivity: Connectivity
    @State private var open = false

    private var active: Bool { player.jamHostID != nil || jam.hosting }

    var body: some View {
        if connectivity.isOnline || player.jamHostID != nil {
            Button { open = true } label: {
                Image(systemName: active ? "person.2.fill" : "person.2")
                    .font(.title3)
                    .foregroundStyle(active ? AnyShapeStyle(.tint) : AnyShapeStyle(.secondary))
                    .overlay(alignment: .topTrailing) {
                        if !jam.state.invites.isEmpty {
                            Circle().fill(.red).frame(width: 8, height: 8).offset(x: 3, y: -2)
                        }
                    }
            }
            .accessibilityLabel("Jam")
            .sheet(isPresented: $open) { JamSheet().grailSheet() }
        }
    }
}

/// A jam: several people adding to one person's player.
struct JamSheet: View {
    @EnvironmentObject private var jam: JamStore
    @EnvironmentObject private var player: LocalPlayer
    @Environment(\.dismiss) private var dismiss
    @State private var busy = false
    @State private var pickOutput = false
    @State private var leaving = false

    var body: some View {
        NavigationStack {
            List {
                if let error = jam.error {
                    Text(error).font(.footnote).foregroundStyle(.red)
                }

                // You're a guest.
                if let joined = jam.state.joined {
                    Section {
                        Label("You're in \(joined.hostName)'s jam", systemImage: "person.2.fill")
                            .foregroundStyle(.tint)
                        if player.jamHostID == joined.hostID {
                            Text("What you pick plays next for everyone.")
                                .font(.footnote).foregroundStyle(.secondary)
                            Button { pickOutput = true } label: {
                                Label("Where it plays…", systemImage: "hifispeaker")
                            }
                        } else {
                            Button {
                                Task { await player.joinJam(hostID: joined.hostID, hostName: joined.hostName); dismiss() }
                            } label: {
                                Label("Control it from this phone", systemImage: "iphone")
                            }
                        }
                        Button(role: .destructive) {
                            Task { busy = true; await jam.leave(); busy = false }
                        } label: {
                            Label("Leave the jam", systemImage: "rectangle.portrait.and.arrow.right")
                        }
                    }
                }

                // Invitations to other people's jams.
                if !jam.state.invites.isEmpty {
                    Section("Invitations") {
                        ForEach(jam.state.invites) { inv in
                            HStack {
                                Text("\(inv.hostName) invites you")
                                Spacer()
                                Button("Decline") { Task { await jam.decline(inv) } }
                                    .buttonStyle(.bordered)
                                Button("Join") { Task { await jam.join(inv); dismiss() } }
                                    .buttonStyle(.borderedProminent)
                            }
                        }
                    }
                }

                // Your own jam.
                if jam.state.joined == nil {
                    Section {
                        if jam.state.guests.isEmpty {
                            Text("Invite people below. They see your queue and add to it from their phone or browser; the music plays where you play it.")
                                .font(.footnote).foregroundStyle(.secondary)
                        }
                        ForEach(jam.state.guests) { g in
                            HStack {
                                Image(systemName: g.joined ? "person.fill.checkmark" : "envelope")
                                    .foregroundStyle(g.joined ? AnyShapeStyle(.tint) : AnyShapeStyle(.secondary))
                                    .frame(width: 26)
                                Text(g.username)
                                Spacer()
                                Text(g.joined ? "In" : "Invited").font(.caption).foregroundStyle(.secondary)
                            }
                            .swipeActions {
                                Button(role: .destructive) { Task { await jam.removeGuest(g) } } label: {
                                    Label(g.joined ? "Remove" : "Withdraw", systemImage: "person.badge.minus")
                                }
                            }
                        }
                    } header: {
                        Text("Your jam")
                    }

                    if !jam.state.guests.isEmpty {
                        Section {
                            Toggle("Guests can choose the speaker", isOn: Binding(
                                get: { jam.state.guestsCanPick },
                                set: { on in Task { await jam.setGuestsCanPick(on) } }))
                        } footer: {
                            Text("They see your speakers and theirs, only while they're in the jam.")
                        }
                    }

                    if jam.hosting && player.remote == nil {
                        Section {
                            Text("Your guests add to your player on the server, not to this phone. Play it on a speaker or a browser so everyone hears it all.")
                                .font(.footnote)
                            Button { pickOutput = true } label: {
                                Label("Play on…", systemImage: "hifispeaker")
                            }
                        }
                    }

                    if !jam.invitable.isEmpty {
                        Section("Invite") {
                            ForEach(jam.invitable) { u in
                                Button {
                                    Task { await jam.invite(u) }
                                } label: {
                                    Label(u.username, systemImage: "person.badge.plus")
                                }
                            }
                        }
                    }

                    if !jam.state.guests.isEmpty {
                        Section {
                            if jam.hosting {
                                Button { leaving = true } label: {
                                    Label("Leave, keep it playing", systemImage: "rectangle.portrait.and.arrow.right")
                                }
                                .confirmationDialog("Who keeps the music?", isPresented: $leaving, titleVisibility: .visible) {
                                    ForEach(jam.joinedGuests) { g in
                                        Button(g.username) {
                                            Task {
                                                busy = true
                                                await jam.handOver(to: g)
                                                busy = false
                                                if jam.error == nil { dismiss() }
                                            }
                                        }
                                    }
                                    Button("Cancel", role: .cancel) {}
                                } message: {
                                    Text("The speaker plays on and they run the jam. This queue replaces their own.")
                                }
                            }
                            Button(role: .destructive) { Task { await jam.end() } } label: {
                                Label("End the jam", systemImage: "xmark.circle")
                            }
                        } footer: {
                            if jam.hosting {
                                Text("End the jam: your guests go, the music stays yours.")
                            }
                        }
                    }
                }
            }
            .disabled(busy)
            .navigationTitle("Jam")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } }
            }
            .task { await jam.refresh() }
            .refreshable { await jam.refresh() }
            .sheet(isPresented: $pickOutput) { OutputPicker().grailSheet() }
        }
        .presentationDetents([.medium, .large])
    }
}

/// "X invites you to their jam", wherever you are in the app.
struct JamInviteAlert: ViewModifier {
    @EnvironmentObject private var jam: JamStore

    func body(content: Content) -> some View {
        content.alert(
            jam.pendingInvite.map { "\($0.hostName) invites you to a jam" } ?? "",
            isPresented: Binding(get: { jam.pendingInvite != nil },
                                 set: { if !$0 { jam.pendingInvite = nil } }),
            presenting: jam.pendingInvite
        ) { inv in
            Button("Join") { Task { await jam.join(inv) } }
            Button("Not now", role: .cancel) { jam.pendingInvite = nil }
            Button("Decline", role: .destructive) { Task { await jam.decline(inv) } }
        } message: { inv in
            Text("You'll control \(inv.hostName)'s player from this phone and add to their queue. Your own music pauses until you leave.\(jam.hosting ? " Your own jam ends: one jam at a time." : "")")
        }
    }
}
