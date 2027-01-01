package app.grail.android

import android.Manifest
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.QueueMusic
import androidx.compose.material.icons.filled.Album
import androidx.compose.material.icons.filled.Explore
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.MusicNote
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.unit.dp
import androidx.media3.common.util.UnstableApi
import androidx.navigation.NavGraph.Companion.findStartDestination
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import app.grail.android.core.Connectivity
import app.grail.android.core.Track
import app.grail.android.core.Updates
import app.grail.android.ui.AddToPlaylistDialog
import app.grail.android.ui.AdminScreen
import app.grail.android.ui.AlbumScreen
import app.grail.android.ui.StatsScreen
import app.grail.android.ui.HeardScreen
import app.grail.android.ui.AlbumsScreen
import app.grail.android.ui.ArtistScreen
import app.grail.android.ui.ArtistsScreen
import app.grail.android.ui.DiscoverScreen
import app.grail.android.ui.DownloadsScreen
import app.grail.android.ui.CatalogArtistScreen
import app.grail.android.ui.CatalogAlbumScreen
import app.grail.android.ui.JamInvitePrompt
import app.grail.android.ui.SimilarScreen
import app.grail.android.ui.TrackInfoSheet
import app.grail.android.ui.GrailChip
import app.grail.android.ui.RecorderDeck
import app.grail.android.ui.DeckKey
import app.grail.android.ui.grailPaper
import app.grail.android.ui.TrackCopyPicker
import app.grail.android.ui.AlbumCopyPicker
import app.grail.android.ui.Grail
import app.grail.android.ui.GrailTheme
import app.grail.android.ui.LocalGrail
import app.grail.android.ui.MiniPlayer
import app.grail.android.ui.Nav
import app.grail.android.ui.NowPlayingSheet
import app.grail.android.ui.PlaylistScreen
import app.grail.android.ui.PlaylistsScreen
import app.grail.android.ui.SettingsScreen
import app.grail.android.ui.TracksScreen
import app.grail.android.ui.WelcomeScreen
import app.grail.android.core.tr
import kotlinx.coroutines.launch

@UnstableApi
class MainActivity : ComponentActivity() {
    private val notifications = registerForActivityResult(ActivityResultContracts.RequestPermission()) { }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        val g = GrailApp.graph
        g.player.connect()
        // The player and saving show notifications; Android 13+ asks first.
        if (Build.VERSION.SDK_INT >= 33 && savedInstanceState == null &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) notifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        setContent {
            var theme by remember { mutableStateOf(g.settings.theme) }
            GrailTheme(theme) {
                Box(Modifier.fillMaxSize().background(LocalGrail.current.paper)) {
                    Root(theme) { theme = it; g.settings.theme = it }
                }
            }
        }
    }

    override fun onStart() {
        super.onStart()
        // Back in the app: what was added meanwhile shows up (not more than once a minute).
        GrailApp.graph.library.syncIfStale(60_000)
        GrailApp.graph.player.foreground = true
        GrailApp.graph.player.startPresence()
    }

    override fun onStop() {
        GrailApp.graph.player.foreground = false
        super.onStop()
    }
}

/** Pull down to fetch the library and playlists again (iOS .refreshable). */
@OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)
@Composable
private fun Refreshable(content: @Composable () -> Unit) {
    val g = GrailApp.graph
    val syncing by g.library.syncing.collectAsState()
    var pulled by remember { mutableStateOf(false) }
    androidx.compose.material3.pulltorefresh.PullToRefreshBox(
        isRefreshing = pulled && syncing,
        onRefresh = {
            pulled = true
            g.scope.launch {
                g.connectivity.check()
                runCatching { g.library.sync() }.onFailure { g.player.say(it.message ?: tr("Couldn't sync")) }
                runCatching { g.playlists.sync() }
                runCatching { g.discover.refreshQueue() }
                pulled = false
            }
        },
        modifier = Modifier.fillMaxSize(),
    ) { content() }
}

private data class Tab(val route: String, val label: String, val icon: ImageVector)

