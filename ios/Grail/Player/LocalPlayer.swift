import AVFoundation
import MediaPlayer
import UIKit

/// Position and duration change twice a second; they live in their own
/// object so only the views that show time redraw that often.
@MainActor
final class PlaybackClock: ObservableObject {
    @Published var position: Double = 0
    @Published var duration: Double = 0
}

/// The phone's own player. Plays a saved file when there is one, otherwise
/// streams from the server while it is reachable.
///
/// It is deliberately NOT a renderer of the server's PlayerState yet: that
/// comes with protocol v2 (docs/player-protocol.md). Until then nothing here
/// guesses who is "the active device", which is where the web app's
/// connection and restore bugs live. Rules kept from the protocol already:
///   • reopening the app restores the queue and position paused, never
///     making a sound by itself (R1);
///   • the saved position is only written from the real player, never from
///     a guess (R7).
@MainActor
final class LocalPlayer: ObservableObject {
    @Published private(set) var queue: [Track] = [] { didSet { scheduleCacheRefresh() } }
    @Published private(set) var index: Int = -1 { didSet { scheduleCacheRefresh() } }
    @Published private(set) var isPlaying = false { didSet { if oldValue != isPlaying { mirrorToServer() } } }
    @Published var message: String?
    /// Set while a speaker plays this person's player: queue, track and
    /// position then come from the server, and every command goes there.
    @Published private(set) var remote: RemoteSession?
    /// Radio on: the queue keeps filling itself when it runs out.
    @Published private(set) var radio: RadioSource?
    /// Who put a track in the queue, by track id (server queue only).
    @Published private(set) var addedBy: [Int: String] = [:]
    private let radioPicker = RadioPicker()
    /// The phone as one of the person's devices (see "This phone as a device").
    private var presenceTask: Task<Void, Never>?
    private var hosting = false
    private var wasActive: Bool?
    private var handingOver = false
    private struct Mirror: Equatable { var trackID: Int?; var playing: Bool }
    private var mirrored = Mirror(trackID: nil, playing: false)
    /// While the music is here: the player's version on the server as this
    /// phone last saw it, and the queue it last sent (a jam guest's change
    /// shows as a newer version; a change made here as a different queue).
    private var serverRev: Int?
    /// The jam host's stream of the room, and commands of its own still on their way.
    private var hostStream: Task<Void, Never>?
    private var ownCommands = 0
    /// Tracks put in Up next by hand (Play next, Add to queue): starting a
    /// playlist or album keeps the ones not heard yet, right after it.
    private var userQueued: Set<Int> = []
    private var sentIDs: [Int] = []
    /// Tracks the radio lined up (not picked by the person), so turning it
    /// off takes back exactly those.
    private var radioQueued: Set<Int> = []
    /// The track someone started by hand: its play is "picked", what follows
    /// by itself "auto" (the statistics, PlayJournal).
    private var pickedID: Int?
    /// The radio's picks in the speaker's queue, while this phone is its remote.
    private var remoteRadio: Set<Int> = []
    /// Shuffle on: what comes next is in random order. `unshuffled` is the
    /// order before, so turning it off goes on in that order.
    @Published private(set) var shuffleOn = false
    private var unshuffled: [Track]?
    /// Repeat: the whole queue (back to the first track after the last) or
    /// the one track. Kept across launches. Not on speakers (the server has
    /// no repeat).
    enum RepeatMode: String { case off, all, one }
    @Published var repeatMode: RepeatMode = RepeatMode(rawValue: UserDefaults.standard.string(forKey: "player.repeat") ?? "") ?? .off {
        didSet { UserDefaults.standard.set(repeatMode.rawValue, forKey: "player.repeat") }
    }

    let clock = PlaybackClock()

    var current: Track? { queue.indices.contains(index) ? queue[index] : nil }
    var upNext: ArraySlice<Track> { index + 1 < queue.count ? queue[(index + 1)...] : [] }
    /// Lined up by the radio, not by the person (here, or on the speaker
    /// this phone controls).
    func isRadioPick(_ track: Track) -> Bool {
        remote != nil ? remoteRadio.contains(track.id) : radioQueued.contains(track.id)
    }

    private let player = AVPlayer()
    private let downloads: DownloadStore
    private let connectivity: Connectivity
    private let library: LibraryStore
    private let cache: StreamCache
    /// Tracks kept around the one playing while streaming: this many ahead
    /// and this many back.
    private static let cacheAhead = 3
    private static let cacheBack = 2
    private var cacheRefreshPending = false
    /// The current track plays from the server, not from a file here.
    private var streamingCurrent = false
    /// Waiting out a broken stream for the current track (by id).
    private var rescue: Task<Void, Never>?
    private var rescueID: Int?
    private var waitObservation: NSKeyValueObservation?

    private var timeObserver: Any?
    private var statusObservation: NSKeyValueObservation?
    private var notificationTokens: [NSObjectProtocol] = []

    /// The current track has not been handed to AVPlayer yet (after a restore,
    /// or after the queue ran out). The first play() loads it.
    private var needsLoad = false
    private var pendingSeek: Double?
    private var playWhenReady = false
    private var resumeAfterInterruption = false

    private var remoteBase: (position: Double, at: Date, playing: Bool) = (0, Date(), false)
    private var remoteTicker: Task<Void, Never>?
    private let carrier = SilentCarrier()
    private let buttons = VolumeButtons()
    private let card = SpeakerCard()
    /// When this phone last lost its own sound output (a call, headphones out).
    private var phoneSoundLost = Date.distantPast

    private var listened: Double = 0
    private var lastTick: Double?
    private var lastPersist = Date.distantPast

    private struct SavedState: Codable {
        var queue: [Int]
        var currentID: Int?
        var position: Double
        var radio: RadioSource?
        var radioQueued: [Int]?
    }
    private static let stateKey = "player.state"

    init(library: LibraryStore, downloads: DownloadStore, connectivity: Connectivity) {
        self.library = library
        self.downloads = downloads
        self.connectivity = connectivity
        self.cache = StreamCache.shared
        player.automaticallyWaitsToMinimizeStalling = true
        configureAudioSession()
        observePlayer()
        configureRemoteCommands()
        carrier.stopped = { [weak self] in
            self?.buttons.stop()
            if self?.remote != nil { self?.showCard() }      // no player from iOS now: the card takes over
        }
        cache.ready = { [weak self] id in self?.cachedCopyReady(id) }
        buttons.level = { [weak self] in self?.remote?.volume ?? 1 }
        buttons.changed = { [weak self] in self?.setRemoteVolume($0) }
        restore()
    }

    // MARK: What can play

    func canPlay(_ track: Track) -> Bool {
        if track.blocked { return false }
        // A speaker plays every format, from the server.
        if remote != nil { return connectivity.isOnline }
        return downloads.isSaved(track.id) || cache.has(track.id) || (connectivity.isOnline && track.isPlayableOnDevice)
    }

    // MARK: Commands

    /// Play `tracks` starting at `startAt`. Tracks that can't play right now
    /// (not saved while offline) are skipped. `whole`: the Play or Shuffle key
    /// of a playlist, album or artist, not one tapped track.
    func play(_ tracks: [Track], startAt: Int, whole: Bool = false) {
        guard tracks.indices.contains(startAt) else { return }
        if let remote, remote.room != "me" {
            // A guest doesn't replace the jam's queue: what they pick plays next.
            if whole {
                remote.send("play_next", ["track_ids": tracks[startAt...].map(\.id)])
                message = L("{0} tracks play next in the jam", tracks.count - startAt)
            } else {
                remote.send("play_next", ["track_id": tracks[startAt].id])
                message = L("Plays next in the jam")
            }
            return
        }
        if let remote {
            remote.send("load", ["track_ids": tracks.map(\.id), "index": startAt, "position": 0, "play": true,
                                 "keep_queued": true])
            return
        }
        recordListen()
        let kept = index >= 0 ? queue.dropFirst(index + 1).filter { userQueued.contains($0.id) && $0.id != tracks[startAt].id } : []
        userQueued = Set(kept.map(\.id))
        var list = tracks
        list.insert(contentsOf: kept, at: startAt + 1)
        queue = list
        index = startAt
        pickedID = tracks[startAt].id
        shuffleOn = false
        unshuffled = nil
        radioQueued.subtract(tracks.map(\.id))
        if !loadCurrent(autoplay: true, at: 0) {
            advance(by: 1, autoplay: true)
        }
        topUpRadio()
        persist()
    }

