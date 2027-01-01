import SwiftUI

// MARK: My listening, by the numbers

struct ListeningStats: Decodable {
    struct Count: Decodable, Hashable {
        let name: String
        let plays: Int
        let trackID: Int?
        /// What the server calls it, to open its tracks (/api/stats/tracks).
        var key: String = ""
    }
    struct TopTrack: Decodable, Hashable { let id: Int; let plays: Int }
    struct Point: Decodable, Hashable { let at: String; let minutes: Int }

    let period: String
    let plays: Int
    let skips: Int
    let finished: Int
    let hours: Double
    let how: [String: Int]
    let clock: [Int]
    let timeline: [Point]
    let tracks: [TopTrack]
    let artists: [Count]
    let genres: [Count]
    let themes: [Count]
    let decades: [Count]
    let countries: [Count]

    private enum Keys: String, CodingKey {
        case period, plays, skips, finished, hours, how, clock, timeline, tracks, artists, genres, themes, decades, countries
    }
    private struct Row: Decodable {
        let artist: String?, genre: String?, country: String?, theme: String?
        let decade: Int?
        let plays: Int
        let track_id: Int?
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: Keys.self)
        period = try c.decode(String.self, forKey: .period)
        plays = try c.decode(Int.self, forKey: .plays)
        skips = try c.decode(Int.self, forKey: .skips)
        finished = try c.decode(Int.self, forKey: .finished)
        hours = try c.decode(Double.self, forKey: .hours)
        how = (try? c.decode([String: Int].self, forKey: .how)) ?? [:]
        clock = (try? c.decode([Int].self, forKey: .clock)) ?? []
        timeline = (try? c.decode([Point].self, forKey: .timeline)) ?? []
        tracks = (try? c.decode([TopTrack].self, forKey: .tracks)) ?? []
        func counts(_ key: Keys, _ name: (Row) -> String?) -> [Count] {
            ((try? c.decode([Row].self, forKey: key)) ?? []).compactMap { r in
                let raw = r.artist ?? r.genre ?? r.country ?? r.theme ?? r.decade.map(String.init) ?? ""
                return name(r).map { Count(name: $0, plays: r.plays, trackID: r.track_id, key: raw) }
            }
        }
        artists = counts(.artists) { $0.artist }
        genres = counts(.genres) { $0.genre }
        themes = counts(.themes) { $0.theme.map(themeName) }
        decades = counts(.decades) { $0.decade.map { L("{0}s", $0) } }
        countries = counts(.countries) { $0.country }
    }
}

/// One bar of the timeline, opened: what was heard that day (month, year).
struct StatsSpan: Decodable {
    struct Play: Decodable, Hashable { let id: Int; let at: Double; let plays: Int }
    var at: String = ""
    let minutes: Int
    let plays: [Play]
}

/// What the lyrics are about (lyrics_sense.py THEMES), in words.
func themeName(_ id: String) -> String {
    switch id {
    case "love": L("Romance")
    case "heartbreak": L("Heartbreak")
    case "party": L("Party")
    case "sadness": L("Sadness")
    case "war": L("War")
    case "money": L("Money and success")
    case "road": L("The road")
    case "nostalgia": L("Memories")
    case "loneliness": L("Loneliness")
    case "freedom": L("Freedom")
    case "faith": L("Faith")
    case "night": L("Night and the city")
    case "self": L("Finding yourself")
    case "death": L("Loss and death")
    case "desire": L("Desire")
    case "nature": L("Nature")
    default: id
    }
}

/// What a page of heard tracks shows: one day ("day", "2026-12-28") or one
/// stats row ("genre", "Rock"; "theme", "love"; "decade", "1990"…).
struct HeardQuery: Hashable {
    let kind: String
    let value: String
    let period: String
    let title: String
}

