package app.grail.android.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.QueueMusic
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.grail.android.GrailApp
import app.grail.android.core.Track
import app.grail.android.core.tr
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import java.time.LocalDate
import java.time.YearMonth
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle
import java.util.Locale

// My listening, by the numbers (as ios/Grail/UI/StatsView.swift).

@Serializable
data class StatRow(
    val artist: String? = null, val genre: String? = null, val country: String? = null, val decade: Int? = null,
    val theme: String? = null,
    val plays: Int = 0, @SerialName("track_id") val trackId: Int? = null,
)

@Serializable
data class StatTrack(val id: Int, val plays: Int = 0)

@Serializable
data class StatPoint(val at: String, val minutes: Int = 0)

@Serializable
data class ListeningStats(
    val period: String = "month", val plays: Int = 0, val skips: Int = 0, val finished: Int = 0,
    val hours: Double = 0.0, val how: Map<String, Int> = emptyMap(), val clock: List<Int> = emptyList(),
    val timeline: List<StatPoint> = emptyList(), val tracks: List<StatTrack> = emptyList(),
    val artists: List<StatRow> = emptyList(), val genres: List<StatRow> = emptyList(),
    val themes: List<StatRow> = emptyList(),
    val decades: List<StatRow> = emptyList(), val countries: List<StatRow> = emptyList(),
)

/** One bar of the timeline, opened: what was heard that day (month, year). */
@Serializable
data class StatsSpan(val at: String = "", val minutes: Int = 0, val plays: List<SpanPlay> = emptyList())

@Serializable
data class SpanPlay(val id: Int, val at: Double = 0.0, val plays: Int = 1)

suspend fun loadSpan(at: String): StatsSpan {
    val tz = ZonedDateTime.now().offset.totalSeconds / 60
    return GrailApp.graph.api.get("/api/stats/span?at=$at&tz=$tz", StatsSpan.serializer(), 30)
}

/** The tracks behind one stats row (genre, theme, decade, country). */
suspend fun loadHeard(kind: String, value: String, period: String): StatsSpan {
    val q = "kind=${android.net.Uri.encode(kind)}&value=${android.net.Uri.encode(value)}&period=${android.net.Uri.encode(period)}"
    return GrailApp.graph.api.get("/api/stats/tracks?$q", StatsSpan.serializer(), 30)
}

private const val FIRST_OF_A_DAY = 5

suspend fun loadStats(period: String): ListeningStats {
    val tz = ZonedDateTime.now().offset.totalSeconds / 60
    return GrailApp.graph.api.get("/api/stats?period=$period&tz=$tz", ListeningStats.serializer(), 30)
}

private val statColors = listOf(
    Grail.Pink, Grail.Yellow, Color(0xFF7FB8C9), Color(0xFFF2A65A), Color(0xFF9AA9C4), Grail.Window,
)

/** The tracks behind a day ("day", "2026-12-28") or a stats row, as a playlist. */
@Composable
fun HeardScreen(kind: String, value: String, period: String, title: String, nav: Nav, padding: PaddingValues,
                onAddToPlaylist: (Track) -> Unit) {
    val g = GrailApp.graph
    val player by g.player.state.collectAsState()
    var span by remember { mutableStateOf<StatsSpan?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(kind, value, period) {
        runCatching { if (kind == "day") loadSpan(value) else loadHeard(kind, value, period) }
            .onSuccess { span = it }.onFailure { error = it.message ?: tr("Connect to the server to see them.") }
    }
    val actions = nav.actions(onAddToPlaylist)
    LazyColumn(Modifier.fillMaxSize(), contentPadding = padding) {
        val sp = span
        val rows = sp?.plays.orEmpty().mapNotNull { p -> g.library.track(p.id)?.let { it to p } }
        item { PageSection(title, sp?.let { tr("{0} tracks · {1} min", rows.size, it.minutes) }) }
        if (sp == null && error == null) item { LinearProgressIndicator(Modifier.fillMaxWidth().padding(16.dp)) }
        error?.let { item { Empty(tr("Statistics need the server"), it) } }
        if (rows.isEmpty()) return@LazyColumn
        val tracks = rows.map { it.first }
        item { PlayButtons(tracks) }
        itemsIndexed(rows, key = { i, r -> "h$i|${r.first.id}" }) { i, (t, p) ->
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.weight(1f)) { TrackRow(t, player.current?.id == t.id, actions) { g.player.play(tracks, i) } }
                val note = if (kind == "day")
                    java.time.Instant.ofEpochMilli((p.at * 1000).toLong()).atZone(java.time.ZoneId.systemDefault())
                        .toLocalTime().format(DateTimeFormatter.ofLocalizedTime(FormatStyle.SHORT))
                else "×${p.plays}"
                Text(note, fontFamily = Grail.Hand, fontSize = 18.sp, color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(end = 16.dp))
            }
        }
    }
}

