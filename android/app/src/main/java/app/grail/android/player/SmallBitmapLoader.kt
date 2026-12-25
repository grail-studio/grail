package app.grail.android.player

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import androidx.media3.common.util.BitmapLoader
import androidx.media3.common.util.UnstableApi
import com.google.common.util.concurrent.ListenableFuture
import com.google.common.util.concurrent.ListeningExecutorService
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.IOException

/**
 * Covers for the notification and the lock screen, decoded at most [max] px
 * on a side. The server sends covers at full size (often 3000 px, ~36 MB as a
 * bitmap), which ran some phones out of memory or broke the notification.
 */
@UnstableApi
class SmallBitmapLoader(
    private val inner: BitmapLoader,
    private val http: OkHttpClient,
    private val executor: ListeningExecutorService,
    private val max: Int = 512,
) : BitmapLoader by inner {

    override fun decodeBitmap(data: ByteArray): ListenableFuture<Bitmap> =
        executor.submit<Bitmap> { decode(data) }

    override fun loadBitmap(uri: Uri): ListenableFuture<Bitmap> =
        executor.submit<Bitmap> {
            val bytes = http.newCall(Request.Builder().url(uri.toString()).build()).execute().use { resp ->
                if (!resp.isSuccessful) throw IOException("Cover: HTTP ${resp.code}")
                resp.body?.bytes() ?: throw IOException("Cover: empty")
            }
            decode(bytes)
        }

    private fun decode(data: ByteArray): Bitmap {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(data, 0, data.size, bounds)
        var sample = 1
        while (bounds.outWidth / (sample * 2) >= max && bounds.outHeight / (sample * 2) >= max) sample *= 2
        val opts = BitmapFactory.Options().apply { inSampleSize = sample }
        return BitmapFactory.decodeByteArray(data, 0, data.size, opts)
            ?: throw IOException("Cover: not an image")
    }
}