    /// This track, then `found`, what in the library is like it. A track
    /// already playing goes on where it is.
    func playSimilar(to track: Track, _ found: [Track]) {
        let similar = found.filter { $0.id != track.id && canPlay($0) }
        guard !similar.isEmpty else {
            message = L("Nothing like it in the library yet")
            return
        }
        if current?.id == track.id {
            if let remote, remote.room != "me" {
                remote.send("play_next", ["track_ids": similar.map(\.id)])
            } else if let remote {
                remote.send("load", ["track_ids": ([track] + similar).map(\.id), "index": 0,
                                     "position": clock.position, "play": isPlaying])
            } else {
                queue = Array(queue.prefix(index + 1)) + similar
                shuffleOn = false
                unshuffled = nil
                radioQueued.subtract(similar.map(\.id))
                persist()
            }
        } else {
            play([track] + similar, startAt: 0, whole: true)
        }
        message = L("{0} similar tracks next", similar.count)
    }

    func playShuffled(_ tracks: [Track]) {
        let playable = tracks.filter { canPlay($0) }.shuffled()
        guard !playable.isEmpty else {
            message = L("Nothing here can play offline")
            return
        }
        if let remote, remote.room == "me" {
            // The speaker shuffles, and keeps the order to put back when off.
            let first = playable[0]
            let inOrder = [first] + tracks.filter { canPlay($0) && $0.id != first.id }
            shuffleOn = true
            Task {
                await remote.sendNow("load", ["track_ids": inOrder.map(\.id), "index": 0, "position": 0, "play": true])
                await remote.sendNow("shuffle", ["on": true])
            }
            return
        }
        play(playable, startAt: 0, whole: true)
        unshuffled = tracks.filter { canPlay($0) }
        shuffleOn = true
    }

    /// Shuffle what comes next, or put it back in order. The current track
    /// keeps playing; radio picks stay at the end. On a speaker it is the
    /// server's one-off shuffle of what's next.
    func toggleShuffle() {
        if let remote {
            remote.send("shuffle", ["on": !shuffleOn])
            shuffleOn.toggle()   // the speaker's next state confirms it
            message = shuffleOn ? L("Shuffle on") : L("Shuffle off")
            return
        }
        guard index >= 0 else { return }
        let head = Array(queue.prefix(index + 1))
        let ahead = Array(queue.dropFirst(index + 1))
        if shuffleOn {
            // Back to the order before: what's still ahead, as it came after
            // the current track there; anything added since goes last.
            var left = ahead
            var ordered: [Track] = []
            if let original = unshuffled, let cur = current,
               let at = original.firstIndex(where: { $0.id == cur.id }) {
                for t in original.dropFirst(at + 1) {
                    if let i = left.firstIndex(where: { $0.id == t.id }) { ordered.append(left.remove(at: i)) }
                }
                for t in original.prefix(at) {
                    if let i = left.firstIndex(where: { $0.id == t.id }) { ordered.append(left.remove(at: i)) }
                }
            }
            queue = head + ordered + left
            shuffleOn = false
            unshuffled = nil
            message = L("Shuffle off")
        } else {
            let radioPicks = ahead.filter { radioQueued.contains($0.id) }
            let mine = ahead.filter { !radioQueued.contains($0.id) }
            unshuffled = queue
            queue = head + mine.shuffled() + radioPicks
            shuffleOn = true
            message = mine.count > 1 ? L("Shuffle on") : L("Shuffle on: nothing else queued yet")
        }
        persist()
    }

    /// Shuffle again (shuffle stays on).
    func reshuffle() {
        if shuffleOn, let remote {
            remote.send("shuffle", ["on": true])
            message = L("Shuffled again")
        } else if shuffleOn {
            shuffleOn = false          // toggleShuffle keeps the order from before
            let before = unshuffled
            toggleShuffle()
            if let before { unshuffled = before }
            message = L("Shuffled again")
        } else {
            toggleShuffle()
        }
    }

    /// Off → all → one → off.
    func cycleRepeat() {
        repeatMode = switch repeatMode { case .off: .all; case .all: .one; case .one: .off }
        message = switch repeatMode {
        case .off: L("Repeat off")
        case .all: L("Repeat: the whole queue")
        case .one: L("Repeat: this track")
        }
    }

    /// Drop everything after the current track (the radio fills again if on).
    func clearUpNext() {
        if let remote {
            remote.send("clear")
            return
        }
        guard index >= 0 else { return }
        userQueued = []
        // With the radio on, what it lined up stays and it goes on.
        let keep = radio != nil ? upNext.filter { radioQueued.contains($0.id) } : []
        queue = Array(queue.prefix(index + 1)) + keep
        radioQueued = Set(keep.map(\.id))
        unshuffled = nil
        shuffleOn = false
        topUpRadio()
        message = L("Up next cleared")
        persist()
    }

    /// `via` says which button it was; the server logs it.
    func play(via: String = "app") {
        guard current != nil else { return }
        if let remote {
            // Tapped on the lock screen, the app wakes for a moment only: the
            // silence starts now and keeps it awake, the answer corrects it.
            carrier.follow(playing: true)
            Task { [weak self] in
                await remote.sendNow("resume", ["via": via])
                guard let self, self.remote === remote else { return }
                self.followRemote()
                if UIApplication.shared.applicationState != .active { remote.refresh() }
            }
            return
        }
        if needsLoad {
            if !loadCurrent(autoplay: true, at: clock.position) {
                message = L("Not saved on this phone — connect to the server to stream it")
            }
            return
        }
        startPlayback()
    }

    func pause(via: String = "app") {
        if let remote {
            remote.send("pause", ["via": via])
            return
        }
        player.pause()
        playWhenReady = false
        isPlaying = false
        persist()
        updateNowPlaying()
    }

    func toggle(via: String = "app") { isPlaying ? pause(via: via) : play(via: via) }

    func next() {
        if let remote {
            // Tied to the track on screen: a double tap skips once.
            var args: [String: Any] = [:]
            if let id = current?.id { args["track_id"] = id }
            remote.send("next", args)
            return
        }
        recordListen()
        advance(by: 1, autoplay: isPlaying)
    }

    func previous() {
        if clock.position > 3 {
            seek(to: 0)
            return
        }
        if let remote {
            remote.send("prev")
            return
        }
        recordListen()
        advance(by: -1, autoplay: isPlaying)
    }

    /// How close a seek has to land. To the frame, AVPlayer reads a streamed
    /// file from the last seek point it knows (a FLAC without a seek table,
    /// a VBR MP3: the whole file up to there), which kept a skip ahead
    /// loading for seconds; half a second either way it jumps at once.
    private var seekTolerance: CMTime {
        streamingCurrent ? CMTime(seconds: 0.5, preferredTimescale: 600) : .zero
    }

