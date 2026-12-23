import Foundation
import SwiftUI

/// Grail's words in the language picked in Settings, from the same files the
/// server and the other apps use (server/locales, see server/i18n.py): the
/// English text is the key. L("Text") gives it in that language;
/// L("{0} tracks", n) puts n in and picks the form that fits the number.
/// A new language is one file in server/locales and one line in its
/// languages.json: nothing here changes.
final class I18n: ObservableObject {
    static let shared = I18n()
    /// The choice in Settings: "" follows the phone's language.
    static let settingKey = "grail.language"

    struct Language: Identifiable, Hashable { let code: String; let name: String; var id: String { code } }

    let languages: [Language]
    @Published private(set) var lang: String
    private var words: [String: Any] = [:]
    private let lock = NSLock()

    private init() {
        var list: [Language] = []
        if let url = Self.file("languages"), let data = try? Data(contentsOf: url),
           let raw = try? JSONSerialization.jsonObject(with: data) as? [[String: String]] {
            list = raw.compactMap { d in d["code"].map { Language(code: $0, name: d["name"] ?? $0) } }
        }
        if list.isEmpty { list = [Language(code: "en", name: "English")] }
        languages = list
        let code = Self.resolve(UserDefaults.standard.string(forKey: Self.settingKey) ?? "", among: list)
        lang = code
        words = Self.load(code)
    }

    /// What Settings shows as picked ("" = as the phone is set).
    var choice: String {
        get { UserDefaults.standard.string(forKey: Self.settingKey) ?? "" }
        set {
            UserDefaults.standard.set(newValue, forKey: Self.settingKey)
            let code = Self.resolve(newValue, among: languages)
            let loaded = Self.load(code)
            lock.lock(); words = loaded; lock.unlock()
            lang = code
        }
    }

    private static func file(_ name: String) -> URL? {
        Bundle.main.url(forResource: name, withExtension: "json", subdirectory: "locales")
            ?? Bundle.main.url(forResource: name, withExtension: "json")
    }

    private static func resolve(_ choice: String, among list: [Language]) -> String {
        let have = Set(list.map(\.code))
        if !choice.isEmpty, have.contains(choice) { return choice }
        for pref in Locale.preferredLanguages {
            let code = String(pref.prefix { $0 != "-" && $0 != "_" }).lowercased()
            if have.contains(code) { return code }
        }
        return "en"
    }

    private static func load(_ code: String) -> [String: Any] {
        guard let url = file(code), let data = try? Data(contentsOf: url),
              let dict = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return [:] }
        return dict
    }

    private func form(_ n: Int) -> String {
        let n = abs(n)
        if ["uk", "ru", "be"].contains(lang) {
            if n % 10 == 1 && n % 100 != 11 { return "one" }
            if (2...4).contains(n % 10) && !(12...14).contains(n % 100) { return "few" }
            return "many"
        }
        return n == 1 ? "one" : "other"
    }

    func translate(_ key: String, _ args: [Any]) -> String {
        lock.lock(); let value = words[key]; lock.unlock()
        var text = key
        if let s = value as? String, !s.isEmpty {
            text = s
        } else if let forms = value as? [String: String] {
            let first = args.lazy.compactMap { a -> Int? in
                if let i = a as? Int { return i }
                if let d = a as? Double { return Int(d) }
                if let s = a as? String { return Int(s) }
                return nil
            }.first
            let f = first.map(form) ?? "other"
            text = forms[f] ?? forms["other"] ?? forms["many"] ?? key
        }
        guard !args.isEmpty else { return text }
        for (i, a) in args.enumerated() {
            text = text.replacingOccurrences(of: "{\(i)}", with: "\(a)")
        }
        return text
    }
}

/// The text in the language picked in Settings (see I18n).
func L(_ key: String, _ args: Any...) -> String {
    I18n.shared.translate(key, args)
}
