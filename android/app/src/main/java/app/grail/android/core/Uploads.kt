package app.grail.android.core

import android.content.Context
import android.net.Uri
import android.provider.DocumentsContract
import android.provider.OpenableColumns
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import okhttp3.MediaType
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.Request
import okhttp3.RequestBody
import okio.BufferedSink
import okio.source
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.TimeUnit

/**
 * Settings → Add music: music files or a whole folder from the phone go to
 * the server's inbox (POST /api/inbox/upload, one file per request, as the
 * web page and the iPhone app send them). The server identifies, tags and
 * files them like a download; GET /api/inbox says what happened.
 */
class Uploads(private val context: Context, private val api: Api, private val scope: CoroutineScope) {

    @Serializable
    data class Entry(
        val file: String = "",
        val status: String = "",
        val artist: String? = null,
        val title: String? = null,
        val album: String? = null,
        val message: String? = null,
        val at: Double = 0.0,
        val by: String? = null,
    ) {
        val label: String
            get() = when (status) {
                "added" -> tr("Added")
                "duplicate" -> tr("Already had")
                "blocked" -> tr("Not added")
                else -> tr("Failed")
            }
        val name: String
            get() = if (!title.isNullOrEmpty()) listOfNotNull(artist?.takeIf { it.isNotEmpty() }, title).joinToString(" — ")
            else file.substringAfterLast('/')
    }

    @Serializable
    data class Status(val current: String? = null, val waiting: Int = 0, val log: List<Entry> = emptyList())

    data class Progress(
        val sending: Boolean = false,
        val total: Int = 0,
        val done: Int = 0,
        val failed: Int = 0,
        val bytesTotal: Long = 0,
        val bytesSent: Long = 0,
        val message: String? = null,
    ) {
        val fraction: Float get() = if (bytesTotal > 0) (bytesSent.toFloat() / bytesTotal).coerceIn(0f, 1f) else 0f
    }

    private data class Item(val uri: Uri, val path: String, val size: Long)

    private val _progress = MutableStateFlow(Progress())
    val progress: StateFlow<Progress> = _progress.asStateFlow()

    private val _status = MutableStateFlow<Status?>(null)
    val status: StateFlow<Status?> = _status.asStateFlow()

    /** Uploads can take minutes: no call timeout, a generous read timeout. */
    private val http = api.http.newBuilder()
        .writeTimeout(120, TimeUnit.SECONDS)
        .readTimeout(120, TimeUnit.SECONDS)
        .callTimeout(0, TimeUnit.SECONDS)
        .build()

    fun sendFiles(uris: List<Uri>) = send { uris.mapNotNull(::fileItem) }

    fun sendFolder(tree: Uri) = send { folderItems(tree) }

    private fun send(collect: () -> List<Item>) {
        if (_progress.value.sending) {
            _progress.value = _progress.value.copy(message = tr("Still sending the last batch."))
            return
        }
        _progress.value = Progress(sending = true)
        scope.launch {
            val items = withContext(Dispatchers.IO) { runCatching(collect).getOrDefault(emptyList()) }
                .filter { it.path.substringAfterLast('.').lowercase(Locale.ROOT) in AUDIO }
                .sortedBy { it.path.lowercase(Locale.ROOT) }
            if (items.isEmpty()) {
                _progress.value = Progress(message = tr("No music files there."))
                return@launch
            }
            var p = Progress(sending = true, total = items.size, bytesTotal = items.sumOf { it.size })
            _progress.value = p
            val batch = SimpleDateFormat("yyyyMMddHHmmss", Locale.ROOT).format(Date())
            var before = 0L
            for (item in items) {
                try {
                    upload(item, batch) { sent -> _progress.value = p.copy(bytesSent = before + sent) }
                    p = p.copy(done = p.done + 1)
                } catch (e: ApiException.MissingEndpoint) {
                    _progress.value = Progress(message = tr("This server can't take music yet: it needs updating."))
                    return@launch
                } catch (e: Exception) {
                    p = p.copy(failed = p.failed + 1, message = e.message)
                }
                before += item.size
                p = p.copy(bytesSent = before)
                _progress.value = p
            }
            _progress.value = p.copy(
                sending = false,
                message = tr("Sent {0} files", p.done) +
                    (if (p.failed > 0) tr(", {0} failed", p.failed) else "") + tr(". Grail is filing them now."),
            )
            runCatching { api.raw("/api/inbox/scan", "POST") }
            follow()
        }
    }