extension APIClient {
    func statsTracks(_ q: HeardQuery) async throws -> StatsSpan {
        var c = URLComponents()
        c.queryItems = [.init(name: "kind", value: q.kind), .init(name: "value", value: q.value),
                        .init(name: "period", value: q.period)]
        return try await get("/api/stats/tracks?\(c.percentEncodedQuery ?? "")", as: StatsSpan.self, timeout: 30)
    }

    func statsSpan(_ at: String) async throws -> StatsSpan {
        let tz = TimeZone.current.secondsFromGMT() / 60
        return try await get("/api/stats/span?at=\(at)&tz=\(tz)", as: StatsSpan.self, timeout: 30)
    }

    func stats(_ period: String) async throws -> ListeningStats {
        let tz = TimeZone.current.secondsFromGMT() / 60
        return try await get("/api/stats?period=\(period)&tz=\(tz)", as: ListeningStats.self, timeout: 30)
    }
}

/// The colours of the shelves, for bars that need telling apart.
private let statColors: [Color] = [
    .grailPink, .grailYellow, Color(red: 0.50, green: 0.72, blue: 0.79),
    Color(red: 0.95, green: 0.65, blue: 0.35), Color(red: 0.60, green: 0.66, blue: 0.77), .grailWindow,
]

/// An ink-outlined card with a hard shadow, like the mood cards.
private struct StatCard<Content: View>: View {
    var fill: Color = .grailWindow
    @ViewBuilder let content: () -> Content

    var body: some View {
        VStack(alignment: .leading, spacing: 10, content: content)
            .foregroundStyle(Color.grailInk)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(14)
            .background(
                ZStack {
                    RoundedRectangle(cornerRadius: 14).fill(Color.grailInk).offset(x: 3, y: 3)
                    RoundedRectangle(cornerRadius: 14).fill(fill)
                    RoundedRectangle(cornerRadius: 14).stroke(Color.grailInk, lineWidth: 2)
                }
            )
            .padding(.trailing, 3)
            .listRowSeparator(.hidden)
            .listRowBackground(Color.clear)
    }
}

/// Bars standing on a line: the last one (now) in pink. With onPick, a tap
/// on a bar (anywhere in its column) picks it.
private struct Bars: View {
    let values: [Int]
    var highlight: Int? = nil
    var height: CGFloat = 90
    var onPick: ((Int) -> Void)? = nil

    var body: some View {
        let top = max(values.max() ?? 0, 1)
        HStack(alignment: .bottom, spacing: values.count > 20 ? 2 : 4) {
            ForEach(Array(values.enumerated()), id: \.offset) { i, v in
                RoundedRectangle(cornerRadius: 3)
                    .fill(i == (highlight ?? values.count - 1) ? Color.grailPink : Color.grailInk)
                    .frame(height: max(v > 0 ? 4 : 1, height * CGFloat(v) / CGFloat(top)))
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottom)
                    .contentShape(Rectangle())
                    .onTapGesture { onPick?(i) }
            }
        }
        .frame(height: height, alignment: .bottom)
    }
}

struct StatsView: View {
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var router: Router
    @EnvironmentObject private var connectivity: Connectivity
    @Environment(\.dismiss) private var dismiss
    @AppStorage("stats.period") private var period = "month"
    @State private var stats: ListeningStats?
    @State private var failed = false
    @State private var picked: String?
    @State private var span: StatsSpan?

    private static let periods = [("week", L("Week")), ("month", L("Month")), ("year", L("Year")), ("all", L("All time"))]

    var body: some View {
        List {
            Group {
                periodPicker
                if let s = stats, s.plays > 0 {
                    content(s)
                } else if stats != nil {
                    Note(title: L("Nothing heard yet"),
                         text: L("Play some music: what you listen to on any device shows up here."))
                } else if failed || !connectivity.isOnline {
                    Note(title: L("Statistics need the server"), text: L("Connect to the server to see them."))
                } else {
                    HStack { Spacer(); ProgressView(); Spacer() }.padding(.vertical, 40).listRowSeparator(.hidden)
                }
            }
            .listRowBackground(Color.clear)
        }
        .listStyle(.plain)
        .grailHeader(L("My listening"), leading: {
            Button { dismiss() } label: { Image(systemName: "chevron.left").grailChip() }
                .buttonStyle(.plain)
                .accessibilityLabel(L("Back"))
        }, trailing: { EmptyView() })
        .task(id: "\(period)\(connectivity.isOnline)") { picked = nil; span = nil; await load() }
        .task(id: picked) {
            span = nil
            guard let at = picked else { return }
            span = try? await APIClient.shared.statsSpan(at)
        }
        .refreshable { await load() }
        .withMiniPlayer()
    }

