package app.grail.android.core

import android.content.Context
import androidx.core.content.edit
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import org.json.JSONArray
import org.json.JSONObject

/**
 * The server signs people in with the same session cookie the web app uses
 * (kept 90 days by the server). This jar keeps it across launches, so the
 * app, the player service and downloads all share one sign-in.
 */
class PersistentCookieJar(context: Context) : CookieJar {
    private val prefs = context.getSharedPreferences("grail_cookies", Context.MODE_PRIVATE)
    private val cookies = mutableListOf<Cookie>()

    init {
        val raw = prefs.getString(KEY, null)
        if (raw != null) {
            runCatching {
                val arr = JSONArray(raw)
                for (i in 0 until arr.length()) decode(arr.getJSONObject(i))?.let(cookies::add)
            }
        }
    }

    @Synchronized
    override fun saveFromResponse(url: HttpUrl, cookies: List<Cookie>) {
        for (c in cookies) {
            this.cookies.removeAll { it.name == c.name && it.domain == c.domain && it.path == c.path }
            if (c.expiresAt > System.currentTimeMillis()) this.cookies.add(c)
        }
        persist()
    }

    @Synchronized
    override fun loadForRequest(url: HttpUrl): List<Cookie> {
        val now = System.currentTimeMillis()
        if (cookies.removeAll { it.expiresAt <= now }) persist()
        return cookies.filter { it.matches(url) }
    }

    /** The Cookie header for [url], for code that doesn't go through OkHttp. */
    @Synchronized
    fun header(url: HttpUrl): String? =
        loadForRequest(url).takeIf { it.isNotEmpty() }?.joinToString("; ") { "${it.name}=${it.value}" }

    @Synchronized
    fun clear() {
        cookies.clear()
        persist()
    }

    private fun persist() {
        val arr = JSONArray()
        for (c in cookies) {
            // Session cookies (no expiry) are kept too: on a phone "the
            // browser session" is the app's whole life.
            arr.put(JSONObject().apply {
                put("name", c.name); put("value", c.value)
                put("expiresAt", c.expiresAt); put("domain", c.domain); put("path", c.path)
                put("secure", c.secure); put("httpOnly", c.httpOnly); put("hostOnly", c.hostOnly)
            })
        }
        prefs.edit { putString(KEY, arr.toString()) }
    }

    private fun decode(o: JSONObject): Cookie? = runCatching {
        val b = Cookie.Builder()
            .name(o.getString("name"))
            .value(o.getString("value"))
            .expiresAt(o.getLong("expiresAt"))
            .path(o.getString("path"))
        val domain = o.getString("domain")
        if (o.getBoolean("hostOnly")) b.hostOnlyDomain(domain) else b.domain(domain)
        if (o.getBoolean("secure")) b.secure()
        if (o.getBoolean("httpOnly")) b.httpOnly()
        b.build()
    }.getOrNull()

    private companion object {
        const val KEY = "cookies"
    }
}
