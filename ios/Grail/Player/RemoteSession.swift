import AVFoundation
import Foundation
import MediaPlayer
import UIKit

/// The phone as a remote for a speaker that plays this person's player
/// (docs/player-protocol.md, section 9). Live state comes over the server's
/// SSE stream; snapshots older than one already seen are dropped (rev).
///
/// Nothing here guesses who is playing: the speaker's device id comes from
/// the server's answer to "Play here", and the session ends as soon as a
/// snapshot names another device (LocalPlayer.applyRemote).
@MainActor
final class RemoteSession: ObservableObject {
    private(set) var speakerID: String
    @Published private(set) var speakerName: String
    /// The speaker's device id, as the server made it active. nil in a jam:
    /// there the host decides where it plays, and that may change.
    private(set) var speakerDeviceID: String?
    /// Whose player: "me", or "u:<host id>" as a jam guest.
    let room: String

    @Published private(set) var volume: Double = 1
    /// What plays right now, also in a jam.
    private var playingDeviceID: String?

    /// Whether the phone's volume buttons can mean that device. In a jam the
    /// host may be playing on their own phone: its volume is theirs.
    var takesVolume: Bool { room == "me" || playingDeviceID?.hasPrefix("cast-") == true }

    private let onSnapshot: @MainActor (PlayerSnapshot) -> Void
    private var lastRev = Int.min
    private var streamTask: Task<Void, Never>?
    private var volumeTask: Task<Void, Never>?

    /// The SSE connection idles up to 25 s between keepalives: the normal
    /// API session's 10 s request timeout would cut it.
    private static let streamSession: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 60
        cfg.timeoutIntervalForResource = 7 * 24 * 3600
        cfg.waitsForConnectivity = false
        cfg.httpCookieStorage = .shared
        cfg.httpShouldSetCookies = true
        return URLSession(configuration: cfg)
    }()

    init(speaker: Speaker, first: PlayerSnapshot, room: String = "me",
         onSnapshot: @escaping @MainActor (PlayerSnapshot) -> Void) {
        speakerID = speaker.id
        speakerName = speaker.name
        self.room = room
        speakerDeviceID = room == "me" ? first.activeDeviceID : nil
        self.onSnapshot = onSnapshot
        volume = first.volume
        playingDeviceID = first.activeDeviceID
        lastRev = first.rev
    }

    /// The music went on to another speaker (a jam guest chose it, or you did
    /// in a browser): stay the remote, now for that one.
    func moved(to deviceID: String) {
        speakerDeviceID = deviceID
        speakerID = "device:\(deviceID)"
    }

    func rename(_ name: String, speakerID id: String?) {
        speakerName = name
        if let id { speakerID = id }
    }

    func start() {
        streamTask?.cancel()
        streamTask = Task { [weak self] in await self?.streamLoop() }
    }

    func stop() {
        streamTask?.cancel()
        streamTask = nil
        volumeTask?.cancel()
    }

    /// Back in the foreground: the stream may have been frozen meanwhile.
    func refresh() {
        Task { [weak self] in
            guard let room = self?.room else { return }
            if let snap = try? await APIClient.shared.playerState(room: room) { self?.accept(snap) }
        }
        start()
    }

    func accept(_ snap: PlayerSnapshot) {
        guard snap.rev > lastRev else { return }
        lastRev = snap.rev
        playingDeviceID = snap.activeDeviceID
        if volumeTask == nil { volume = snap.volume }
        onSnapshot(snap)
    }

    /// Fire and forget; the answer carries the new state.
    func send(_ cmd: String, _ args: [String: Any] = [:]) {
        Task { [weak self] in await self?.sendNow(cmd, args) }
    }

    /// Wait for the answer (used when the next step depends on it).
    func sendNow(_ cmd: String, _ args: [String: Any] = [:]) async {
        // From the lock screen the app may be about to sleep: finish this first.
        let app = UIApplication.shared
        var task = UIBackgroundTaskIdentifier.invalid
        task = app.beginBackgroundTask(withName: "player command") {
            app.endBackgroundTask(task)
            task = .invalid
        }
        if let snap = try? await APIClient.shared.playerCommand(cmd, args, room: room) { accept(snap) }
        if task != .invalid { app.endBackgroundTask(task) }
    }

    /// The slider moves continuously: send where it stopped.
    func setVolume(_ level: Double) {
        volume = level
        volumeTask?.cancel()
        volumeTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 250_000_000)
            guard !Task.isCancelled, let self else { return }
            await self.sendNow("volume", ["level": level])
            self.volumeTask = nil
        }
    }

    /// Until the last volume change has reached the server.
    func volumeSent() async { await volumeTask?.value }

    private func streamLoop() async {
        while !Task.isCancelled {
            do {
                var req = URLRequest(url: try APIClient.shared.url("/api/player/stream?room=\(room)"))
                req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
                let (bytes, response) = try await Self.streamSession.bytes(for: req)
                guard (response as? HTTPURLResponse)?.statusCode == 200 else {
                    throw URLError(.badServerResponse)
                }
                for try await line in bytes.lines {
                    guard line.hasPrefix("data:") else { continue }
                    let json = String(line.dropFirst(5)).trimmingCharacters(in: .whitespaces)
                    if let data = json.data(using: .utf8),
                       let snap = try? JSONDecoder().decode(PlayerSnapshot.self, from: data) {
                        accept(snap)
                    }
                }
            } catch {
                // Dropped or refused: try again shortly (Connectivity ends the
                // session if the server is really gone).
            }
            if Task.isCancelled { return }
            try? await Task.sleep(nanoseconds: 2_000_000_000)
        }
    }
}