    func seek(to seconds: Double) {
        clock.position = seconds
        if let remote {
            remoteBase = (seconds, Date(), isPlaying)
            remote.send("seek", ["position": seconds])
            updateNowPlaying()
            return
        }
        if streamingCurrent, let id = current?.id, cache.has(id) {
            // The copy kept ahead is here by now: go on from it, where the
            // seek lands at once and to the frame, not through the network.
            swapToCopy()
        } else if needsLoad || player.currentItem?.status != .readyToPlay {
            pendingSeek = seconds
        } else {
            player.seek(to: CMTime(seconds: seconds, preferredTimescale: 600),
                        toleranceBefore: seekTolerance, toleranceAfter: seekTolerance)
        }
        lastTick = nil
        persist()
        updateNowPlaying()
    }

    func jump(to i: Int) {
        guard queue.indices.contains(i), i != index else { return }
        if let remote {
            // With the track's id: someone else may have moved the queue since.
            remote.send("jump", ["idx": i, "track_id": queue[i].id])
            return
        }
        recordListen()
        index = i
        pickedID = queue[i].id
        if !loadCurrent(autoplay: true, at: 0) { advance(by: 1, autoplay: true) }
        persist()
    }

    func playNext(_ track: Track) {
        if let remote {
            remote.send("play_next", ["track_id": track.id])
            return
        }
        guard !queue.isEmpty else { play([track], startAt: 0); return }
        radioQueued.remove(track.id)
        userQueued.insert(track.id)
        queue.insert(track, at: index + 1)
        persist()
    }

    func enqueue(_ tracks: [Track]) {
        if let remote {
            remote.send("enqueue", ["track_ids": tracks.map(\.id)])
            return
        }
        guard !queue.isEmpty else {
            if let first = tracks.firstIndex(where: { canPlay($0) }) { play(tracks, startAt: first) }
            return
        }
        // Before what the radio lined up: what you asked for comes first.
        let firstRadio = queue.indices.first { $0 > index && radioQueued.contains(queue[$0].id) } ?? queue.count
        radioQueued.subtract(tracks.map(\.id))
        userQueued.formUnion(tracks.map(\.id))
        queue.insert(contentsOf: tracks, at: firstRadio)
        persist()
    }

    func removeFromQueue(at i: Int) {
        guard queue.indices.contains(i), i != index else { return }
        if let remote {
            remote.send("remove", ["idx": i, "track_id": queue[i].id])
            return
        }
        queue.remove(at: i)
        if i < index { index -= 1 }
        persist()
    }

    /// Drag in Up next: the track at `from` goes to `to` (queue places).
    /// On a speaker the server moves it, so every device sees the new order.
    func moveInQueue(from: Int, to: Int) {
        guard queue.indices.contains(from), queue.indices.contains(to), from != to,
              from > index, to > index else { return }
        if let remote {
            remote.send("reorder", ["from_idx": from, "to_idx": to, "track_id": queue[from].id])
            queue.insert(queue.remove(at: from), at: to)   // at once, the snapshot confirms it
            return
        }
        queue.insert(queue.remove(at: from), at: to)
        persist()
    }

    // MARK: Speakers (remote mode)

    /// "Play on <speaker>": the phone's queue and place go to the server,
    /// the speaker starts playing them, the phone goes quiet and becomes the
    /// remote. Already on a speaker: just move to the other one.
    /// `take`: even if someone else is listening on it (their music pauses).
    func playOn(_ speaker: Speaker, take: Bool = false) async {
        await handOver(to: speaker) { try await APIClient.shared.speakerPlayHere(speaker.id, take: take) }
    }

    /// The same for one of this person's other devices (a browser): it
    /// becomes the one playing, the phone its remote.
    func playOn(device: PlayerDevice) async {
        let target = Speaker(id: "device:\(device.deviceID)", name: device.name, online: true, playingFor: nil)
        await handOver(to: target) {
            let api = APIClient.shared
            var snap = try await api.playerCommand("set_active", ["target_device_id": device.deviceID])
            if snap.status != "playing", !snap.queue.isEmpty { snap = try await api.playerCommand("resume") }
            return snap
        }
    }

    private func handOver(to target: Speaker, start: () async throws -> PlayerSnapshot) async {
        guard connectivity.isOnline else { return }
        if jamHostID != nil {
            message = L("Leave the jam first: the host picks where it plays")
            return
        }
        // The music leaves this phone: no taking it back on the next "here".
        handingOver = true
        hosting = false
        defer { handingOver = false }
        let api = APIClient.shared
        do {
            // The server may already be playing this person's music (a speaker
            // kept going while the phone was cut off): then its queue and place
            // are the truth, and sending the phone's stale copy would cut it.
            var serverHasIt = false
            if remote == nil, !isPlaying, let server = try? await api.playerState() {
                let serverCurrent = server.queue.indices.contains(server.currentIdx)
                    ? server.queue[server.currentIdx].id : nil
                serverHasIt = server.status == "playing" || (serverCurrent != nil && serverCurrent == current?.id)
            }
            if remote == nil, current != nil, !serverHasIt {
                // Without the radio's lookahead: the server lines up its own.
                let mine = queue.enumerated().filter { $0.offset <= index || !radioQueued.contains($0.element.id) }
                _ = try await api.playerCommand("load", [
                    "track_ids": mine.map(\.element.id), "index": max(index, 0), "position": clock.position,
                ])
                _ = try await api.playerCommand("radio_mode", radio.map { ["enabled": true, "source": $0.serverSource] }
                                                ?? ["enabled": false])
            }
            let snap = try await start()
            if remote == nil {
                recordListen()
                player.pause()
                player.replaceCurrentItem(with: nil)
                playWhenReady = false
                pendingSeek = nil
            }
            remote?.stop()
            let session = RemoteSession(speaker: target, first: snap) { [weak self] in self?.applyRemote($0) }
            remote = session
            applyRemote(snap)
            session.start()
            startRemoteTicker()
            message = L("Playing on {0}", target.name)
        } catch {
            message = error.localizedDescription
        }
    }

    // MARK: Jam (as a guest)

    /// The host's id while this phone is a guest in their jam.
    var jamHostID: Int? {
        guard let room = remote?.room, room.hasPrefix("u:") else { return nil }
        return Int(room.dropFirst(2))
    }
    /// What the phone was playing before joining, to go back to after.
    private var beforeJam: (queue: [Track], index: Int, position: Double, radio: RadioSource?)?

    /// Become a remote for the host's player: their queue and controls here,
    /// the sound wherever they play it. What you pick plays next for everyone.
    func joinJam(hostID: Int, hostName: String) async {
        guard connectivity.isOnline, jamHostID != hostID else { return }
        let room = "u:\(hostID)"
        do {
            let snap = try await APIClient.shared.playerState(room: room)
            // Your own queue, on the phone or on a speaker, waits for you.
            if jamHostID == nil { beforeJam = (queue, index, clock.position, radio) }
            if let session = remote {
                session.stop()
                remoteTicker?.cancel()
            } else {
                recordListen()
                player.pause()
                player.replaceCurrentItem(with: nil)
                playWhenReady = false
                pendingSeek = nil
            }
            let target = Speaker(id: "jam:\(hostID)", name: L("{0}'s jam", hostName), online: true, playingFor: nil)
            let session = RemoteSession(speaker: target, first: snap, room: room) { [weak self] in self?.applyRemote($0) }
            remote = session
            applyRemote(snap)
            session.start()
            startRemoteTicker()
            message = L("In {0}'s jam", hostName)
        } catch {
            message = error.localizedDescription
        }
    }

    /// As a guest: the jam goes on, on this speaker (the host's or your own).
    func playJam(on speaker: Speaker, take: Bool = false) async {
        guard let session = remote, jamHostID != nil else { return }
        do {
            session.accept(try await APIClient.shared.speakerPlayHere(speaker.id, room: session.room, take: take))
            message = L("The jam plays on {0}", speaker.name)
        } catch {
            message = error.localizedDescription
        }
    }