/** An ink-outlined card with a hard shadow, like the mood cards. */
@Composable
private fun StatCard(fill: Color = Grail.Window, modifier: Modifier = Modifier, content: @Composable () -> Unit) {
    val shape = RoundedCornerShape(14.dp)
    Column(
        modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 6.dp)
            .inkShadow(14.dp, Grail.Ink, 3.dp)
            .background(fill, shape)
            .border(2.dp, Grail.Ink, shape)
            .padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        androidx.compose.runtime.CompositionLocalProvider(
            androidx.compose.material3.LocalContentColor provides Grail.Ink,
        ) { content() }
    }
}

/** Bars standing on a line: the [highlight] one (by default the last, now) in pink.
 *  With [onPick], a tap on a bar (anywhere in its column) picks it. */
@Composable
private fun Bars(values: List<Int>, highlight: Int = values.size - 1, height: Int = 90, onPick: ((Int) -> Unit)? = null) {
    val top = (values.maxOrNull() ?: 0).coerceAtLeast(1)
    Row(
        Modifier.fillMaxWidth().height(height.dp),
        horizontalArrangement = Arrangement.spacedBy(if (values.size > 20) 2.dp else 4.dp),
        verticalAlignment = Alignment.Bottom,
    ) {
        values.forEachIndexed { i, v ->
            val h = (height * v.toFloat() / top).coerceAtLeast(if (v > 0) 4f else 1f)
            Box(
                Modifier.weight(1f).fillMaxHeight()
                    .then(if (onPick != null) Modifier.clickable { onPick(i) } else Modifier),
                contentAlignment = Alignment.BottomCenter,
            ) {
                Box(
                    Modifier.fillMaxWidth().height(h.dp)
                        .background(if (i == highlight) Grail.Pink else Grail.Ink, RoundedCornerShape(3.dp)),
                )
            }
        }
    }
}

@Composable
private fun Small(text: String) =
    Text(text, style = MaterialTheme.typography.bodySmall, color = Grail.Ink.copy(alpha = 0.7f))

