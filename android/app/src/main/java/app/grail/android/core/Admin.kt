package app.grail.android.core

import kotlinx.coroutines.delay
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/** What the server's Settings page shows (GET /api/settings, admins only). */
@Serializable
data class ServerSettings(
    val settings: List<Item> = emptyList(),
    val soulseek: Soulseek = Soulseek(),
    val file: String = "",
) {
    @Serializable
    data class Item(
        val key: String,
        val group: String = "",
        @SerialName("group_label") val groupLabel: String = "",
        val label: String = "",
        val help: String = "",
        val kind: String = "text",          // text | password | bool | choice | textarea
        val choices: List<String> = emptyList(),
        @SerialName("choice_labels") val choiceLabels: List<String> = emptyList(),   // shown instead of the values
        val secret: Boolean = false,
        @SerialName("is_set") val isSet: Boolean = false,
        val value: String = "",
        @SerialName("from_env") val fromEnv: Boolean = false,
        val env: String? = null,
    )

    @Serializable
    data class Soulseek(
        val reachable: Boolean = false,
        @SerialName("logged_in") val loggedIn: Boolean = false,
        val connecting: Boolean = false,
        val username: String = "",
        val error: String = "",
    ) {
        val status: String get() = when {
            !reachable -> tr("slskd is not reachable")
            loggedIn -> tr("Connected as {0}", username)
            connecting -> tr("Connecting…")
            error.isNotBlank() -> error
            else -> tr("Not connected")
        }
    }

    fun item(key: String): Item? = settings.firstOrNull { it.key == key }
}

@Serializable
data class NewSoulseekAccount(val username: String, val password: String)

@Serializable
data class Person(
    val id: Int,
    val username: String = "",
    @SerialName("is_admin") val isAdmin: Boolean = false,
)

@Serializable
data class LibraryScan(val running: Boolean = false, val added: Int? = null)

// ── Calls ───────────────────────────────────────────────────────────────────

suspend fun Api.serverSettings(): ServerSettings = get("/api/settings", ServerSettings.serializer(), 15)

/** A secret sent empty keeps its value; to remove one, put it in [clear]. */
suspend fun Api.saveServerSettings(values: Map<String, String>, clear: List<String> = emptyList()): ServerSettings =
    GrailJson.decodeFromString(
        ServerSettings.serializer(),
        raw("/api/settings", "PUT", buildJsonObject {
            put("values", buildJsonObject { values.forEach { (k, v) -> put(k, v) } })
            put("clear", JsonArray(clear.map { JsonPrimitive(it) }))
        }, 15),
    )

suspend fun Api.soulseekLogin(username: String, password: String) {
    raw("/api/settings/soulseek", "POST", buildJsonObject {
        put("username", username)
        put("password", password)
    }, 45)
}

suspend fun Api.soulseekNewAccount(): NewSoulseekAccount =
    GrailJson.decodeFromString(NewSoulseekAccount.serializer(), raw("/api/settings/soulseek/new", "POST", timeoutSec = 60))

suspend fun Api.people(): List<Person> = get("/api/admin/users", ListSerializer(Person.serializer()))

suspend fun Api.addPerson(username: String, password: String, admin: Boolean) {
    raw("/api/admin/users", "POST", buildJsonObject {
        put("username", username)
        put("password", password)
        put("is_admin", admin)
    })
}

suspend fun Api.setAdmin(id: Int, admin: Boolean) {
    raw("/api/admin/users/$id", "PUT", buildJsonObject { put("is_admin", admin) })
}

suspend fun Api.setPassword(id: Int, password: String) {
    raw("/api/admin/users/$id", "PUT", buildJsonObject { put("password", password) })
}

suspend fun Api.deletePerson(id: Int) {
    raw("/api/admin/users/$id", "DELETE")
}

/** Adds files copied into the library folder by hand; waits for the end (up to 20 min). */
suspend fun Api.scanLibrary(): LibraryScan {
    raw("/api/library/scan", "POST")
    repeat(600) {
        delay(2000)
        val s = get("/api/library/scan", LibraryScan.serializer())
        if (!s.running) return s
    }
    return LibraryScan(running = true)
}

/** Which download sources are on (GET for everyone, PUT for admins). */
@Serializable
data class Sources(
    val sources: Map<String, Boolean> = emptyMap(),
    val soulseek: SoulseekLink = SoulseekLink(),
) {
    @Serializable
    data class SoulseekLink(val connected: Boolean = false, val user: String? = null)
}

/** null: this server can't switch sources. */
suspend fun Api.sources(): Sources? = try {
    get("/api/settings/sources", Sources.serializer())
} catch (e: ApiException.MissingEndpoint) {
    null
}

suspend fun Api.setSource(name: String, on: Boolean): Sources =
    GrailJson.decodeFromString(Sources.serializer(), raw("/api/settings/sources", "PUT", buildJsonObject {
        put("sources", buildJsonObject { put(name, on) })
    }))

/** null: this server has no settings page (an older or a hand-set-up one). */
suspend fun Api.serverSettingsOrNull(): ServerSettings? = try {
    serverSettings()
} catch (e: ApiException.MissingEndpoint) {
    null
}

/** The server's version and the newest release (Settings → Updates on the web). */
@Serializable
data class UpdateStatus(
    val version: String = "",
    val latest: String = "",
    @SerialName("release_url") val releaseUrl: String = "",
    val available: Boolean = false,
    @SerialName("can_update") val canUpdate: Boolean = false,
    val auto: Boolean = false,
    val updating: Boolean = false,
    val manual: String = "",
)

/** null: this server can't tell (older, or a private one). */
suspend fun Api.updateStatus(fresh: Boolean = false): UpdateStatus? = try {
    get("/api/admin/update" + (if (fresh) "?fresh=1" else ""), UpdateStatus.serializer(), 90)
} catch (e: ApiException.MissingEndpoint) {
    null
}

/** The server pulls the new release and restarts: back in a minute or two. */
suspend fun Api.startUpdate() {
    raw("/api/admin/update", "POST", timeoutSec = 20)
}