    /// What the speaker the music moved to is called.
    private func nameSpeaker(of session: RemoteSession, deviceID: String) async {
        let device = (try? await APIClient.shared.devices())?.first { $0.deviceID == deviceID }
        guard remote === session, session.speakerDeviceID == deviceID else { return }
        session.rename(device?.name ?? L("Another device"), speakerID: device?.sharedID)
        objectWillChange.send()
        updateNowPlaying()
        message = L("Now on {0}", session.speakerName)
    }

    /// Out of the jam: back to what this phone played before, paused.
    func leaveJam(reason: String?) {
        guard jamHostID != nil else { return }
        endRemote(reason: reason)
    }

    /// "This iPhone": take the music back and play it here.
    func playOnPhone() async {
        guard let remote else { return }
        if remote.room != "me" {
            // A guest can't take the host's music: leave the jam instead.
            leaveJam(reason: nil)
            return
        }
        await remote.sendNow("pause")
        // Nobody is the speaker now: the speaker notices and goes idle, and
        // whichever device plays next claims the player (R3).
        await remote.sendNow("set_active", ["target_device_id": NSNull()])
        endRemote(reason: nil)
        play()
    }

    /// Back to the phone's own player, paused, keeping the server's queue and
    /// place (the speaker was picked away, or the server is unreachable).
    func endRemote(reason: String?) {
        guard let session = remote else { return }
        session.stop()
        carrier.stop()
        card.end()
        remoteTicker?.cancel()
        remoteTicker = nil
        remote = nil
        scheduleCacheRefresh()
        addedBy = [:]
        needsLoad = true
        isPlaying = false
        // The radio's picks the speaker lined up stay the radio's here: a
        // shuffle mustn't mix them into the playlist.
        radioQueued = session.room == "me" ? remoteRadio.intersection(queue.map(\.id)) : []
        remoteRadio = []
        if session.room == "me" { unshuffled = nil; if shuffleOn { unshuffled = queue } }
        if session.room != "me" {
            // Leaving a jam: the host's queue was never ours.
            if let saved = beforeJam {
                queue = saved.queue
                index = saved.index
                radio = saved.radio
                clock.position = saved.position
                clock.duration = current?.duration ?? 0
            } else {
                queue = []
                index = -1
                radio = nil
                clock.position = 0
            }
            beforeJam = nil
        }
        persist()
        updateNowPlaying()
        if let reason { message = reason }
    }

    /// Foreground again: catch up with what happened meanwhile.
    func refreshRemote() {
        remote?.refresh()
        followRemote()
    }

    /// The speaker's music on this phone's lock screen (SilentCarrier).
    func followRemote() {
        guard let remote else { return }
        carrier.follow(playing: isPlaying)
        buttons.follow(active: carrier.isRunning && remote.takesVolume)
        showCard()
        updateNowPlaying()
    }

    /// Back online with the phone idle while a speaker plays this person's
    /// music: become its remote again, as it was before the connection dropped.
    @discardableResult
    func reattachToPlayingSpeaker() async -> Bool {
        guard connectivity.isOnline, remote == nil, !isPlaying, jamHostID == nil else { return false }
        let api = APIClient.shared
        guard let snap = try? await api.playerState(), snap.status == "playing",
              let dev = snap.activeDeviceID else { return false }
        let device = (try? await api.devices())?.first { $0.deviceID == dev }
        let name = device?.name ?? L("Speaker")
        // Something may have changed while we asked.
        guard remote == nil, !isPlaying else { return false }
        // A shared speaker by its own id, so "Play on" ticks it in the list.
        let target = Speaker(id: device?.sharedID ?? "device:\(dev)", name: name, online: true, playingFor: nil)
        let session = RemoteSession(speaker: target, first: snap) { [weak self] in self?.applyRemote($0) }
        remote = session
        applyRemote(snap)
        session.start()
        startRemoteTicker()
        message = L("Back on {0}", name)
        return true
    }

    func setRemoteVolume(_ level: Double) {
        remote?.setVolume(level)
        showCard()
    }

    /// − or + on the speaker's card.
    func turnSpeaker(by step: Double) async {
        guard let remote else {
            await SpeakerCard.turnOnServer(step)
            return
        }
        setRemoteVolume(min(max(remote.volume + step, 0), 1))
        // The app may be awake only for this tap: don't return before it's sent.
        await remote.volumeSent()
    }

    /// The speaker plays but the silence doesn't (headphones, AirPlay, another
    /// app's sound): no player from iOS, the card has the keys. Never both.
    private var cardIsThePlayer: Bool { SpeakerCard.enabled && remote != nil && isPlaying && !carrier.isRunning }

    /// Pause, play or next on the speaker's card.
    func pressOnCard(_ key: String) async {
        guard let remote else {
            await SpeakerCard.onServer(key)
            return
        }
        // Asleep until now, this app may not know the track that plays: no
        // track id here, or "next" would be taken for a repeated tap.
        await remote.sendNow(key, key == "next" ? [:] : ["via": "card"])
        followRemote()
    }

    private func showCard() {
        guard let remote, remote.takesVolume, let track = current else {
            card.end()
            return
        }
        // Counted from the last snapshot, so it stays the same while the track plays.
        let ends = isPlaying
            ? (clock.duration > 0 ? remoteBase.at.addingTimeInterval(max(clock.duration - remoteBase.position, 0) + 3) : nil)
            : remoteBase.at.addingTimeInterval(600)
        card.show(.init(speaker: remote.speakerName, track: "\(track.displayTitle) · \(track.artist)",
                        volume: remote.volume, playing: isPlaying, alone: cardIsThePlayer),
                  ends: ends)
    }

    /// After a start: a card left from last time, with no speaker behind it.
    func clearOldCard() {
        if remote == nil { card.end() }
    }

    /// The jam this phone is a guest in has no speaker any more: the host may
    /// have left it to someone (JamStore asks the server).
    var jamLostSpeaker: (() -> Void)?

    private func applyRemote(_ snap: PlayerSnapshot) {
        guard let session = remote else { return }
        if jamHostID != nil, snap.activeDeviceID == nil { jamLostSpeaker?() }
        if let dev = session.speakerDeviceID, snap.activeDeviceID != dev {
            guard let next = snap.activeDeviceID, next != AppConfig.deviceID else {
                endRemote(reason: L("{0} stopped playing for you", session.speakerName))
                return
            }
            session.moved(to: next)
            Task { [weak self] in await self?.nameSpeaker(of: session, deviceID: next) }
        }
        // Only what changed: each assignment redraws every view that follows
        // the player, the library's rows among them, and snapshots come often.
        if addedBy != snap.addedBy { addedBy = snap.addedBy }
        let newQueue = snap.queue.map { library.track($0.id) ?? $0 }
        if newQueue != queue { queue = newQueue }
        let newIndex = queue.indices.contains(snap.currentIdx) ? snap.currentIdx : (queue.isEmpty ? -1 : 0)
        if newIndex != index { index = newIndex }
        let playing = snap.status == "playing"
        if playing != isPlaying { isPlaying = playing }
        let newRadio: RadioSource? = snap.radioMode ? (snap.radioSource == "liked" ? .liked : .library) : nil
        if newRadio != radio { radio = newRadio }
        if snap.shuffle != shuffleOn { shuffleOn = snap.shuffle }
        remoteRadio = snap.radioIDs
        remoteBase = (snap.position, Date(), isPlaying)
        clock.position = snap.position
        clock.duration = current?.duration ?? 0
        followRemote()
    }