/** Bars as long as their share of the biggest; a tap opens its tracks. */
@Composable
private fun Shares(rows: List<Triple<String, Int, String>>, open: ((key: String, name: String) -> Unit)? = null) {
    val top = (rows.firstOrNull()?.second ?: 1).coerceAtLeast(1)
    rows.forEachIndexed { i, (name, plays, key) ->
        Column(Modifier.clickable(enabled = open != null) { open?.invoke(key, name) },
            verticalArrangement = Arrangement.spacedBy(3.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(name, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                Text("$plays", fontFamily = Grail.Hand, fontSize = 17.sp)
                if (open != null) Text("  ›", fontWeight = FontWeight.Bold, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Box(
                Modifier.fillMaxWidth(plays.toFloat() / top).height(12.dp)
                    .background(statColors[i % statColors.size], CircleShape)
                    .border(1.5.dp, Grail.Ink, CircleShape),
            )
        }
    }
}

/** What the lyrics are about (lyrics_sense.py THEMES), in words. */
fun themeName(id: String): String = when (id) {
    "love" -> tr("Romance")
    "heartbreak" -> tr("Heartbreak")
    "party" -> tr("Party")
    "sadness" -> tr("Sadness")
    "war" -> tr("War")
    "money" -> tr("Money and success")
    "road" -> tr("The road")
    "nostalgia" -> tr("Memories")
    "loneliness" -> tr("Loneliness")
    "freedom" -> tr("Freedom")
    "faith" -> tr("Faith")
    "night" -> tr("Night and the city")
    "self" -> tr("Finding yourself")
    "death" -> tr("Loss and death")
    "desire" -> tr("Desire")
    "nature" -> tr("Nature")
    else -> id
}

private fun flag(code: String): String =
    if (code.length != 2) "" else code.uppercase().map { String(Character.toChars(127397 + it.code)) }.joinToString("")

/** "2026-12-28" → "28 Dec", "2026-12" → "Dec 2026", "2026" stays. */
private fun label(at: String): String = runCatching {
    when (at.length) {
        10 -> LocalDate.parse(at).format(DateTimeFormatter.ofPattern("d MMM", Locale.getDefault()))
        7 -> YearMonth.parse(at).format(DateTimeFormatter.ofPattern("LLL yyyy", Locale.getDefault()))
        else -> at
    }
}.getOrDefault(at)

@Composable
fun StatsScreen(nav: Nav, padding: PaddingValues) {
    val g = GrailApp.graph
    val player by g.player.state.collectAsState()
    var period by rememberSaveable { mutableStateOf("month") }
    var stats by remember { mutableStateOf<ListeningStats?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var picked by remember { mutableStateOf<String?>(null) }
    var span by remember { mutableStateOf<StatsSpan?>(null) }
    LaunchedEffect(picked) {
        span = null
        picked?.let { at -> runCatching { loadSpan(at) }.onSuccess { span = it } }
    }
    LaunchedEffect(period) {
        stats = null; error = null; picked = null
        runCatching { loadStats(period) }.onSuccess { stats = it }
            .onFailure { error = it.message ?: tr("Connect to the server to see them.") }
    }
    var adding by remember { mutableStateOf<Track?>(null) }
    val actions = nav.actions({ adding = it })
    val periods = listOf("week" to tr("Week"), "month" to tr("Month"), "year" to tr("Year"), "all" to tr("All time"))

    LazyColumn(Modifier.fillMaxSize(), contentPadding = padding) {
        item { PageSection(tr("My listening")) }
        item {
            Row(Modifier.padding(horizontal = 16.dp, vertical = 4.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                periods.forEach { (id, name) -> GrailChip(name, { period = id }, active = period == id) }
            }
        }
        val s = stats
        if (s == null && error == null) item { LinearProgressIndicator(Modifier.fillMaxWidth().padding(16.dp)) }
        error?.let { item { Empty(tr("Statistics need the server"), it) } }
        if (s != null && s.plays == 0) {
            item { Empty(tr("Nothing heard yet"), tr("Play some music: what you listen to on any device shows up here.")) }
        }
        if (s == null || s.plays == 0) return@LazyColumn

        item {
            StatCard(Grail.Yellow) {
                Row(verticalAlignment = Alignment.Bottom, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(if (s.hours < 10) "%.1f".format(s.hours) else "%.0f".format(s.hours), fontFamily = Grail.Hand, fontSize = 56.sp)
                    Text(tr("hours of music"), fontFamily = Grail.Hand, fontSize = 22.sp, modifier = Modifier.padding(bottom = 10.dp))
                }
                Row(horizontalArrangement = Arrangement.spacedBy(18.dp)) {
                    listOf(
                        s.plays to tr("plays"),
                        Math.round(s.finished * 100.0 / s.plays.coerceAtLeast(1)).toInt() to tr("% to the end"),
                        s.skips to tr("skipped"),
                    ).forEach { (n, what) ->
                        Column { Text("$n", fontFamily = Grail.Hand, fontSize = 26.sp); Small(what) }
                    }
                }
            }
        }

        if (s.timeline.size > 1) {
            item {
                PageSection(
                    when (s.period) { "year" -> tr("By month"); "all" -> tr("By year"); else -> tr("By day") },
                    tr("Tap a bar to see what you heard"),
                )
            }
            item {
                StatCard {
                    val sel = s.timeline.indexOfFirst { it.at == picked }
                    Bars(s.timeline.map { it.minutes }, if (sel >= 0) sel else s.timeline.size - 1) { i ->
                        val at = s.timeline[i].at
                        picked = if (picked == at) null else at
                    }
                    Row {
                        Small(label(s.timeline.first().at)); Spacer(Modifier.weight(1f))
                        picked?.let {
                            Text(label(it), style = MaterialTheme.typography.bodySmall, fontWeight = FontWeight.SemiBold)
                            Spacer(Modifier.weight(1f))
                        }
                        Small(label(s.timeline.last().at))
                    }
                }
            }
            picked?.let { at ->
                val sp = span
                if (sp == null || sp.at != at) {
                    item { LinearProgressIndicator(Modifier.fillMaxWidth().padding(16.dp)) }
                } else {
                    val rows = sp.plays.mapNotNull { p -> g.library.track(p.id)?.let { it to p } }
                    item {
                        Row(Modifier.padding(horizontal = 16.dp, vertical = 6.dp), verticalAlignment = Alignment.Bottom) {
                            Text(label(at), fontFamily = Grail.Hand, fontSize = 24.sp, color = LocalGrail.current.text)
                            Spacer(Modifier.weight(1f))
                            Text(tr("{0} min", sp.minutes), fontFamily = Grail.Hand, fontSize = 20.sp,
                                color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    }
                    if (rows.isEmpty()) item { Box(Modifier.padding(horizontal = 16.dp)) { Small(tr("Nothing heard then")) } }
                    itemsIndexed(rows.take(FIRST_OF_A_DAY), key = { i, r -> "s$i|${r.first.id}" }) { i, (t, p) ->
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Box(Modifier.weight(1f)) {
                                TrackRow(t, player.current?.id == t.id, actions) { g.player.play(rows.map { it.first }, i) }
                            }
                            val note = if (at.length == 10)
                                java.time.Instant.ofEpochMilli((p.at * 1000).toLong()).atZone(java.time.ZoneId.systemDefault())
                                    .toLocalTime().format(DateTimeFormatter.ofLocalizedTime(FormatStyle.SHORT))
                            else "×${p.plays}"
                            Text(note, fontFamily = Grail.Hand, fontSize = 18.sp, color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.padding(end = 16.dp))
                        }
                    }
                    if (rows.isNotEmpty()) item {
                        GrailButton(
                            if (rows.size > FIRST_OF_A_DAY) tr("All {0} as a playlist", rows.size) else tr("Open as a playlist"),
                            { nav.heard("day", at, s.period, label(at)) },
                            Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 6.dp),
                            icon = Icons.AutoMirrored.Filled.QueueMusic,
                        )
                    }
                }
            }
        }

        if (s.clock.size == 24 && s.clock.any { it > 0 }) {
            val peak = s.clock.indexOf(s.clock.max())
            item { PageSection(tr("When you listen"), tr("Most often around {0}:00", peak)) }
            item {
                StatCard {
                    Bars(s.clock, peak, 70)
                    Row { listOf("0", "6", "12", "18", "24").forEachIndexed { i, h -> Small(h); if (i < 4) Spacer(Modifier.weight(1f)) } }
                }
            }
        }

        val artists = s.artists.filter { it.artist != null }.take(5)
        if (artists.isNotEmpty()) {
            item { PageSection(tr("Artists")) }
            itemsIndexed(artists, key = { i, _ -> "a$i" }) { i, a ->
                val cover = a.trackId?.let { g.library.track(it) }?.let { g.api.coverUrl(it) }
                Row(
                    Modifier.fillMaxWidth().clickable { nav.artist(a.artist!!) }.padding(horizontal = 16.dp, vertical = 6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    Text("${i + 1}", fontFamily = Grail.Hand, fontSize = 28.sp, color = LocalGrail.current.text, modifier = Modifier.width(26.dp))
                    Cover(cover, 52.dp, corner = 26.dp)
                    Column(Modifier.weight(1f)) {
                        Text(a.artist!!, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis, color = LocalGrail.current.text)
                        Text(tr("{0} plays", a.plays), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
        }

        val top = s.tracks.mapNotNull { t -> g.library.track(t.id)?.let { it to t.plays } }
        if (top.isNotEmpty()) {
            item { PageSection(tr("Tracks")) }
            itemsIndexed(top, key = { i, t -> "t$i|${t.first.id}" }) { i, (t, plays) ->
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Box(Modifier.weight(1f)) { TrackRow(t, player.current?.id == t.id, actions) { g.player.play(top.map { it.first }, i) } }
                    Text("×$plays", fontFamily = Grail.Hand, fontSize = 18.sp, color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(end = 16.dp))
                }
            }
        }

        val how = listOf("picked" to tr("You picked it"), "queued" to tr("You queued it"), "auto" to tr("Next in line"), "radio" to tr("Radio"))
            .mapNotNull { (id, name) -> s.how[id]?.takeIf { it > 0 }?.let { name to it } }
        if (how.isNotEmpty()) {
            val total = how.sumOf { it.second }
            item { PageSection(tr("How it came on")) }
            item {
                StatCard {
                    Row(Modifier.fillMaxWidth().height(22.dp).background(Grail.Window, CircleShape).border(1.5.dp, Grail.Ink, CircleShape)
                        .padding(1.5.dp)) {
                        how.forEachIndexed { i, (_, n) ->
                            Box(Modifier.weight(n.toFloat()).height(19.dp).background(statColors[i],
                                when {
                                    how.size == 1 -> CircleShape
                                    i == 0 -> RoundedCornerShape(topStartPercent = 50, bottomStartPercent = 50)
                                    i == how.size - 1 -> RoundedCornerShape(topEndPercent = 50, bottomEndPercent = 50)
                                    else -> RoundedCornerShape(0.dp)
                                }))
                        }
                    }
                    how.forEachIndexed { i, (name, n) ->
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Box(Modifier.size(12.dp).background(statColors[i], CircleShape).border(1.dp, Grail.Ink, CircleShape))
                            Text(name, Modifier.weight(1f))
                            Text("${Math.round(n * 100.0 / total)}%", fontFamily = Grail.Hand, fontSize = 18.sp)
                        }
                    }
                }
            }
        }

        fun opener(kind: String) = { key: String, name: String -> nav.heard(kind, key, s.period, name) }
        val genres = s.genres.mapNotNull { r -> r.genre?.let { Triple(it, r.plays, it) } }.take(6)
        if (genres.isNotEmpty()) {
            item { PageSection(tr("Genres")) }
            item { StatCard { Shares(genres, opener("genre")) } }
        }
        val themes = s.themes.mapNotNull { r -> r.theme?.let { Triple(themeName(it), r.plays, it) } }.take(6)
        if (themes.isNotEmpty()) {
            item { PageSection(tr("What the songs are about"), tr("From the lyrics")) }
            item { StatCard { Shares(themes, opener("theme")) } }
        }
        val decades = s.decades.mapNotNull { r -> r.decade?.let { Triple(tr("{0}s", it), r.plays, "$it") } }.take(6)
        if (decades.isNotEmpty()) {
            item { PageSection(tr("Decades")) }
            item { StatCard { Shares(decades, opener("decade")) } }
        }
        val countries = s.countries.mapNotNull { r ->
            r.country?.let { Triple("${flag(it)} ${Locale("", it).getDisplayCountry().ifBlank { it }}", r.plays, it) }
        }.take(6)
        if (countries.isNotEmpty()) {
            item { PageSection(tr("Countries")) }
            item { StatCard { Shares(countries, opener("country")) } }
        }
        item { Spacer(Modifier.height(20.dp)) }
    }
    adding?.let { AddToPlaylistDialog(it) { adding = null } }
}

/** On Discover: this month in one line, the way into My listening. */
@Composable
fun StatsTeaser(open: () -> Unit) {
    var stats by remember { mutableStateOf<ListeningStats?>(null) }
    LaunchedEffect(Unit) { stats = runCatching { loadStats("month") }.getOrNull() }
    val s = stats ?: return
    StatCard(Grail.Yellow, Modifier.clickable(onClick = open)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(
                    if (s.plays > 0) tr("{0} h this month", if (s.hours < 10) "%.1f".format(s.hours) else "%.0f".format(s.hours))
                    else tr("My listening"),
                    fontFamily = Grail.Hand, fontSize = 26.sp,
                )
                s.artists.firstOrNull()?.artist?.let { Text(tr("Most of all: {0}", it), maxLines = 1, overflow = TextOverflow.Ellipsis) }
            }
            Box(Modifier.width(90.dp)) { Bars(s.timeline.takeLast(14).map { it.minutes }, height = 40) }
        }
    }
}
