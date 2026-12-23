package app.grail.android.core

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/**
 * Is the server reachable right now? Off the home network (or without the
 * VPN) it isn't, and that is a normal state, not an error: the app keeps
 * working on what is saved. The check is "does the server answer within a
 * few seconds", run on launch, on every network change, when the app comes
 * to the foreground, and on a slow timer. Nothing waits for it.
 */
class Connectivity(context: Context, private val api: Api, private val settings: Settings, private val scope: CoroutineScope) {
    enum class State { Checking, NotConfigured, Offline, SignedOut, Online }

    private val _state = MutableStateFlow(if (settings.serverUrl == null) State.NotConfigured else State.Checking)
    val state: StateFlow<State> = _state.asStateFlow()

    private val _user = MutableStateFlow<User?>(null)
    val user: StateFlow<User?> = _user.asStateFlow()

    /** "Update your server": set when the server lacks something the app needs. */
    private val _serverNote = MutableStateFlow<String?>(null)
    val serverNote: StateFlow<String?> = _serverNote.asStateFlow()

    val isOnline: Boolean get() = _state.value == State.Online

    private val mutex = Mutex()
    private var loop: Job? = null
    @Volatile private var lastVpn = false

    init {
        val cm = context.getSystemService(ConnectivityManager::class.java)
        cm?.registerDefaultNetworkCallback(object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) = checkNow()
            override fun onLost(network: Network) = checkNow()
            override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
                // A VPN coming up or going down shows up here.
                if (caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN) != lastVpn) {
                    lastVpn = caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
                    checkNow()
                }
            }
        })
        loop = scope.launch {
            while (true) {
                check()
                delay(if (isOnline) 60_000L else 15_000L)
            }
        }
    }


    fun checkNow() {
        scope.launch { check() }
    }

    suspend fun check() {
        if (settings.serverUrl == null) {
            _state.value = State.NotConfigured
            return
        }
        if (mutex.isLocked) return
        mutex.withLock {
            when (val p = api.probe()) {
                is Api.Probe.SignedIn -> {
                    _user.value = p.user
                    if (_state.value != State.Online) {
                        _state.value = State.Online
                        checkServer()
                    }
                }
                Api.Probe.SignedOut -> {
                    _user.value = null
                    _state.value = State.SignedOut
                }
                Api.Probe.Unreachable -> _state.value = State.Offline
            }
        }
    }

    /** After sign-in / sign-out / a new server address. */
    fun setSignedIn(user: User?) {
        _user.value = user
        _state.value = when {
            settings.serverUrl == null -> State.NotConfigured
            user == null -> State.SignedOut
            else -> State.Online
        }
        if (user != null) scope.launch { checkServer() }
    }

    /**
     * An app newer than the server: /api/health is protocol v2's first
     * endpoint, so a server without it is too old for parts of the app.
     * /api/server/info is newer still; its absence alone is fine.
     */
    private suspend fun checkServer() {
        _serverNote.value = if (!api.health()) {
            tr("Your server is older than this app: some things won't work. Update your server.")
        } else {
            val info = runCatching { api.serverInfo() }.getOrNull()
            val missing = REQUIRED_FEATURES - (info?.features ?: REQUIRED_FEATURES)
            if (info != null && info.features.isNotEmpty() && missing.isNotEmpty())
                tr("Your server doesn't support {0} yet. Update your server.", missing.joinToString())
            else null
        }
    }

    fun noteMissing(e: Throwable) {
        if (e is ApiException.MissingEndpoint) _serverNote.value = e.message
    }

    companion object {
        /** Named in /api/server/info "features" by servers that list them. */
        val REQUIRED_FEATURES = setOf("sync")
    }
}