    /// The server sends the position on changes only; move the bar between them.
    private func startRemoteTicker() {
        remoteTicker?.cancel()
        remoteTicker = Task { [weak self] in
            var ticks = 0
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 500_000_000)
                guard let self, self.remote != nil else { return }
                ticks += 1
                if ticks % 4 == 0 {
                    // Headphones gone, the other app's sound over: the player
                    // comes back without waiting for news from the server.
                    if self.cardIsThePlayer { self.followRemote() } else { self.showCard() }
                }
                let base = self.remoteBase
                guard base.playing else { continue }
                var pos = base.position + Date().timeIntervalSince(base.at)
                if self.clock.duration > 0 { pos = min(pos, self.clock.duration) }
                self.clock.position = pos
            }
        }
    }

    // MARK: Radio

    /// Turn the radio on (or switch what it plays from). Nothing playing:
    /// it starts right away.
    func startRadio(_ source: RadioSource) {
        if let remote {
            remote.send("radio_mode", ["enabled": true, "source": source.serverSource])
            return
        }
        if radio != source { dropRadioAhead() }
        radio = source
        let idle = current == nil || (!isPlaying && index >= queue.count - 1 && clock.position >= max(clock.duration - 1, 0))
        if idle {
            let picks = radioPicker.pick(RadioPicker.lookahead, from: radioPool(source), source: source, after: Array(queue.prefix(max(index + 1, 0))))
            guard !picks.isEmpty else {
                radio = nil
                message = source == .saved || !connectivity.isOnline
                    ? L("Nothing saved on this phone to play") : L("Nothing to play from {0}", source.title.lowercased())
                return
            }
            // The picks themselves are the radio's: play them without a top-up on top.
            radio = nil
            play(picks, startAt: 0)
            radio = source
            radioQueued = Set(picks.map(\.id))
        } else {
            topUpRadio()
        }
        message = L("Radio: {0}", source.title.lowercased())
        persist()
    }

    func stopRadio() {
        if let remote {
            remote.send("radio_mode", ["enabled": false])
            return
        }
        radio = nil
        dropRadioAhead()
        persist()
    }

    /// Fresh "last heard" from the server, so the radio doesn't repeat what
    /// played on the web or a speaker.
    func syncRadioHistory() async {
        if let played = try? await APIClient.shared.playedTimes() { radioPicker.merge(server: played) }
    }

    /// Keep a few radio picks lined up after whatever comes next.
    private func topUpRadio() {
        guard remote == nil, let source = radio else { return }
        let ahead = queue.indices.filter { $0 > index && radioQueued.contains(queue[$0].id) }.count
        let missing = RadioPicker.lookahead - ahead
        guard missing > 0 else { return }
        let picks = radioPicker.pick(missing, from: radioPool(source), source: source, after: queue)
        guard !picks.isEmpty else { return }
        queue.append(contentsOf: picks)
        radioQueued.formUnion(picks.map(\.id))
    }

    private func dropRadioAhead() {
        guard index >= 0 else { radioQueued = []; return }
        queue = queue.enumerated().filter { $0.offset <= index || !radioQueued.contains($0.element.id) }.map(\.element)
        radioQueued = []
    }

    /// What the radio may pick: playable right now (saved, or streamable online).
    private func radioPool(_ source: RadioSource) -> [Track] {
        let all = library.tracks
        let tracks: [Track]
        switch source {
        case .library: tracks = all
        case .liked: tracks = all.filter { library.isLiked($0.id) }
        case .saved: tracks = all.filter { downloads.isSaved($0.id) }
        }
        return tracks.filter { !$0.blocked && (downloads.isSaved($0.id) || cache.has($0.id)) || (connectivity.isOnline && $0.isPlayableOnDevice) }
    }

    // MARK: Loading

    /// Hand the current track to AVPlayer. False if it can't play right now.
    @discardableResult
    /// Settings → Even out loudness changed: the playing track follows at once.
    func applyLevel() {
        player.volume = current?.levelVolume ?? 1
    }

    private func loadCurrent(autoplay: Bool, at start: Double) -> Bool {
        guard let track = current else { return false }
        if rescueID != track.id { endRescue() }
        let asset: AVURLAsset
        let streaming: Bool
        if let local = downloads.localURL(track.id) ?? cache.localURL(track.id) {
            asset = AVURLAsset(url: local)
            streaming = false
        } else if connectivity.isOnline, track.isPlayableOnDevice,
                  let url = try? APIClient.shared.streamURL(track.id) {
            asset = AVURLAsset(url: url, options: [AVURLAssetHTTPCookiesKey: APIClient.shared.cookies(for: url)])
            streaming = true
        } else {
            return false
        }
        streamingCurrent = streaming

        let item = AVPlayerItem(asset: asset)
        statusObservation = item.observe(\.status, options: [.new]) { [weak self] item, _ in
            Task { @MainActor in self?.itemStatusChanged(item) }
        }
        player.replaceCurrentItem(with: item)
        player.volume = track.levelVolume
        needsLoad = false
        listened = 0
        lastTick = nil
        clock.position = start
        clock.duration = track.duration
        // Seeking an item that isn't ready yet is unreliable; do it on ready,
        // and only start the sound after the seek landed (no blip from 0:00).
        pendingSeek = start > 0.5 ? start : nil
        if autoplay {
            playWhenReady = true
            isPlaying = true
            activateSession()
            if pendingSeek == nil { player.play() }
        } else {
            playWhenReady = false
            isPlaying = false
        }
        updateNowPlaying()
        return true
    }

    private func itemStatusChanged(_ item: AVPlayerItem) {
        guard item === player.currentItem else { return }
        switch item.status {
        case .readyToPlay:
            let d = item.duration.seconds
            if d.isFinite, d > 0 { clock.duration = d }
            if let target = pendingSeek {
                pendingSeek = nil
                player.seek(to: CMTime(seconds: target, preferredTimescale: 600),
                            toleranceBefore: seekTolerance, toleranceAfter: seekTolerance) { [weak self] _ in
                    Task { @MainActor in
                        guard let self, self.playWhenReady, self.player.currentItem === item else { return }
                        self.player.play()
                    }
                }
            }
            updateNowPlaying()
        case .failed:
            if isPlaying, streamingCurrent {
                streamTrouble(broken: true)
            } else {
                message = L("Can't play {0}", current?.displayTitle ?? L("this track"))
                if isPlaying { advance(by: 1, autoplay: true) }
            }
        default:
            break
        }
    }

    /// Move by `step`, skipping what can't play. At either end of the queue:
    /// stop, keeping the last track selected.
    private func advance(by step: Int, autoplay: Bool) {
        if step > 0 { topUpRadio() }
        let start = index
        var i = index + step
        var refilled = false
        var wrapped = false
        while true {
            if !queue.indices.contains(i), step > 0, radio == nil, repeatMode == .all,
               remote == nil, !wrapped, !queue.isEmpty {
                // Repeat all: after the last track, the first one again.
                wrapped = true
                i = 0
                continue
            }
            if !queue.indices.contains(i) {
                // Radio, and everything lined up ahead couldn't play (the VPN
                // went away with streamed picks queued): drop those and pick
                // again, now only from what can play (saved, offline).
                guard step > 0, radio != nil, !refilled else { break }
                refilled = true
                index = start
                dropRadioAhead()
                topUpRadio()
                i = index + 1
                continue
            }
            index = i
            if loadCurrent(autoplay: autoplay, at: 0) {
                if step > 0 { topUpRadio() }
                persist()
                return
            }
            i += step
        }
        index = queue.indices.contains(start) ? start : (queue.isEmpty ? -1 : 0)
        player.pause()
        player.replaceCurrentItem(with: nil)
        needsLoad = true
        playWhenReady = false
        isPlaying = false
        clock.position = 0
        persist()
        updateNowPlaying()
    }

    private func startPlayback() {
        activateSession()
        playWhenReady = true
        isPlaying = true
        if pendingSeek == nil { player.play() }
        updateNowPlaying()
    }

    private func trackEnded() {
        recordListen()
        if repeatMode == .one, remote == nil, loadCurrent(autoplay: true, at: 0) {
            persist()
            return
        }
        advance(by: 1, autoplay: true)
    }

    private func recordListen() {
        guard let track = current, !track.isComing else { return }
        let length = max(track.duration, clock.duration)
        let threshold = min(30, length * 0.5)
        if listened >= threshold, listened > 0 {
            radioPicker.noteHeard(track.id)
        }
        // A skip too (a few seconds at least), for the statistics.
        if listened >= 3 {
            let source = track.id == pickedID ? "picked"
                : userQueued.contains(track.id) ? "queued"
                : radioQueued.contains(track.id) ? "radio" : "auto"
            let finished = length > 0 && listened >= length - min(15, length * 0.1)
            PlayJournal.shared.record(trackID: track.id, seconds: listened, offline: !connectivity.isOnline,
                                      length: length, finished: finished, source: source)
            if connectivity.isOnline { Task { await PlayJournal.shared.sync() } }
        }
        if track.id == pickedID { pickedID = nil }
        listened = 0
    }

    // MARK: Riding out a broken connection

    /// Which tracks to keep a copy of: the current one first, then the next
    /// ones, then the ones just played. Saved tracks are already here.
    private func scheduleCacheRefresh() {
        guard !cacheRefreshPending else { return }
        cacheRefreshPending = true
        Task { @MainActor [weak self] in
            guard let self else { return }
            self.cacheRefreshPending = false
            self.refreshCache()
        }
    }

    private func refreshCache() {
        guard remote == nil, queue.indices.contains(index) else { return }   // a speaker plays from the server
        var picks: [Track] = []
        func add(_ i: Int) {
            guard queue.indices.contains(i) else { return }
            let t = queue[i]
            guard t.isPlayableOnDevice, !t.isComing, !downloads.isSaved(t.id), !picks.contains(where: { $0.id == t.id }) else { return }
            picks.append(t)
        }
        add(index)
        for k in 1...Self.cacheAhead { add(index + k) }
        for k in 1...Self.cacheBack { add(index - k) }
        cache.keep(picks)
    }

    /// AVPlayer stopped to wait for data while streaming: the connection is
    /// gone or slow.
    private func waitingChanged() {
        guard streamingCurrent, playWhenReady, pendingSeek == nil,
              player.timeControlStatus == .waitingToPlayAtSpecifiedRate,
              player.reasonForWaitingToPlay == .toMinimizeStalls else { return }
        streamTrouble(broken: false)
    }

    /// The copy of a track just finished. If that track's stream is stuck,
    /// carry on from the copy at once.
    private func cachedCopyReady(_ id: Int) {
        guard id == current?.id, streamingCurrent, remote == nil else { return }
        let stuck = rescueID == id
            || player.currentItem?.status == .failed
            || (playWhenReady && player.timeControlStatus == .waitingToPlayAtSpecifiedRate)
        if stuck { swapToCopy() }
    }

    /// The streamed track stalled (`broken`: false) or broke. Play on from its
    /// copy if there is one; otherwise wait for the copy or the connection,
    /// and only if neither comes go on to the next track that's here.
    private func streamTrouble(broken: Bool) {
        guard let id = current?.id else { return }
        if cache.has(id) { swapToCopy(); return }
        guard rescueID != id else { return }
        endRescue()
        rescueID = id
        rescue = Task { @MainActor [weak self] in
            for attempt in 1...12 {                     // about a minute
                try? await Task.sleep(nanoseconds: 5_000_000_000)
                guard let self, !Task.isCancelled, self.current?.id == id else { return }
                if self.cache.has(id) { self.swapToCopy(); return }
                if self.player.timeControlStatus == .playing { self.endRescue(); return }   // the stream came back
                if !self.playWhenReady { continue }                                        // paused meanwhile: just wait
                let failed = self.player.currentItem == nil || self.player.currentItem?.status == .failed
                if failed, self.connectivity.isOnline {
                    // Try the stream again from where it broke.
                    let heard = self.listened
                    let pos = self.clock.position
                    if self.loadCurrent(autoplay: true, at: pos) { self.listened = heard }
                    self.rescueID = id
                }
                // Long enough: if the next track is here, play it instead of silence.
                if attempt >= 3, self.nextIsHere() {
                    self.endRescue()
                    self.advance(by: 1, autoplay: true)
                    return
                }
            }
            guard let self, self.current?.id == id else { return }
            self.endRescue()
            self.advance(by: 1, autoplay: true)
        }
    }

    private func nextIsHere() -> Bool {
        let i = index + 1
        guard queue.indices.contains(i) else { return false }
        let id = queue[i].id
        return downloads.isSaved(id) || cache.has(id)
    }

    private func swapToCopy() {
        endRescue()
        let heard = listened
        let pos = clock.position
        let play = playWhenReady || isPlaying
        if loadCurrent(autoplay: play, at: pos) { listened = heard }
    }

    private func endRescue() {
        rescue?.cancel()
        rescue = nil
        rescueID = nil
    }

    // MARK: Observation

    private func observePlayer() {
        timeObserver = player.addPeriodicTimeObserver(
            forInterval: CMTime(seconds: 0.5, preferredTimescale: 600), queue: .main
        ) { [weak self] time in
            MainActor.assumeIsolated { self?.tick(time.seconds) }
        }
        waitObservation = player.observe(\.timeControlStatus, options: [.new]) { [weak self] _, _ in
            Task { @MainActor in self?.waitingChanged() }
        }
        let center = NotificationCenter.default
        notificationTokens.append(center.addObserver(forName: .AVPlayerItemDidPlayToEndTime, object: nil, queue: .main) { [weak self] note in
            MainActor.assumeIsolated {
                guard let self, (note.object as? AVPlayerItem) === self.player.currentItem else { return }
                self.trackEnded()
            }
        })
        notificationTokens.append(center.addObserver(forName: .AVPlayerItemFailedToPlayToEndTime, object: nil, queue: .main) { [weak self] note in
            MainActor.assumeIsolated {
                guard let self, (note.object as? AVPlayerItem) === self.player.currentItem else { return }
                if self.streamingCurrent {
                    self.streamTrouble(broken: true)
                } else {
                    self.message = L("Playback stopped: the track could not be read")
                    self.advance(by: 1, autoplay: true)
                }
            }
        })
    }

    private func tick(_ seconds: Double) {
        guard seconds.isFinite, pendingSeek == nil, !needsLoad else { return }
        if let last = lastTick, player.rate > 0, seconds > last, seconds - last < 2 {
            listened += seconds - last
        }
        lastTick = seconds
        clock.position = seconds
        if let d = player.currentItem?.duration.seconds, d.isFinite, d > 0, d != clock.duration {
            clock.duration = d
        }
        if isPlaying, Date().timeIntervalSince(lastPersist) > 5 { persist() }
    }

    // MARK: Audio session

    private func configureAudioSession() {
        try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .default, policy: .longFormAudio)
        let center = NotificationCenter.default
        notificationTokens.append(center.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] note in
            MainActor.assumeIsolated { self?.handleInterruption(note) }
        })
        notificationTokens.append(center.addObserver(forName: AVAudioSession.routeChangeNotification, object: nil, queue: .main) { [weak self] note in
            MainActor.assumeIsolated { self?.handleRouteChange(note) }
        })
    }

    private func activateSession() {
        try? AVAudioSession.sharedInstance().setActive(true)
    }

    private func handleInterruption(_ note: Notification) {
        guard let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
              let type = AVAudioSession.InterruptionType(rawValue: raw) else { return }
        if remote != nil {
            // A call or another app on this phone has nothing to do with the
            // speaker: it plays on, only the controls here step aside.
            if type == .ended {
                followRemote()
            } else {
                phoneSoundLost = Date()
                carrier.stop()
            }
            return
        }
        switch type {
        case .began:
            // A call, Siri, an alarm: the system already paused us.
            resumeAfterInterruption = isPlaying
            isPlaying = false
            playWhenReady = false
            persist()
            updateNowPlaying()
        case .ended:
            let opts = AVAudioSession.InterruptionOptions(
                rawValue: (note.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt) ?? 0)
            if resumeAfterInterruption && opts.contains(.shouldResume) { play() }
            resumeAfterInterruption = false
        @unknown default:
            break
        }
    }

    /// A button outside the app: the lock screen, headphones, a car. With
    /// headphones on it isn't meant for a speaker, so there it does nothing.
    private func fromSystem(_ action: @MainActor (LocalPlayer) -> Void) {
        if remote != nil && SilentCarrier.headphonesOn { return }
        action(self)
    }

    /// "Pause" from the lock screen. iOS also sends it by itself when
    /// headphones or a car disconnect or another app takes the sound. That is
    /// about this phone: music on a speaker goes on. So in remote mode wait a
    /// moment to see whether something like that has just happened. With Grail
    /// open on the screen nobody is at the lock screen either: the pause can
    /// only be iOS's own (an AirPod taken out, for one), and the app has its key.
    private func pauseFromSystem() {
        guard let remote else { pause(via: "lock screen"); return }
        Task { [weak self] in
            try? await Task.sleep(nanoseconds: 400_000_000)
            guard let self, self.remote === remote else { return }
            if Date().timeIntervalSince(self.phoneSoundLost) < 2
                || UIApplication.shared.applicationState == .active {
                self.followRemote()
            } else {
                self.pause(via: "lock screen")
            }
        }
    }

    private func handleRouteChange(_ note: Notification) {
        guard let raw = note.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt,
              let reason = AVAudioSession.RouteChangeReason(rawValue: raw) else { return }
        if reason == .newDeviceAvailable, remote != nil {
            // Headphones on: the speaker's controls step aside (SilentCarrier).
            followRemote()
            return
        }
        guard reason == .oldDeviceUnavailable else { return }
        // Headphones unplugged / AirPods out: never blast the phone's own
        // speaker. Music on another speaker isn't affected.
        if remote != nil {
            phoneSoundLost = Date()
            followRemote()
        } else if isPlaying {
            pause()
        }
    }

    // MARK: Lock screen & Control Center

    private func configureRemoteCommands() {
        let c = MPRemoteCommandCenter.shared()
        c.playCommand.addTarget { [weak self] _ in
            MainActor.assumeIsolated { self?.fromSystem { $0.play(via: "lock screen") } }
            return .success
        }
        c.pauseCommand.addTarget { [weak self] _ in
            MainActor.assumeIsolated { self?.fromSystem { $0.pauseFromSystem() } }
            return .success
        }
        c.togglePlayPauseCommand.addTarget { [weak self] _ in
            MainActor.assumeIsolated { self?.fromSystem { $0.toggle(via: "lock screen") } }
            return .success
        }
        c.nextTrackCommand.addTarget { [weak self] _ in
            MainActor.assumeIsolated { self?.fromSystem { $0.next() } }
            return .success
        }
        c.previousTrackCommand.addTarget { [weak self] _ in
            MainActor.assumeIsolated { self?.fromSystem { $0.previous() } }
            return .success
        }
        c.changePlaybackPositionCommand.addTarget { [weak self] event in
            guard let e = event as? MPChangePlaybackPositionCommandEvent else { return .commandFailed }
            let target = e.positionTime
            MainActor.assumeIsolated { self?.fromSystem { $0.seek(to: target) } }
            return .success
        }
        c.skipForwardCommand.isEnabled = false
        c.skipBackwardCommand.isEnabled = false
    }

    private func updateNowPlaying() {
        let center = MPNowPlayingInfoCenter.default()
        guard let t = current, remote == nil || !SilentCarrier.headphonesOn, !cardIsThePlayer else {
            center.nowPlayingInfo = nil
            return
        }
        var info: [String: Any] = [
            MPMediaItemPropertyTitle: t.displayTitle,
            // Where it sounds, when that isn't this phone.
            MPMediaItemPropertyArtist: remote.map { "\(t.artist) · \($0.speakerName)" } ?? t.artist,
            MPMediaItemPropertyAlbumTitle: t.album,
            MPMediaItemPropertyPlaybackDuration: clock.duration > 0 ? clock.duration : t.duration,
            MPNowPlayingInfoPropertyElapsedPlaybackTime: clock.position,
            MPNowPlayingInfoPropertyPlaybackRate: isPlaying ? 1.0 : 0.0,
        ]
        if let img = ImageCache.shared.cached(t.id) {
            info[MPMediaItemPropertyArtwork] = Self.artwork(img)
        } else {
            let id = t.id
            Task { [weak self] in
                guard await ImageCache.shared.load(t) != nil, let self, self.current?.id == id else { return }
                self.updateNowPlaying()
            }
        }
        center.nowPlayingInfo = info
    }

    /// Built outside the main actor: iOS calls the artwork closure on a
    /// background thread.
    private nonisolated static func artwork(_ img: UIImage) -> MPMediaItemArtwork {
        MPMediaItemArtwork(boundsSize: img.size) { _ in img }
    }

    // MARK: Persistence

    func persist() {
        mirrorToServer()
        lastPersist = Date()
        let state = SavedState(queue: queue.map(\.id), currentID: current?.id, position: clock.position,
                               radio: remote == nil ? radio : nil, radioQueued: Array(radioQueued))
        if let data = try? JSONEncoder().encode(state) {
            UserDefaults.standard.set(data, forKey: Self.stateKey)
        }
    }

    /// Back to where the person left off — paused. Opening the app never
    /// makes a sound by itself.
    private func restore() {
        guard let data = UserDefaults.standard.data(forKey: Self.stateKey),
              let state = try? JSONDecoder().decode(SavedState.self, from: data) else { return }
        radio = state.radio
        radioQueued = Set(state.radioQueued ?? [])
        let tracks = state.queue.compactMap { library.track($0) }
        guard !tracks.isEmpty else { return }
        queue = tracks
        index = state.currentID.flatMap { id in tracks.firstIndex { $0.id == id } } ?? 0
        clock.position = state.position
        clock.duration = current?.duration ?? 0
        needsLoad = true
        isPlaying = false
        updateNowPlaying()
    }
}