    private func load() async {
        guard connectivity.isOnline else { return }
        do { stats = try await APIClient.shared.stats(period); failed = false } catch { failed = true }
    }

    private var periodPicker: some View {
        HStack(spacing: 8) {
            ForEach(Self.periods, id: \.0) { id, name in
                Button { period = id } label: { Text(name).grailChip(active: period == id) }
                    .buttonStyle(.plain)
            }
            Spacer(minLength: 0)
        }
        .padding(.vertical, 4)
        .listRowSeparator(.hidden)
    }

    @ViewBuilder private func content(_ s: ListeningStats) -> some View {
        // The big number.
        StatCard(fill: .grailYellow) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(s.hours.formatted(.number.precision(.fractionLength(s.hours < 10 ? 1 : 0))))
                    .font(.grailHand(56))
                Text(L("hours of music")).font(.grailHand(22))
            }
            HStack(spacing: 14) {
                figure(s.plays, L("plays"))
                figure(Int((Double(s.finished) / Double(max(s.plays, 1)) * 100).rounded()), L("% to the end"))
                figure(s.skips, L("skipped"))
            }
        }

        if s.timeline.count > 1 {
            PageSection(title: s.period == "year" ? L("By month") : s.period == "all" ? L("By year") : L("By day"),
                        subtitle: L("Tap a bar to see what you heard")) {
                StatCard {
                    let sel = picked.flatMap { p in s.timeline.firstIndex { $0.at == p } }
                    Bars(values: s.timeline.map(\.minutes), highlight: sel) { i in
                        let at = s.timeline[i].at
                        withAnimation(.easeOut(duration: 0.2)) { picked = picked == at ? nil : at }
                    }
                    HStack {
                        Text(label(s.timeline.first?.at ?? "", s.period))
                        Spacer()
                        if let p = picked {
                            Text(label(p, s.period)).foregroundStyle(Color.grailInk).fontWeight(.semibold)
                            Spacer()
                        }
                        Text(label(s.timeline.last?.at ?? "", s.period))
                    }
                    .font(.caption).foregroundStyle(.secondary)
                }
                if let p = picked { spanRows(p, s.period) }
            }
        }

        if s.clock.count == 24, s.clock.contains(where: { $0 > 0 }) {
            let peak = s.clock.firstIndex(of: s.clock.max() ?? 0) ?? 0
            PageSection(title: L("When you listen"), subtitle: L("Most often around {0}:00", peak)) {
                StatCard {
                    Bars(values: s.clock, highlight: peak, height: 70)
                    HStack {
                        ForEach(["0", "6", "12", "18", "24"], id: \.self) { h in
                            Text(h)
                            if h != "24" { Spacer() }
                        }
                    }
                    .font(.caption).foregroundStyle(.secondary)
                }
            }
        }

        if !s.artists.isEmpty {
            PageSection(title: L("Artists"), subtitle: nil) {
                ForEach(Array(s.artists.prefix(5).enumerated()), id: \.offset) { i, a in
                    Button { router.go(.libraryArtist(a.name)) } label: {
                        HStack(spacing: 12) {
                            Text("\(i + 1)").font(.grailHand(28)).frame(width: 26)
                            CoverView(track: a.trackID.flatMap { library.track($0) }, size: 52, corner: 26)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(a.name).font(.body.weight(.semibold)).lineLimit(1)
                                Text(L("{0} plays", a.plays)).font(.caption).foregroundStyle(.secondary)
                            }
                            Spacer(minLength: 0)
                        }
                        .foregroundStyle(Color.grailText)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .listRowSeparator(.hidden)
                }
            }
        }

        let top = s.tracks.compactMap { t in library.track(t.id).map { ($0, t.plays) } }
        if !top.isEmpty {
            PageSection(title: L("Tracks"), subtitle: nil) {
                ForEach(top, id: \.0.id) { track, plays in
                    HStack(spacing: 6) {
                        TrackRow(track: track)
                        Text("×\(plays)").font(.grailHand(18)).foregroundStyle(.secondary)
                    }
                    .contentShape(Rectangle())
                    .onTapGesture {
                        let playable = top.map(\.0).filter { player.canPlay($0) }
                        if let i = playable.firstIndex(of: track) { player.play(playable, startAt: i) }
                    }
                }
            }
        }

        let how = [("picked", L("You picked it")), ("queued", L("You queued it")), ("auto", L("Next in line")), ("radio", L("Radio"))]
            .compactMap { id, name in s.how[id].map { (name, $0) } }.filter { $0.1 > 0 }
        if !how.isEmpty {
            let total = how.map(\.1).reduce(0, +)
            PageSection(title: L("How it came on"), subtitle: nil) {
                StatCard {
                    GeometryReader { g in
                        HStack(spacing: 0) {
                            ForEach(Array(how.enumerated()), id: \.offset) { i, h in
                                statColors[i].frame(width: g.size.width * CGFloat(h.1) / CGFloat(total))
                            }
                        }
                    }
                    .frame(height: 22)
                    .clipShape(Capsule())
                    .overlay(Capsule().strokeBorder(Color.grailInk, lineWidth: 1.5))
                    ForEach(Array(how.enumerated()), id: \.offset) { i, h in
                        HStack(spacing: 8) {
                            Circle().fill(statColors[i]).overlay(Circle().stroke(Color.grailInk, lineWidth: 1))
                                .frame(width: 12, height: 12)
                            Text(h.0)
                            Spacer()
                            Text("\(Int((Double(h.1) / Double(total) * 100).rounded()))%").font(.grailHand(18))
                        }
                        .font(.callout)
                    }
                }
            }
        }

        if !s.genres.isEmpty {
            PageSection(title: L("Genres"), subtitle: nil) {
                StatCard { shares(Array(s.genres.prefix(6)), kind: "genre", period: s.period) }
            }
        }
        if !s.themes.isEmpty {
            PageSection(title: L("What the songs are about"), subtitle: L("From the lyrics")) {
                StatCard { shares(Array(s.themes.prefix(6)), kind: "theme", period: s.period) }
            }
        }
        if !s.decades.isEmpty {
            PageSection(title: L("Decades"), subtitle: nil) {
                StatCard { shares(Array(s.decades.prefix(6)), kind: "decade", period: s.period) }
            }
        }
        if !s.countries.isEmpty {
            PageSection(title: L("Countries"), subtitle: nil) {
                StatCard {
                    shares(Array(s.countries.prefix(6)).map {
                        .init(name: "\(flag($0.name)) \(Locale.current.localizedString(forRegionCode: $0.name) ?? $0.name)",
                              plays: $0.plays, trackID: nil, key: $0.key)
                    }, kind: "country", period: s.period)
                }
            }
        }
        Color.clear.frame(height: 20).listRowSeparator(.hidden)
    }

    /// The picked bar: what was heard then, a day's plays with their time,
    /// a month's or a year's tracks with how often.
    @ViewBuilder private func spanRows(_ at: String, _ period: String) -> some View {
        if let sp = span, sp.at == at {
            let rows = sp.plays.enumerated().compactMap { i, p in library.track(p.id).map { (i, $0, p) } }
            HStack {
                Text(label(at, period)).font(.grailHand(24))
                Spacer()
                Text(L("{0} min", sp.minutes)).font(.grailHand(20)).foregroundStyle(.secondary)
            }
            .foregroundStyle(Color.grailText)
            .padding(.top, 6)
            .listRowSeparator(.hidden)
            if rows.isEmpty {
                Text(L("Nothing heard then")).font(.callout).foregroundStyle(.secondary).listRowSeparator(.hidden)
            }
            ForEach(rows.prefix(Self.firstOfADay), id: \.0) { _, track, p in
                HStack(spacing: 6) {
                    TrackRow(track: track)
                    Text(at.count == 10 ? Date(timeIntervalSince1970: p.at).formatted(date: .omitted, time: .shortened)
                                        : "×\(p.plays)")
                        .font(.grailHand(18)).foregroundStyle(.secondary)
                }
                .contentShape(Rectangle())
                .onTapGesture {
                    let playable = rows.map(\.1).filter { player.canPlay($0) }
                    if let i = playable.firstIndex(of: track) { player.play(playable, startAt: i) }
                }
            }
            if !rows.isEmpty {
                Button {
                    router.go(.heard(HeardQuery(kind: "day", value: at, period: period, title: label(at, period))))
                } label: {
                    Label(rows.count > Self.firstOfADay ? L("All {0} as a playlist", rows.count) : L("Open as a playlist"),
                          systemImage: "music.note.list")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(GrailButtonStyle(prominent: false))
                .padding(.vertical, 4)
                .listRowSeparator(.hidden)
            }
        } else {
            HStack { Spacer(); ProgressView(); Spacer() }.padding(.vertical, 12).listRowSeparator(.hidden)
        }
    }

    private func figure(_ n: Int, _ what: String) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("\(n)").font(.grailHand(26))
            Text(what).font(.caption)
        }
    }

    private static let firstOfADay = 5

    /// Bars as long as their share of the biggest; a tap opens its tracks.
    private func shares(_ rows: [ListeningStats.Count], kind: String, period: String) -> some View {
        let top = max(rows.first?.plays ?? 1, 1)
        return VStack(alignment: .leading, spacing: 8) {
            ForEach(Array(rows.enumerated()), id: \.offset) { i, r in
                VStack(alignment: .leading, spacing: 3) {
                    HStack {
                        Text(r.name).font(.callout.weight(.semibold)).lineLimit(1)
                        Spacer()
                        Text("\(r.plays)").font(.grailHand(17))
                        Image(systemName: "chevron.right").font(.caption.weight(.bold)).foregroundStyle(.secondary)
                    }
                    GeometryReader { g in
                        Capsule().fill(statColors[i % statColors.count])
                            .overlay(Capsule().strokeBorder(Color.grailInk, lineWidth: 1.5))
                            .frame(width: max(14, g.size.width * CGFloat(r.plays) / CGFloat(top)))
                    }
                    .frame(height: 12)
                }
                .contentShape(Rectangle())
                .onTapGesture {
                    guard !r.key.isEmpty else { return }
                    router.go(.heard(HeardQuery(kind: kind, value: r.key, period: period, title: r.name)))
                }
            }
        }
    }

    private func flag(_ code: String) -> String {
        guard code.count == 2 else { return "" }
        return code.uppercased().unicodeScalars.compactMap { UnicodeScalar(127397 + $0.value) }
            .map(String.init).joined()
    }

    /// "2026-12-28" → "28 Dec", "2026-12" → "Dec 2026", "2026" stays.
    private func label(_ at: String, _ period: String) -> String {
        let f = DateFormatter()
        f.dateFormat = at.count == 10 ? "yyyy-MM-dd" : at.count == 7 ? "yyyy-MM" : "yyyy"
        guard let d = f.date(from: at) else { return at }
        return d.formatted(at.count == 10 ? .dateTime.day().month(.abbreviated)
                           : at.count == 7 ? .dateTime.month(.abbreviated).year() : .dateTime.year())
    }
}

