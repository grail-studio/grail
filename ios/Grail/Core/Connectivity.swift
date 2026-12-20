import Foundation
import Network

/// Is the server reachable right now? Without the VPN it isn't, and that is a
/// normal state, not an error: the app keeps working on what's saved.
///
/// The check is "does the server answer within 3 s", never "is a VPN on":
/// it runs on launch, on every network change (VPN up/down is one), when the
/// app comes to the foreground, and on a slow timer.
@MainActor
final class Connectivity: ObservableObject {
    enum State: Equatable {
        case checking
        case notConfigured
        case offline      // server unreachable: no VPN, server down, wrong address
        case signedOut    // reachable, but the session cookie is missing or expired
        case online
    }

    @Published private(set) var state: State = .checking
    @Published private(set) var user: User?
    @Published private(set) var lastChecked: Date?

    var isOnline: Bool { state == .online }

    private let monitor = NWPathMonitor()
    private var loop: Task<Void, Never>?
    private var checking = false

    init() {
        monitor.pathUpdateHandler = { [weak self] _ in
            Task { @MainActor in self?.checkNow() }
        }
        monitor.start(queue: DispatchQueue(label: "grail.network-path"))
        loop = Task { [weak self] in
            while !Task.isCancelled {
                await self?.check()
                let online = self?.isOnline ?? false
                try? await Task.sleep(nanoseconds: (online ? 60 : 15) * 1_000_000_000)
            }
        }
    }

    deinit {
        monitor.cancel()
        loop?.cancel()
    }

    func checkNow() {
        Task { await check() }
    }

    func check() async {
        guard AppConfig.serverURL != nil else {
            state = .notConfigured
            return
        }
        guard !checking else { return }
        checking = true
        defer { checking = false }
        let result = await APIClient.shared.probe()
        lastChecked = Date()
        switch result {
        case .signedIn(let u):
            user = u
            state = .online
        case .signedOut:
            user = nil
            state = .signedOut
        case .unreachable:
            state = .offline
        }
    }

    /// After sign-in / sign-out / a new server address.
    func setSignedIn(_ user: User?) {
        self.user = user
        state = user == nil ? .signedOut : .online
    }
}