// A getter: the labels follow the language picked in Settings.
private val tabs: List<Tab> get() = listOf(
    Tab("discover", tr("Discover"), Icons.Filled.Explore),
    Tab("tracks", tr("Tracks"), Icons.Filled.MusicNote),
    Tab("playlists", tr("Playlists"), Icons.AutoMirrored.Filled.QueueMusic),
    Tab("albums", tr("Albums"), Icons.Filled.Album),
    Tab("artists", tr("Artists"), Icons.Filled.Mic),
)

@androidx.annotation.OptIn(UnstableApi::class)
@Composable
private fun Root(theme: String, onTheme: (String) -> Unit) {
    val g = GrailApp.graph
    val state by g.connectivity.state.collectAsState()
    if (state == Connectivity.State.NotConfigured || state == Connectivity.State.SignedOut) {
        WelcomeScreen(state)
        return
    }

    val nav = rememberNavController()
    val entry by nav.currentBackStackEntryAsState()
    val route = entry?.destination?.route
    // The tab whose stack is showing: an artist or album page opened from
    // Artists still belongs to Artists (its key stays lit).
    val stack by nav.currentBackStack.collectAsState()
    val tabRoute = stack.lastOrNull { e -> tabs.any { it.route == e.destination.route } }?.destination?.route
    val snackbar = remember { SnackbarHostState() }
    val playerMessage by g.player.message.collectAsState()
    val discoverMessage by g.discover.message.collectAsState()
    val update by g.updates.state.collectAsState()
    var nowPlaying by rememberSaveable { mutableStateOf(false) }
    var addTo by remember { mutableStateOf<Track?>(null) }

    LaunchedEffect(playerMessage) { playerMessage?.let { snackbar.showSnackbar(it); g.player.clearMessage() } }
    LaunchedEffect(discoverMessage) { discoverMessage?.let { snackbar.showSnackbar(it); g.discover.clearMessage() } }
    LaunchedEffect(update) {
        (update as? Updates.State.Available)?.let { u ->
            val r = snackbar.showSnackbar(tr("Grail {0} is out", u.release.version), actionLabel = tr("Settings"), withDismissAction = true)
            if (r == androidx.compose.material3.SnackbarResult.ActionPerformed) nav.navigate("settings")
        }
    }

    val navs = Nav(
        album = { if (it.isNotBlank()) nav.navigate("album/${Uri.encode(it)}") },
        // A track with no artist tag has no artist page: "artist/" matches no route.
        artist = { if (it.isNotBlank()) nav.navigate("artist/${Uri.encode(it)}") },
        playlist = { nav.navigate("playlist/$it") },
        back = { nav.popBackStack() },
        admin = { nav.navigate("admin") },
        downloads = { nav.navigate("downloads") },
        catalogArtist = { if (it.isNotBlank()) nav.navigate("catalog-artist/${Uri.encode(it)}") },
        catalogAlbum = { GrailApp.graph.discover.shownAlbum = it; nav.navigate("catalog-album") },
        similar = { nav.navigate("similar/$it") },
        stats = { nav.navigate("stats") },
        heard = { kind, value, period, title ->
            nav.navigate("heard?kind=${Uri.encode(kind)}&value=${Uri.encode(value)}&period=${Uri.encode(period)}&title=${Uri.encode(title)}")
        },
    )
    val settingsButton: @Composable () -> Unit = {
        GrailChip(Icons.Filled.Settings, tr("Settings"), { nav.navigate("settings") })
    }
    val isTab = tabs.any { it.route == route }

    Scaffold(
        modifier = Modifier.grailPaper(),
        containerColor = androidx.compose.ui.graphics.Color.Transparent,
        contentColor = LocalGrail.current.text,
        snackbarHost = { SnackbarHost(snackbar) },
        topBar = {
            Column(Modifier.statusBarsPadding()) {
                if (!isTab && route != null && route != "downloads") {
                    GrailChip(Icons.AutoMirrored.Filled.ArrowBack, tr("Back"), { nav.popBackStack() },
                        Modifier.padding(start = 12.dp, top = 6.dp, bottom = 2.dp))
                }
            }
        },
        bottomBar = {
            RecorderDeck(
                tabs.map { t ->
                    DeckKey(t.label, t.icon, tabRoute == t.route) {
                        if (tabRoute == t.route) {
                            // The key of the tab you're in: back to its first screen (as iOS).
                            nav.popBackStack(t.route, inclusive = false)
                        } else {
                            nav.navigate(t.route) {
                                popUpTo(nav.graph.findStartDestination().id) { saveState = true }
                                launchSingleTop = true
                                restoreState = true
                            }
                        }
                    }
                },
            ) { nowPlaying = true }
        },
    ) { inner ->
        val pad = PaddingValues(top = inner.calculateTopPadding(), bottom = inner.calculateBottomPadding())
        NavHost(nav, startDestination = "discover", modifier = Modifier.fillMaxSize()) {
            composable("discover") { Refreshable { DiscoverScreen(navs, pad, settingsButton) } }
            composable("tracks") { Refreshable { TracksScreen(navs, pad, { addTo = it }, settingsButton) } }
            composable("playlists") { Refreshable { PlaylistsScreen(navs, pad, settingsButton) } }
            composable("albums") { Refreshable { AlbumsScreen(navs, pad, settingsButton) } }
            composable("artists") { Refreshable { ArtistsScreen(navs, pad, settingsButton) } }
            composable("settings") { SettingsScreen(pad, theme, onTheme) { nav.navigate("admin") } }
            composable("admin") { AdminScreen(pad) }
            composable("catalog-artist/{name}", listOf(navArgument("name") { type = NavType.StringType })) { e ->
                CatalogArtistScreen(e.arguments?.getString("name").orEmpty(), navs, pad)
            }
            composable("similar/{id}", listOf(navArgument("id") { type = NavType.IntType })) { e ->
                SimilarScreen(e.arguments?.getInt("id") ?: 0, navs, pad) { addTo = it }
            }
            composable("stats") { StatsScreen(navs, pad) }
            composable("heard?kind={kind}&value={value}&period={period}&title={title}",
                listOf("kind", "value", "period", "title").map { k -> navArgument(k) { type = NavType.StringType; defaultValue = "" } }) { e ->
                val a = e.arguments
                HeardScreen(a?.getString("kind").orEmpty(), a?.getString("value").orEmpty(), a?.getString("period").orEmpty(),
                    a?.getString("title").orEmpty(), navs, pad) { addTo = it }
            }
            composable("catalog-album") {
                GrailApp.graph.discover.shownAlbum?.let { CatalogAlbumScreen(it, navs, pad) }
            }
            composable("downloads") {
                DownloadsScreen(pad, { nav.popBackStack() },
                    { GrailApp.graph.discover.pickTrack.value = it }, { GrailApp.graph.discover.pickAlbum.value = it })
            }
            composable("album/{key}", listOf(navArgument("key") { type = NavType.StringType })) { e ->
                Refreshable {
                    AlbumScreen(e.arguments?.getString("key").orEmpty(), navs, pad) { addTo = it }
                }
            }
            composable("artist/{name}", listOf(navArgument("name") { type = NavType.StringType })) { e ->
                Refreshable {
                    ArtistScreen(e.arguments?.getString("name").orEmpty(), navs, pad) { addTo = it }
                }
            }
            composable("playlist/{id}", listOf(navArgument("id") { type = NavType.IntType })) { e ->
                Refreshable {
                    PlaylistScreen(e.arguments?.getInt("id") ?: 0, navs, pad) { addTo = it }
                }
            }
        }
    }

    if (nowPlaying) NowPlayingSheet(navs) { nowPlaying = false }
    val pickTrack by GrailApp.graph.discover.pickTrack.collectAsState()
    val pickAlbum by GrailApp.graph.discover.pickAlbum.collectAsState()
    pickTrack?.let { TrackCopyPicker(it) { GrailApp.graph.discover.pickTrack.value = null } }
    JamInvitePrompt()
    val info by GrailApp.graph.player.showInfo.collectAsState()
    info?.let { TrackInfoSheet(it) { GrailApp.graph.player.showInfo.value = null } }
    pickAlbum?.let { AlbumCopyPicker(it) { GrailApp.graph.discover.pickAlbum.value = null } }
    addTo?.let { t -> AddToPlaylistDialog(t) { addTo = null } }
}
