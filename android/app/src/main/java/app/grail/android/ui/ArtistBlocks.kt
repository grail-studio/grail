package app.grail.android.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import app.grail.android.GrailApp
import app.grail.android.core.Connectivity
import app.grail.android.core.tr
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/** Artists taken out by hand: hidden by this person (only for them) and, for
 *  the admin, blocked for everyone. The server leaves them out of what it
 *  answers; after a change the library is fetched again. */
object ArtistBlocks {
    @Serializable
    data class Lists(val hidden: List<String> = emptyList(), val blocked: List<String> = emptyList())

    private val _lists = MutableStateFlow(Lists())
    val lists: StateFlow<Lists> = _lists.asStateFlow()
    private val json = Json { ignoreUnknownKeys = true }

    suspend fun load() {
        runCatching { GrailApp.graph.api.get("/api/artists/hidden", Lists.serializer()) }.onSuccess { _lists.value = it }
    }

    suspend fun hide(name: String, on: Boolean = true) {
        runCatching {
            val text = GrailApp.graph.api.raw("/api/artists/hide", "POST", buildJsonObject { put("name", name); put("hidden", on) })
            _lists.value = _lists.value.copy(hidden = json.decodeFromString(Lists.serializer(), text).hidden)
        }
        runCatching { GrailApp.graph.library.sync() }
    }

    suspend fun block(name: String, on: Boolean = true) {
        runCatching {
            val text = GrailApp.graph.api.raw("/api/artists/block", "POST", buildJsonObject { put("name", name); put("blocked", on) })
            _lists.value = _lists.value.copy(blocked = json.decodeFromString(Lists.serializer(), text).blocked)
        }
        runCatching { GrailApp.graph.library.sync() }
    }
}

/** At the foot of an artist's page: hide for me, and for the admin block for everyone. */
@Composable
fun ArtistBlockRow(name: String) {
    val g = GrailApp.graph
    val state by g.connectivity.state.collectAsState()
    val user by g.connectivity.user.collectAsState()
    val scope = rememberCoroutineScope()
    if (state != Connectivity.State.Online) return
    Row(Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 12.dp), horizontalArrangement = Arrangement.Center) {
        TextButton({ scope.launch { ArtistBlocks.hide(name); g.player.say(tr("Hidden artists")) } }) { Text(tr("Hide artist")) }
        if (user?.isAdmin == true) {
            TextButton({ scope.launch { ArtistBlocks.block(name); g.player.say(tr("Blocked for everyone")) } }) {
                Text(tr("Block for everyone"))
            }
        }
    }
}