/// Puts a speaker's (or a jam's) music on this phone's lock screen and in
/// Control Center. iOS shows those controls only for the app that is playing
/// sound itself, and stops an app in the background that isn't. So while the
/// speaker plays, the phone plays silence: the controls appear, and the app
/// stays awake to follow the track changes.
@MainActor
final class SilentCarrier {
    /// Settings → "Speaker on the lock screen". On unless turned off.
    static let settingKey = "remote.lockscreen"
    static var enabled: Bool { UserDefaults.standard.object(forKey: settingKey) as? Bool ?? true }

    /// Headphones (or a car, or AirPlay) are this phone's output. Their buttons, and
    /// taking one out of the ear, are about the phone: with them on, the phone
    /// leaves the speaker's music alone and shows no controls for it.
    static var headphonesOn: Bool {
        let personal: Set<AVAudioSession.Port> = [.headphones, .bluetoothA2DP, .bluetoothLE, .bluetoothHFP,
                                                  .usbAudio, .carAudio, .airPlay]
        return AVAudioSession.sharedInstance().currentRoute.outputs.contains { personal.contains($0.portType) }
    }

    /// The silence is playing: the lock screen and the volume buttons are ours.
    var isRunning: Bool { player?.isPlaying == true }
    /// It stopped, also when that came a moment after the pause.
    var stopped: (() -> Void)?

    private var player: AVAudioPlayer?
    private var stopping: Task<Void, Never>?

    /// Follow the speaker: silence while it plays, none while it's paused.
    func follow(playing: Bool) {
        if Self.headphonesOn {
            stop()
            return
        }
        guard playing, Self.enabled else {
            guard player?.isPlaying == true, stopping == nil else { return }
            // Between two tracks a speaker is "not playing" for a moment.
            stopping = Task { [weak self] in
                try? await Task.sleep(nanoseconds: 3_000_000_000)
                guard !Task.isCancelled else { return }
                self?.stop()
            }
            return
        }
        stopping?.cancel()
        stopping = nil
        guard player?.isPlaying != true else { return }
        // Never cut off a video or a call on this phone just to show controls.
        guard !AVAudioSession.sharedInstance().isOtherAudioPlaying else { return }
        if player == nil {
            player = try? AVAudioPlayer(data: Self.silence)
            player?.numberOfLoops = -1
        }
        try? AVAudioSession.sharedInstance().setActive(true)
        player?.play()
    }

    func stop() {
        stopping?.cancel()
        stopping = nil
        player?.pause()
        stopped?()
    }