// MARK: This phone as a device

extension LocalPlayer {
    /// Says "this phone is here" every few seconds while the app is open (and
    /// while it plays in the background), so the web lists it among the
    /// person's devices and can move the music to it. Moved here, the phone
    /// takes the server's queue and place and plays them itself, and keeps
    /// the server told (the track, pause, the place) so every screen shows
    /// it, until another device takes the music.
    func startPresence() {
        guard presenceTask == nil else { return }
        presenceTask = Task { [weak self] in
            while !Task.isCancelled {
                await self?.beat()
                let foreground = UIApplication.shared.applicationState == .active
                try? await Task.sleep(for: .seconds(foreground ? 4 : 10))
                guard let self else { return }
                // In the background only while it plays: else iOS stops the app anyway.
                if UIApplication.shared.applicationState != .active, !self.isPlaying { break }
            }
            self?.presenceTask = nil
        }
    }

    private func beat() async {
        guard connectivity.isOnline, jamHostID == nil, !handingOver else { return }
        var body: [String: Any] = [
            "device_id": AppConfig.deviceID,
            "device_name": UIDevice.current.name,
            "device_info": ["kind": UIDevice.current.userInterfaceIdiom == .pad ? "tablet" : "phone",
                            "app": "Grail iOS"],
        ]
        if hosting, remote == nil {
            body["position_sec"] = clock.position
            if let serverRev { body["rev"] = serverRev }
        }
        guard let answer = try? await APIClient.shared.heartbeat(body), !handingOver else { return }
        let active = answer.active ?? false
        defer { wasActive = active }
        if remote != nil {
            hosting = false
            listenAsHost(false)
            return
        }
        listenAsHost(active && hosting && answer.hasJamGuests)
        // Friends in your jam while you play on this phone: the phone becomes
        // the jam's player, so they see and hear what plays and can add to it.
        if !hosting, answer.hasJamGuests, isPlaying, current != nil {
            await hostJam()
            return
        }
        if active, hosting {
            if let rev = answer.rev { serverRev = rev }
            if answer.changed == true { await follow() }
            else if mineIDs() != sentIDs { sendQueue() }
            return
        }
        if active, !hosting {
            // Only a move made while the app is open: the server still naming
            // this phone from before (the app was closed) never makes a sound;
            // it lets go instead, so another device can play.
            if wasActive == false {
                await takeOver()
            } else if wasActive == nil, !isPlaying {
                _ = try? await APIClient.shared.playerCommand("release", ["position": clock.position])
            }
        } else if !active, hosting {
            hosting = false
            // The jam lost its player while this phone slept: nobody took the
            // music, so it is still ours: take it back rather than stop.
            if answer.free == true, answer.hasJamGuests {
                if isPlaying { await hostJam() }
                return
            }
            if isPlaying {
                pause(via: "elsewhere")
                message = L("Playing on another device now")
            }
        }
    }

