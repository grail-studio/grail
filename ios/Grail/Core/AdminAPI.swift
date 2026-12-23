import Foundation

/// What only an admin may see and change. The server checks it on every call;
/// the app only hides the pages from everyone else.

struct AdminUser: Decodable, Identifiable, Hashable {
    let id: Int
    let username: String
    let isAdmin: Bool
    enum CodingKeys: String, CodingKey { case id, username, isAdmin = "is_admin" }
}

struct AdminSpeaker: Decodable, Identifiable, Hashable {
    let id: String
    let name: String
    var members: [Int]
    let token: String?
}

/// A speaker waiting to be added, with the code it shows.
struct PendingSpeaker: Decodable, Identifiable, Hashable {
    let code: String
    let name: String
    var id: String { code }
}

/// What the server's finder sees: speakers on the network and the server's own sound outputs.
struct FoundSpeakers: Decodable {
    struct Item: Decodable, Identifiable, Hashable {
        let uid: String
        let kind: String
        let name: String
        let detail: String
        let added: Bool
        var id: String { uid }
        var place: String {
            switch kind {
            case "wired": L("Plugged into the server")
            case "bluetooth": "Bluetooth"
            default: L("On the network")
            }
        }
    }
    /// Is the finder running at all?
    let finder: Bool
    let speakers: [Item]
}

struct SharingStatus: Decodable, Equatable {
    let enabled: Bool
    let fileCount: Int
    enum CodingKeys: String, CodingKey { case enabled, fileCount = "file_count" }
}

struct LyricsBackfill: Decodable, Equatable {
    let running: Bool
    let total: Int?
    let done: Int?
}

struct BlockedScan: Decodable {
    struct Song: Decodable, Identifiable, Hashable {
        let id: Int
        let title: String?
        let artist: String?
        let album: String?
    }
    struct Artist: Decodable, Identifiable, Hashable {
        let name: String
        let tracks: [Song]
        var id: String { name }
    }
    let artists: [Artist]
    let checked: Int
    let total: Int
    let unchecked: Int
}

struct LibraryScan: Decodable, Equatable {
    let running: Bool
    let added: Int?
}

/// /api/settings: the server describes its settings, the app draws them.
/// Servers that are set up by environment variables only don't have it.
struct ServerSettings: Decodable {
    struct Item: Decodable, Identifiable, Hashable {
        let key: String
        let group: String
        let groupLabel: String
        let label: String
        let help: String
        let kind: String          // text | password | bool | choice | textarea
        let choices: [String]
        let choiceLabels: [String]?     // shown instead of the values (older servers send none)
        let secret: Bool
        let isSet: Bool
        let value: String
        let fromEnv: Bool
        let env: String?
        var id: String { key }
        enum CodingKeys: String, CodingKey {
            case key, group, label, help, kind, choices, secret, value, env
            case groupLabel = "group_label", isSet = "is_set", fromEnv = "from_env"
            case choiceLabels = "choice_labels"
        }
        func choiceLabel(_ value: String) -> String {
            guard let i = choices.firstIndex(of: value), let labels = choiceLabels, i < labels.count else { return value }
            return labels[i]
        }
    }
    struct Soulseek: Decodable, Equatable {
        let reachable: Bool
        let loggedIn: Bool
        let connecting: Bool
        let username: String
        let error: String
        enum CodingKeys: String, CodingKey {
            case reachable, connecting, username, error
            case loggedIn = "logged_in"
        }
    }
    let settings: [Item]
    let soulseek: Soulseek
    let file: String
    let raw: String
}

