package app.grail.android.core

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.util.Locale

/**
 * Grail's words in the language picked in Settings, from the same files the
 * server and the iPhone app use (server/locales, see server/i18n.py; packed
 * into the app's assets): the English text is the key. tr("Text") gives it in
 * that language; tr("{0} tracks", n) puts n in and picks the form that fits
 * the number. A new language is one file in server/locales and one line in
 * its languages.json: nothing here changes.
 */
object I18n {
    data class Language(val code: String, val name: String)

    private const val PREFS = "grail"
    private const val KEY = "language"   // "" = as the phone is set

    @Volatile var lang: String = "en"; private set
    @Volatile private var words: JSONObject = JSONObject()
    var languages: List<Language> = listOf(Language("en", "English")); private set
    private lateinit var app: Context

    fun init(context: Context) {
        app = context.applicationContext
        runCatching {
            val arr = JSONArray(read("languages.json"))
            languages = (0 until arr.length()).map { i ->
                val o = arr.getJSONObject(i)
                Language(o.getString("code"), o.optString("name", o.getString("code")))
            }
        }
        apply(choice)
    }

    /** What Settings shows as picked ("" = as the phone is set). */
    var choice: String
        get() = app.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(KEY, "") ?: ""
        set(value) {
            app.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putString(KEY, value).apply()
            apply(value)
        }

    private fun apply(choice: String) {
        val have = languages.map { it.code }.toSet()
        val code = when {
            choice.isNotEmpty() && choice in have -> choice
            Locale.getDefault().language in have -> Locale.getDefault().language
            else -> "en"
        }
        words = runCatching { JSONObject(read("$code.json")) }.getOrDefault(JSONObject())
        lang = code
    }

    private fun read(name: String): String =
        app.assets.open(name).bufferedReader(Charsets.UTF_8).use { it.readText() }

    private fun form(n: Int): String {
        val a = kotlin.math.abs(n)
        if (lang == "uk" || lang == "ru" || lang == "be") {
            if (a % 10 == 1 && a % 100 != 11) return "one"
            if (a % 10 in 2..4 && a % 100 !in 12..14) return "few"
            return "many"
        }
        return if (a == 1) "one" else "other"
    }

    fun translate(key: String, args: Array<out Any?>): String {
        val w = words
        var text = key
        when (val v = w.opt(key)) {
            is String -> if (v.isNotEmpty()) text = v
            is JSONObject -> {
                val n = args.firstNotNullOfOrNull { a ->
                    when (a) { is Number -> a.toInt(); is String -> a.toIntOrNull(); else -> null }
                }
                val f = n?.let { form(it) } ?: "other"
                text = v.optString(f).ifEmpty { v.optString("other").ifEmpty { v.optString("many").ifEmpty { key } } }
            }
        }
        args.forEachIndexed { i, a -> text = text.replace("{$i}", a.toString()) }
        return text
    }
}

/** The text in the language picked in Settings (see I18n). */
fun tr(key: String, vararg args: Any?): String = I18n.translate(key, args)
