import Combine
import SwiftUI
import UIKit

@main
struct GrailApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @StateObject private var model = AppModel()
    @ObservedObject private var i18n = I18n.shared

    var body: some Scene {
        WindowGroup {
            RootView()
                // A new language (Settings) draws every screen again in it.
                .id(i18n.lang)
                .environment(\.locale, Locale(identifier: i18n.lang))
                .environmentObject(model.connectivity)
                .environmentObject(model.library)
                .environmentObject(model.downloads)
                .environmentObject(model.player)
                .environmentObject(model.player.clock)
                .environmentObject(model.lyrics)
                .environmentObject(model.playlists)
                .environmentObject(model.getter)
                .environmentObject(model.router)
                .environmentObject(model.discover)
                .environmentObject(model.preview)
                .environmentObject(model.jam)
        }
    }
}

final class AppDelegate: NSObject, UIApplicationDelegate {
    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        // Woken by a key on the speaker's card there may be no screen and no
        // player yet; AppModel takes this over once there is.
        if SpeakerCardButtons.turn == nil { SpeakerCardButtons.turn = { await SpeakerCard.turnOnServer($0) } }
        if SpeakerCardButtons.press == nil { SpeakerCardButtons.press = { await SpeakerCard.onServer($0) } }
        return true
    }

    /// iOS relaunches the app in the background when saved-track downloads finish.
    func application(_ application: UIApplication,
                     handleEventsForBackgroundURLSession identifier: String,
                     completionHandler: @escaping () -> Void) {
        DownloadStore.shared.backgroundCompletion = completionHandler
    }
}

/// Owns the long-lived pieces and wires them together.
@MainActor
final class AppModel: ObservableObject {
    let connectivity: Connectivity
    let library: LibraryStore
    let downloads: DownloadStore
    let player: LocalPlayer
    let lyrics: LyricsStore
    let playlists: PlaylistStore
    let getter: GetStore
    let router = Router()
    let discover = DiscoverStore()
    let preview: PreviewPlayer
    let jam: JamStore

    private var subscriptions = Set<AnyCancellable>()

    init() {
        let connectivity = Connectivity()
        let library = LibraryStore()
        let downloads = DownloadStore.shared
        self.connectivity = connectivity
        self.library = library
        self.downloads = downloads
        let player = LocalPlayer(library: library, downloads: downloads, connectivity: connectivity)
        let lyrics = LyricsStore(connectivity: connectivity)
        let playlists = PlaylistStore()
        self.player = player
        SpeakerCardButtons.turn = { [weak player] in await player?.turnSpeaker(by: $0) }
        SpeakerCardButtons.press = { [weak player] in await player?.pressOnCard($0) }
        self.lyrics = lyrics
        self.playlists = playlists
        let getter = GetStore(library: library, connectivity: connectivity)
        self.getter = getter
        self.preview = PreviewPlayer(main: player)
        let jam = JamStore(player: player, connectivity: connectivity)
        self.jam = jam
        playlists.notify = { [weak player] text in player?.message = text }
        getter.notify = { [weak player] text in player?.message = text }

        // Whenever the server becomes reachable (VPN on, app back in front):
        // refresh the library and playlists, send offline lyric nudges, fetch
        // lyrics for saved tracks. Nothing else waits for the network.
        connectivity.$state
            .removeDuplicates()
            .sink { [weak library, weak playlists, weak lyrics, weak downloads, weak player, weak getter] state in
                ImageCache.shared.networkAllowed = state == .online
                guard state == .online else { return }
                if let library { Task { await library.sync() } }
                if let playlists { Task { await playlists.sync() } }
                lyrics?.flushPending()
                Task { await PlayJournal.shared.sync() }
                if let player {
                    Task { await player.syncRadioHistory() }
                    Task {
                        await player.reattachToPlayingSpeaker()
                        player.clearOldCard()
                    }
                }
                if let getter { Task { await getter.refreshServerInfo() } }
                if let downloads { lyrics?.prefetch(Array(downloads.saved.keys)) }
            }
            .store(in: &subscriptions)

        // Jams: invitations and "the host ended it" come by polling while online.
        connectivity.$state
            .removeDuplicates()
            .sink { [weak jam] state in
                if state == .online { jam?.startPolling() } else { jam?.stopPolling() }
            }
            .store(in: &subscriptions)

        // Remote for a speaker needs the server: without it, back to the
        // phone (paused, same queue and place). The speaker keeps playing.
        connectivity.$state
            .removeDuplicates()
            .filter { $0 == .offline || $0 == .signedOut }
            .sink { [weak player, weak connectivity] _ in
                Task { @MainActor in
                    // On the lock screen a change from Wi-Fi to mobile is no
                    // reason to drop the speaker: give the VPN time to return.
                    if UIApplication.shared.applicationState != .active {
                        try? await Task.sleep(nanoseconds: 45_000_000_000)
                        if connectivity?.isOnline == true { return }
                    }
                    player?.endRemote(reason: L("Lost the server — the speaker keeps playing"))
                }
            }
            .store(in: &subscriptions)

        // The real player starting (a track picked anywhere) ends a preview.
        player.$isPlaying
            .removeDuplicates()
            .filter { $0 }
            .sink { [weak preview = self.preview] _ in preview?.mainStarted() }
            .store(in: &subscriptions)

        // A newly saved track gets its lyrics too, so they're there offline.
        downloads.$saved
            .map { Set($0.keys) }
            .removeDuplicates()
            .dropFirst()
            .sink { [weak lyrics] ids in lyrics?.prefetch(Array(ids)) }
            .store(in: &subscriptions)
    }
}