extension APIClient {
    private func part(_ s: String) -> String {
        s.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed.subtracting(CharacterSet(charactersIn: "/?#"))) ?? s
    }

    private func send<T: Decodable>(_ path: String, _ method: String, _ json: [String: Any] = [:],
                                    as type: T.Type, timeout: TimeInterval = 10) async throws -> T {
        try JSONDecoder().decode(T.self, from: try await request(path, method: method, json: json, timeout: timeout))
    }

    // People

    func adminUsers() async throws -> [AdminUser] {
        try await get("/api/admin/users", as: [AdminUser].self)
    }

    func adminAddUser(name: String, password: String, isAdmin: Bool) async throws {
        try await request("/api/admin/users", method: "POST",
                          json: ["username": name, "password": password, "is_admin": isAdmin])
    }

    func adminSetPassword(_ id: Int, _ password: String) async throws {
        try await request("/api/admin/users/\(id)", method: "PUT", json: ["password": password])
    }

    func adminSetAdmin(_ id: Int, _ isAdmin: Bool) async throws {
        try await request("/api/admin/users/\(id)", method: "PUT", json: ["is_admin": isAdmin])
    }

    func adminDeleteUser(_ id: Int) async throws {
        try await request("/api/admin/users/\(id)", method: "DELETE")
    }

    // Speakers

    func adminSpeakers() async throws -> [AdminSpeaker] {
        try await get("/api/admin/devices", as: [AdminSpeaker].self)
    }

    func adminAddSpeaker(name: String) async throws {
        try await request("/api/admin/devices", method: "POST", json: ["name": name])
    }

    func adminSetMembers(_ id: String, _ members: [Int]) async throws {
        try await request("/api/admin/devices/\(part(id))", method: "PUT", json: ["members": members])
    }

    func adminNewToken(_ id: String) async throws {
        try await request("/api/admin/devices/\(part(id))", method: "PUT", json: ["rotate_token": true])
    }

    func adminDeleteSpeaker(_ id: String) async throws {
        try await request("/api/admin/devices/\(part(id))", method: "DELETE")
    }

    func foundSpeakers() async throws -> FoundSpeakers {
        try await get("/api/speakers/found", as: FoundSpeakers.self)
    }

    func searchSpeakers() async throws {
        try await request("/api/speakers/found/scan", method: "POST")
    }

    func addFoundSpeaker(uid: String, name: String) async throws {
        try await request("/api/speakers/found/add", method: "POST", json: ["uid": uid, "name": name])
    }

    func pendingSpeakers() async throws -> [PendingSpeaker] {
        try await get("/api/speakers/pending", as: [PendingSpeaker].self)
    }

    func answerSpeaker(code: String, approve: Bool) async throws {
        try await request("/api/speakers/pending/\(part(code))", method: "POST", json: ["approve": approve])
    }

    // Sharing on Soulseek

    func sharing() async throws -> SharingStatus {
        try await get("/api/sharing/status", as: SharingStatus.self)
    }

    /// The server also asks slskd to look again, which takes a while.
    func setSharing(_ on: Bool) async throws -> SharingStatus {
        try await send("/api/sharing/toggle", "POST", ["enabled": on], as: SharingStatus.self, timeout: 60)
    }

    func syncSharing() async throws -> SharingStatus {
        try await send("/api/sharing/sync", "POST", as: SharingStatus.self, timeout: 60)
    }

    // Lyrics and the library

    func lyricsBackfill() async throws -> LyricsBackfill {
        try await get("/api/lyrics/backfill", as: LyricsBackfill.self)
    }

    func startLyricsBackfill(soulseek: Bool) async throws -> LyricsBackfill {
        try await send("/api/lyrics/backfill", "POST", ["soulseek": soulseek], as: LyricsBackfill.self, timeout: 30)
    }

    func blockedTracks() async throws -> BlockedScan {
        try await get("/api/admin/blocked-tracks", as: BlockedScan.self, timeout: 20)
    }

    func libraryScan() async throws -> LibraryScan {
        try await get("/api/library/scan", as: LibraryScan.self)
    }

    func startLibraryScan() async throws -> LibraryScan {
        try await send("/api/library/scan", "POST", as: LibraryScan.self)
    }

    // Server settings

    /// nil: this server has no settings page.
    func serverSettings() async throws -> ServerSettings? {
        do {
            return try await get("/api/settings", as: ServerSettings.self, timeout: 15)
        } catch APIError.http(404, _) {
            return nil
        }
    }

    func saveServerSettings(_ values: [String: String], clear: [String] = []) async throws -> ServerSettings {
        try await send("/api/settings", "PUT", ["values": values, "clear": clear], as: ServerSettings.self, timeout: 15)
    }

    func saveSettingsFile(_ text: String) async throws -> ServerSettings {
        try await send("/api/settings/raw", "PUT", ["text": text], as: ServerSettings.self, timeout: 15)
    }

    func soulseekLogin(username: String, password: String) async throws {
        try await request("/api/settings/soulseek", method: "POST",
                          json: ["username": username, "password": password], timeout: 45)
    }

    struct Sources: Decodable {
        struct Soulseek: Decodable { let connected: Bool; let user: String? }
        let sources: [String: Bool]
        let soulseek: Soulseek
    }

    /// nil: this server can't switch sources on and off.
    func sources() async throws -> Sources? {
        do {
            return try await get("/api/settings/sources", as: Sources.self)
        } catch APIError.http(404, _) {
            return nil
        }
    }

    func setSource(_ name: String, on: Bool) async throws -> Sources {
        try await send("/api/settings/sources", "PUT", ["sources": [name: on]], as: Sources.self)
    }

    struct UpdateStatus: Decodable {
        let version: String
        let latest: String
        let releaseURL: String
        let available: Bool
        let canUpdate: Bool
        let auto: Bool
        let updating: Bool
        let manual: String
        enum CodingKeys: String, CodingKey {
            case version, latest, available, auto, updating, manual
            case releaseURL = "release_url", canUpdate = "can_update"
        }
    }

    /// nil: this server can't tell (older, or the private one).
    func updateStatus(fresh: Bool = false) async throws -> UpdateStatus? {
        do {
            return try await get("/api/admin/update" + (fresh ? "?fresh=1" : ""), as: UpdateStatus.self, timeout: 90)
        } catch APIError.http(404, _) {
            return nil
        }
    }

    /// The server pulls the new release and restarts: back in a minute or two.
    func startUpdate() async throws {
        try await request("/api/admin/update", method: "POST", timeout: 20)
    }

    struct NewSoulseekAccount: Decodable { let username: String; let password: String }

    /// A new Soulseek account for this server, logged in and saved; the
    /// password comes back only this once.
    func soulseekNewAccount() async throws -> NewSoulseekAccount {
        try await send("/api/settings/soulseek/new", "POST", as: NewSoulseekAccount.self, timeout: 60)
    }
}