    /// The music moved here: the server's queue and place, playing if it was.
    private func takeOver() async {
        guard let snap = try? await APIClient.shared.playerState(),
              snap.activeDeviceID == AppConfig.deviceID,
              snap.queue.indices.contains(snap.currentIdx) else { return }
        recordListen()
        queue = snap.queue.map { library.track($0.id) ?? $0 }
        index = snap.currentIdx
        radioQueued = snap.radioIDs
        radio = snap.radioMode ? (snap.radioSource == "liked" ? .liked : .library) : nil
        shuffleOn = snap.shuffle
        unshuffled = nil
        let playing = snap.status == "playing"
        mirrored = Mirror(trackID: current?.id, playing: playing)
        hosting = true
        if loadCurrent(autoplay: playing, at: snap.position) {
            message = L("Playing on this {0}", UIDevice.current.model)
        } else {
            message = L("Can't play it here: not saved on this phone")
        }
        persist()
    }

    /// The queue as the server keeps it (radio picks stay on the phone).
    private func mineIDs() -> [Int] {
        queue.enumerated().filter { $0.offset <= index || !radioQueued.contains($0.element.id) }.map(\.element.id)
    }

    /// Put this phone's queue and place on the server and make the phone the
    /// device that plays it.
    private func hostJam() async {
        let api = APIClient.shared
        let ids = mineIDs()
        guard (try? await api.playerCommand("load", ["track_ids": ids, "index": max(index, 0),
                                                     "position": clock.position, "play": isPlaying])) != nil,
              let snap = try? await api.playerCommand("claim", ["position": clock.position]) else { return }
        hosting = true
        mirrored = Mirror(trackID: current?.id, playing: isPlaying)
        sentIDs = ids
        serverRev = snap.rev
    }