/// The tracks behind a day or a stats row, as a playlist: play, shuffle,
/// and how often (or when) each was heard.
struct HeardTracksView: View {
    let query: HeardQuery
    @EnvironmentObject private var library: LibraryStore
    @EnvironmentObject private var player: LocalPlayer
    @Environment(\.dismiss) private var dismiss
    @State private var span: StatsSpan?
    @State private var failed = false

    var body: some View {
        let rows = (span?.plays ?? []).compactMap { p in library.track(p.id).map { ($0, p) } }
        let tracks = rows.map(\.0)
        let playable = tracks.filter { player.canPlay($0) }
        List {
            Group {
                if span == nil {
                    if failed {
                        Note(title: L("Statistics need the server"), text: L("Connect to the server to see them."))
                    } else {
                        HStack { Spacer(); ProgressView(); Spacer() }.padding(.vertical, 40)
                    }
                } else {
                    VStack(spacing: 10) {
                        TrackListCard(name: query.title, tracks: tracks).padding(.bottom, 8)
                        Text(L("{0} tracks · {1} min", tracks.count, span?.minutes ?? 0))
                            .font(.callout).foregroundStyle(.secondary)
                        HStack(spacing: 12) {
                            Button { player.play(playable, startAt: 0, whole: true) } label: {
                                Label(L("Play"), systemImage: "play.fill").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(GrailButtonStyle(prominent: true))
                            Button { player.playShuffled(tracks) } label: {
                                Label(L("Shuffle"), systemImage: "shuffle").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(GrailButtonStyle(prominent: false))
                        }
                        .disabled(playable.isEmpty)
                    }
                    .frame(maxWidth: .infinity)
                    ForEach(rows, id: \.1) { track, p in
                        HStack(spacing: 6) {
                            TrackRow(track: track)
                            Text(query.kind == "day"
                                 ? Date(timeIntervalSince1970: p.at).formatted(date: .omitted, time: .shortened)
                                 : "×\(p.plays)")
                                .font(.grailHand(18)).foregroundStyle(.secondary)
                        }
                        .contentShape(Rectangle())
                        .onTapGesture {
                            if let i = playable.firstIndex(of: track) { player.play(playable, startAt: i, whole: true) }
                        }
                    }
                }
            }
            .listRowBackground(Color.clear)
            .listRowSeparator(.hidden)
        }
        .listStyle(.plain)
        .grailHeader(query.title, leading: {
            Button { dismiss() } label: { Image(systemName: "chevron.left").grailChip() }
                .buttonStyle(.plain)
                .accessibilityLabel(L("Back"))
        }, trailing: { EmptyView() })
        .task {
            do {
                span = query.kind == "day" ? try await APIClient.shared.statsSpan(query.value)
                                           : try await APIClient.shared.statsTracks(query)
            } catch { failed = true }
        }
        .withMiniPlayer()
    }
}

/// On Discover: this month in one line, the way into My listening.
struct StatsTeaser: View {
    @EnvironmentObject private var connectivity: Connectivity
    @EnvironmentObject private var router: Router
    @State private var stats: ListeningStats?

    var body: some View {
        VStack(spacing: 0) {  // not Group: an empty Group is no view, and its .task never ran
            if let s = stats {
                Button { router.go(.stats) } label: {
                    StatCard(fill: .grailYellow) {
                        HStack(alignment: .center) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(s.plays > 0
                                     ? L("{0} h this month", s.hours.formatted(.number.precision(.fractionLength(0...1))))
                                     : L("My listening"))
                                    .font(.grailHand(26))
                                if let a = s.artists.first {
                                    Text(L("Most of all: {0}", a.name)).font(.callout).lineLimit(1)
                                }
                            }
                            Spacer()
                            Bars(values: Array(s.timeline.suffix(14).map(\.minutes)), height: 40).frame(width: 90)
                        }
                    }
                }
                .buttonStyle(.plain)
            }
        }
        .task(id: connectivity.isOnline) {
            guard connectivity.isOnline else { return }
            stats = try? await APIClient.shared.stats("month")
        }
    }
}
