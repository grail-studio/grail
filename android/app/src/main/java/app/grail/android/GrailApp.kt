package app.grail.android

import android.app.Application
import androidx.lifecycle.DefaultLifecycleObserver
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.ProcessLifecycleOwner
import androidx.media3.common.util.UnstableApi
import app.grail.android.core.I18n
import app.grail.android.core.Api
import app.grail.android.core.Connectivity
import app.grail.android.core.DiscoverStore
import app.grail.android.core.LibraryStore
import app.grail.android.core.MediaStorage
import app.grail.android.core.PersistentCookieJar
import app.grail.android.core.PlayJournal
import app.grail.android.core.PlaylistStore
import app.grail.android.core.SaveStore
import app.grail.android.core.Settings
import app.grail.android.core.Updates
import app.grail.android.core.Uploads
import app.grail.android.core.LyricsStore
import app.grail.android.player.JamStore
import app.grail.android.player.Previewer
import app.grail.android.player.PlayerController
import coil.ImageLoader
import coil.ImageLoaderFactory
import coil.disk.DiskCache
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/**
 * Everything the app is made of, created once for the whole process: the
 * screens, the player service and the saving service all share it.
 */
@UnstableApi
class Graph(app: Application) {
    // A stray exception in a background job is logged, not fatal to the app.
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main + logErrors("Grail"))
    val settings = Settings(app)
    val cookies = PersistentCookieJar(app)
    val api = Api(settings, cookies)
    val connectivity = Connectivity(app, api, settings, scope)
    val library = LibraryStore(app, api, scope)
    val playlists = PlaylistStore(app, api)
    val discover = DiscoverStore(api, library, connectivity, scope)
    val storage = MediaStorage(app, api)
    val saves = SaveStore(app, api, storage, scope)
    val journal = PlayJournal(app, api)
    val player = PlayerController(app, api, library, saves, storage, connectivity, scope)
    val updates = Updates(app, api.http, settings)
    val uploads = Uploads(app, api, scope)
    val lyrics = LyricsStore(app, api, connectivity, scope)
    val jam = JamStore(api, player, connectivity, scope)
    val previews = Previewer(api, player, scope)

    init {
        // Whenever the server comes back: sync, send listens, resume saving.
        scope.launch {
            connectivity.state.collect { state ->
                when (state) {
                    Connectivity.State.Online -> {
                        library.syncInBackground()
                        launch { runCatching { playlists.sync() } }
                        launch { journal.sync() }
                        saves.retryFailed()
                        launch { runCatching { player.reattachToPlayingSpeaker() } }
                        jam.startPolling()
                    }
                    Connectivity.State.Offline -> { player.onOffline(); jam.stopPolling() }
                    else -> Unit
                }
            }
        }
        scope.launch { updates.check() }
    }

    /** Sign-out or a new server: nothing of the old one may stay. */
    fun forgetServerData() {
        library.clear()
        playlists.clear()
    }
}

@UnstableApi
class GrailApp : Application(), ImageLoaderFactory {
    override fun onCreate() {
        super.onCreate()
        instance = this
        I18n.init(this)
        graph = Graph(this)
        ProcessLifecycleOwner.get().lifecycle.addObserver(object : DefaultLifecycleObserver {
            override fun onStart(owner: LifecycleOwner) {
                graph.connectivity.checkNow()
            }
        })
    }

    /** Covers come from the person's own server and need its sign-in cookie. */
    override fun newImageLoader(): ImageLoader = ImageLoader.Builder(this)
        // Keep covers past the server's one-day max-age, so they show offline;
        // a changed cover has a new ?v= in its URL anyway.
        .respectCacheHeaders(false)
        .okHttpClient { graph.api.http }
        .diskCache {
            DiskCache.Builder().directory(cacheDir.resolve("covers")).maxSizeBytes(200L * 1024 * 1024).build()
        }
        .crossfade(true)
        .build()

    companion object {
        lateinit var instance: GrailApp
            private set
        lateinit var graph: Graph
            private set
    }
}

/** For app-wide scopes: an uncaught error in one job is logged instead of killing the app. */
fun logErrors(tag: String) = kotlinx.coroutines.CoroutineExceptionHandler { _, e ->
    android.util.Log.w(tag, "Background job failed", e)
}
