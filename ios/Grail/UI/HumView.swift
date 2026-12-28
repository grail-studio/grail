import AVFoundation
import SwiftUI

// MARK: Hum a song

/// The key beside Discover's search: hum, sing or whistle a tune and Grail
/// finds it in the library (server: hum.py).
struct HumButton: View {
    @State private var open = false

    var body: some View {
        Button { open = true } label: { Image(systemName: "mic").grailChip() }
            .buttonStyle(.plain)
            .accessibilityLabel(L("Hum a song"))
            .sheet(isPresented: $open) { HumView().grailSheet().presentationDetents([.medium, .large]) }
    }
}

/// Records up to 12 seconds, sends it to the server, shows what fits.
struct HumView: View {
    private enum Stage: Equatable {
        case ready, recording, searching, found, nothing, failed(String)
    }

    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var connectivity: Connectivity

    @State private var stage = Stage.ready
    @State private var progress = 0.0
    @State private var recorder: AVAudioRecorder?
    @State private var tracks: [Track] = []
    @State private var queryID: String?
    @State private var timer: Task<Void, Never>?

    private static let seconds = 12.0
    private var file: URL { FileManager.default.temporaryDirectory.appendingPathComponent("hum.m4a") }

    var body: some View {
        List {
            VStack(spacing: 14) {
                Text(L("Hum a song")).font(.custom("Pangolin-Regular", size: 26)).foregroundStyle(Color.grailInk)
                Text(L("Hum, sing or whistle a bit of the tune. Grail looks for it among your tracks."))
                    .font(.footnote).foregroundStyle(.secondary).multilineTextAlignment(.center)
                recordKey
                Text(caption).font(.subheadline).foregroundStyle(Color.grailInk).multilineTextAlignment(.center)
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 12)
            .listRowSeparator(.hidden)
            .listRowBackground(Color.clear)

            if stage == .found {
                ForEach(Array(tracks.enumerated()), id: \.element.id) { i, track in
                    Button { play(i) } label: { TrackRow(track: track) }
                        .buttonStyle(.plain)
                        .listRowBackground(Color.clear)
                }
            }
        }
        .listStyle(.plain)
        .onDisappear { stop(send: false) }
    }

    private var caption: String {
        switch stage {
        case .ready: return connectivity.isOnline ? L("Tap and hum") : L("Search needs the server")
        case .recording: return L("Listening… tap to stop")
        case .searching: return L("Looking for the tune…")
        case .found: return L("Is it one of these?")
        case .nothing: return L("Couldn't find that tune. Try a part with singing, a bit longer.")
        case .failed(let why): return why
        }
    }

    private var recordKey: some View {
        Button { stage == .recording ? stop(send: true) : start() } label: {
            ZStack {
                Circle().fill(Color.grailInk).offset(x: 3, y: 3)
                Circle().fill(stage == .recording ? Color.grailPink : Color.grailWindow)
                Circle().strokeBorder(Color.grailInk, lineWidth: 2)
                Circle().trim(from: 0, to: progress)
                    .stroke(Color.grailInk, style: StrokeStyle(lineWidth: 4, lineCap: .round))
                    .rotationEffect(.degrees(-90))
                    .padding(7)
                if stage == .searching {
                    ProgressView().tint(Color.grailInk)
                } else {
                    Image(systemName: stage == .recording ? "stop.fill" : "mic.fill")
                        .font(.system(size: 30, weight: .semibold)).foregroundStyle(Color.grailInk)
                }
            }
            .frame(width: 96, height: 96)
        }
        .buttonStyle(.plain)
        .disabled(stage == .searching || !connectivity.isOnline)
        .accessibilityLabel(stage == .recording ? L("Stop") : L("Hum a song"))
    }

    private func start() {
        Task {
            guard await AVAudioApplication.requestRecordPermission() else {
                stage = .failed(L("Grail may not use the microphone. Allow it in Settings → Grail."))
                return
            }
            if player.isPlaying, player.remote == nil { player.pause() }
            let session = AVAudioSession.sharedInstance()
            do {
                try session.setCategory(.playAndRecord, mode: .measurement, options: [.defaultToSpeaker])
                try session.setActive(true)
                let r = try AVAudioRecorder(url: file, settings: [
                    AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: 22050, AVNumberOfChannelsKey: 1,
                    AVEncoderAudioQualityKey: AVAudioQuality.medium.rawValue,
                ])
                guard r.record(forDuration: Self.seconds) else { throw CocoaError(.fileWriteUnknown) }
                recorder = r
                stage = .recording
                progress = 0
                timer = Task {
                    while !Task.isCancelled, let r = recorder, r.isRecording {
                        progress = min(1, r.currentTime / Self.seconds)
                        try? await Task.sleep(nanoseconds: 100_000_000)
                    }
                    if !Task.isCancelled, stage == .recording { stop(send: true) }
                }
            } catch {
                restoreSession()
                stage = .failed(L("Couldn't start recording"))
            }
        }
    }

    private func stop(send: Bool) {
        timer?.cancel()
        timer = nil
        guard let r = recorder else { return }
        recorder = nil
        // Stopped by itself after 12 s, or by a tap before.
        let heard = r.isRecording ? r.currentTime : Self.seconds
        r.stop()
        restoreSession()
        guard send else { return }
        guard heard >= 2 else { stage = .ready; progress = 0; return }
        stage = .searching
        progress = 0
        Task { await search() }
    }

    private func restoreSession() {
        try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .default, policy: .longFormAudio)
    }

    private func search() async {
        do {
            let data = try Data(contentsOf: file)
            let answer = try await APIClient.shared.hum(data)
            queryID = answer.id
            tracks = answer.tracks.compactMap { library.track($0.id) }
            stage = tracks.isEmpty ? .nothing : .found
        } catch {
            stage = .failed(L("Couldn't hear the recording"))
        }
    }

    private func play(_ i: Int) {
        player.play(tracks, startAt: i)
        if let queryID {
            let id = tracks[i].id
            Task { try? await APIClient.shared.humPicked(queryID, trackID: id) }
        }
    }
}