    /// Ten seconds of nothing: a WAV, 8 kHz, 16-bit, mono.
    private static let silence: Data = {
        let rate: UInt32 = 8000, bytes: UInt32 = rate * 2 * 10
        var d = Data()
        func put<T: FixedWidthInteger>(_ v: T) { withUnsafeBytes(of: v.littleEndian) { d.append(contentsOf: $0) } }
        d.append(contentsOf: Array("RIFF".utf8)); put(UInt32(36) + bytes)
        d.append(contentsOf: Array("WAVEfmt ".utf8)); put(UInt32(16))
        put(UInt16(1)); put(UInt16(1)); put(rate); put(rate * 2); put(UInt16(2)); put(UInt16(16))
        d.append(contentsOf: Array("data".utf8)); put(bytes)
        d.append(Data(count: Int(bytes)))
        return d
    }()
}

/// The phone's volume buttons turn the speaker up and down, from any screen:
/// another app, the lock screen, Control Center. iOS has no such thing for
/// speakers it doesn't know, so while the silence above plays, the phone's own
/// volume stands in for the speaker's: it is set to the speaker's level, and
/// what the buttons change there goes to the speaker. Afterwards the phone
/// gets its own volume back.
@MainActor
final class VolumeButtons {
    /// Settings → "Volume buttons turn the speaker". Off unless turned on:
    /// the phone's own volume can't be changed meanwhile, and the speaker has
    /// its keys on the card (SpeakerCard).
    static let settingKey = "remote.buttons"
    static var enabled: Bool { UserDefaults.standard.bool(forKey: settingKey) }

    /// The speaker's level now, and a new one from the buttons.
    var level: () -> Double = { 1 }
    var changed: (Double) -> Void = { _ in }

    /// Never shown: iOS lets an app set the volume only through this slider.
    private let view = MPVolumeView(frame: .zero)
    private var observation: NSKeyValueObservation?
    private var own: Float?                 // the phone's volume before
    private var last: Float = 0
    private var asked: (level: Float, until: Date)?
    private var pressedAt = Date.distantPast
    private var settle: Task<Void, Never>?

    /// Headphones, AirPlay and calls keep their own volume.
    private static var onPhoneSpeaker: Bool {
        AVAudioSession.sharedInstance().currentRoute.outputs.contains { $0.portType == .builtInSpeaker }
    }

    /// Call it with every news from the speaker; it only acts on a difference.
    func follow(active: Bool) {
        guard active, Self.enabled, Self.onPhoneSpeaker else {
            stop()
            return
        }
        if observation == nil {
            let audio = AVAudioSession.sharedInstance()
            own = audio.outputVolume
            last = audio.outputVolume
            observation = audio.observe(\.outputVolume, options: [.new]) { [weak self] _, change in
                guard let value = change.newValue else { return }
                Task { @MainActor in self?.moved(to: value) }
            }
        }
        align()
    }

    func stop() {
        guard observation != nil else { return }
        observation?.invalidate()
        observation = nil
        settle?.cancel()
        asked = nil
        // Headphones have a volume of their own: leave that one alone.
        if let own, Self.onPhoneSpeaker { set(own) }
        own = nil
    }

    private func align() {
        // Not while someone is pressing: the speaker's answer comes a bit later.
        guard observation != nil, Date().timeIntervalSince(pressedAt) > 1.5 else { return }
        let want = Float(min(max(level(), 0), 1))
        guard abs(want - AVAudioSession.sharedInstance().outputVolume) > 0.02 else { return }
        asked = (want, Date().addingTimeInterval(1))
        set(want)
    }

    private func moved(to value: Float) {
        guard observation != nil, Self.onPhoneSpeaker else { return }
        let step = value - last
        last = value
        if let asked, Date() < asked.until, abs(value - asked.level) < 0.02 {
            self.asked = nil                // that was us
            return
        }
        guard abs(step) > 0.001 else { return }
        pressedAt = Date()
        // By the step, not to the value: should the phone's volume not have
        // followed the speaker's, a press still never makes it jump.
        changed(min(max(level() + Double(step), 0), 1))
        settle?.cancel()
        settle = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 1_800_000_000)
            guard !Task.isCancelled else { return }
            self?.align()
        }
    }

    private func set(_ value: Float) {
        view.subviews.lazy.compactMap { $0 as? UISlider }.first?.value = value
    }
}