    private suspend fun upload(item: Item, batch: String, onSent: (Long) -> Unit) = withContext(Dispatchers.IO) {
        val file = object : RequestBody() {
            override fun contentType(): MediaType = "application/octet-stream".toMediaType()
            override fun contentLength(): Long = if (item.size > 0) item.size else -1
            override fun writeTo(sink: BufferedSink) {
                // An IOException, not error(): OkHttp re-throws anything else on
                // its own thread and that kills the app.
                val input = try { context.contentResolver.openInputStream(item.uri) }
                    catch (e: SecurityException) { throw java.io.IOException(e) }
                    ?: throw java.io.IOException("Can't read ${item.path}")
                input.source().use { src ->
                    var sent = 0L
                    while (true) {
                        val n = src.read(sink.buffer, 256 * 1024L)
                        if (n < 0) break
                        sink.emitCompleteSegments()
                        sent += n
                        onSent(sent)
                    }
                }
            }
        }
        val body = MultipartBody.Builder().setType(MultipartBody.FORM)
            .addFormDataPart("batch", batch)
            .addFormDataPart("path", item.path)
            .addFormDataPart("file", item.path.substringAfterLast('/'), file)
            .build()
        val req = Request.Builder().url(api.url("/api/inbox/upload")).header("Accept", "application/json").post(body).build()
        http.newCall(req).await().use { resp ->
            val text = resp.body?.string().orEmpty()
            when {
                resp.code == 401 -> throw ApiException.NotSignedIn
                resp.code == 404 && !text.trimStart().startsWith("{") -> throw ApiException.MissingEndpoint("/api/inbox/upload")
                !resp.isSuccessful -> throw ApiException.Http(resp.code, errorOf(text) ?: tr("Server error {0}", resp.code))
            }
        }
    }

    private fun errorOf(text: String): String? = runCatching {
        GrailJson.parseToJsonElement(text).let { (it as? kotlinx.serialization.json.JsonObject)?.get("error") }
            ?.let { (it as? kotlinx.serialization.json.JsonPrimitive)?.content }
    }.getOrNull()

    // ── Picking ────────────────────────────────────────────────────────────

    private fun fileItem(uri: Uri): Item? {
        var name: String? = null
        var size = 0L
        context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE), null, null, null)?.use { c ->
            if (c.moveToFirst()) {
                name = c.getString(0)
                if (!c.isNull(1)) size = c.getLong(1)
            }
        }
        return name?.let { Item(uri, it, size) }
    }

    /** Every file under a picked folder, keeping its subfolders in the path (an album stays together). */
    private fun folderItems(tree: Uri): List<Item> {
        val out = mutableListOf<Item>()
        val rootId = DocumentsContract.getTreeDocumentId(tree)
        val top = displayName(tree, rootId) ?: tr("Music")
        fun walk(docId: String, prefix: String, depth: Int) {
            if (depth > 6) return
            val children = DocumentsContract.buildChildDocumentsUriUsingTree(tree, docId)
            context.contentResolver.query(
                children,
                arrayOf(
                    DocumentsContract.Document.COLUMN_DOCUMENT_ID,
                    DocumentsContract.Document.COLUMN_DISPLAY_NAME,
                    DocumentsContract.Document.COLUMN_MIME_TYPE,
                    DocumentsContract.Document.COLUMN_SIZE,
                ),
                null, null, null,
            )?.use { c ->
                while (c.moveToNext()) {
                    val id = c.getString(0)
                    val name = c.getString(1) ?: continue
                    if (name.startsWith(".")) continue
                    if (c.getString(2) == DocumentsContract.Document.MIME_TYPE_DIR) {
                        walk(id, "$prefix$name/", depth + 1)
                    } else {
                        val size = if (c.isNull(3)) 0L else c.getLong(3)
                        out += Item(DocumentsContract.buildDocumentUriUsingTree(tree, id), "$prefix$name", size)
                    }
                }
            }
        }
        walk(rootId, "$top/", 0)
        return out
    }

    private fun displayName(tree: Uri, docId: String): String? =
        context.contentResolver.query(
            DocumentsContract.buildDocumentUriUsingTree(tree, docId),
            arrayOf(DocumentsContract.Document.COLUMN_DISPLAY_NAME), null, null, null,
        )?.use { c -> if (c.moveToFirst()) c.getString(0) else null }

    // ── What happened ──────────────────────────────────────────────────────

    suspend fun refresh() {
        runCatching { api.get("/api/inbox", Status.serializer()) }.onSuccess { _status.value = it }
    }

    /** Forgets the list of what happened (one's own lines; the admin's all). */
    suspend fun clear() {
        runCatching { api.raw("/api/inbox/clear", "POST") }
        refresh()
    }

    /** While the server is still filing what was sent, look again now and then. */
    private suspend fun follow() {
        repeat(60) {
            refresh()
            val s = _status.value
            if (s != null && s.current == null && s.waiting == 0) return
            delay(4000)
        }
    }

    fun clearMessage() {
        _progress.value = _progress.value.copy(message = null)
    }

    companion object {
        val AUDIO = setOf("mp3", "flac", "m4a", "aac", "alac", "ogg", "oga", "opus", "ape", "wv", "wav", "aiff", "aif", "webm")
    }
}