    /// While friends are in your jam and it plays here, the room's changes (a
    /// guest skipped, paused, queued) come down a stream at once: waiting for
    /// the next heartbeat kept a skip silent for up to ten seconds.
    private func listenAsHost(_ on: Bool) {
        guard on else { hostStream?.cancel(); hostStream = nil; return }
        guard hostStream == nil else { return }
        hostStream = Task { [weak self] in
            while !Task.isCancelled {
                do {
                    var req = URLRequest(url: try APIClient.shared.url("/api/player/stream?room=me"))
                    req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
                    let (bytes, response) = try await RemoteSession.streamSession.bytes(for: req)
                    guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
                    for try await line in bytes.lines {
                        guard line.hasPrefix("data:"),
                              let data = String(line.dropFirst(5)).trimmingCharacters(in: .whitespaces).data(using: .utf8),
                              let snap = try? JSONDecoder().decode(PlayerSnapshot.self, from: data),
                              let self else { continue }
                        guard snap.activeDeviceID == AppConfig.deviceID, self.ownCommands == 0,
                              snap.rev > (self.serverRev ?? -1) else { continue }
                        let ids = snap.queue.map(\.id)
                        let same = snap.queue.indices.contains(snap.currentIdx)
                            && ids[snap.currentIdx] == self.mirrored.trackID
                            && (snap.status == "playing") == self.mirrored.playing && ids == self.sentIDs
                        if same { self.serverRev = snap.rev } else { await self.follow() }
                    }
                } catch {}
                if Task.isCancelled { return }
                try? await Task.sleep(nanoseconds: 2_000_000_000)
            }
        }
    }

    /// A change made here (Play next, a drag, a removal) goes to the server.
    private func sendQueue() {
        let ids = mineIDs()
        sentIDs = ids
        let args: [String: Any] = ["track_ids": ids, "index": max(index, 0), "position": clock.position, "play": isPlaying]
        Task { [weak self] in
            self?.ownCommands += 1
            defer { self?.ownCommands -= 1 }
            if let snap = try? await APIClient.shared.playerCommand("load", args) { self?.serverRev = snap.rev }
        }
    }

    /// Someone else changed the player (a jam guest queued, skipped or
    /// paused): take the server's queue, track and play state.
    private func follow() async {
        guard let snap = try? await APIClient.shared.playerState(),
              snap.activeDeviceID == AppConfig.deviceID,
              snap.queue.indices.contains(snap.currentIdx) else { return }
        let tracks = snap.queue.map { library.track($0.id) ?? $0 }
        let playing = snap.status == "playing"
        let sameTrack = tracks[snap.currentIdx].id == current?.id
        // Radio picks the phone added stay after the server's queue.
        let radio = queue.dropFirst(index + 1).filter { radioQueued.contains($0.id) && !snap.queue.map(\.id).contains($0.id) }
        queue = tracks + radio
        index = snap.currentIdx
        mirrored = Mirror(trackID: current?.id, playing: playing)
        sentIDs = mineIDs()
        serverRev = snap.rev
        if !sameTrack {
            _ = loadCurrent(autoplay: playing, at: snap.position)
        } else if playing != isPlaying {
            playing ? play(via: "jam") : pause(via: "jam")
        }
        persist()
    }

    /// While the music is here: a new track, a pause or a play goes to the
    /// server too.
    fileprivate func mirrorToServer() {
        // A track still downloading isn't in the library: the server can't name it.
        guard hosting, remote == nil, connectivity.isOnline else { return }
        let now = Mirror(trackID: current?.id, playing: isPlaying)
        guard now != mirrored else { return }
        let before = mirrored
        mirrored = now
        let api = APIClient.shared
        if now.trackID != before.trackID {
            let ids = mineIDs()
            sentIDs = ids
            let args: [String: Any] = ["track_ids": ids, "index": max(index, 0),
                                       "position": clock.position, "play": now.playing]
            Task { [weak self] in
                self?.ownCommands += 1
                defer { self?.ownCommands -= 1 }
                if let snap = try? await api.playerCommand("load", args) { self?.serverRev = snap.rev }
            }
        } else {
            let cmd = now.playing ? "resume" : "pause"
            Task { [weak self] in
                self?.ownCommands += 1
                defer { self?.ownCommands -= 1 }
                if let snap = try? await api.playerCommand(cmd, ["via": "phone"]) { self?.serverRev = snap.rev }
            }
        }
    }
}
