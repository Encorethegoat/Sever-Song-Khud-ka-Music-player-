package com.encore.squadbeats

import android.content.Context
import android.util.Log
import com.yausername.youtubedl_android.YoutubeDL
import com.yausername.youtubedl_android.YoutubeDLRequest
import fi.iki.elonen.NanoHTTPD
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileInputStream
import java.io.InputStream
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.Future
import java.util.concurrent.TimeUnit

class LocalMusicServer(
    private val context: Context,
    port: Int = 8000
) : NanoHTTPD("127.0.0.1", port) {

    companion object {
        private const val TAG = "SquadLocalServer"
        private const val CACHE_TTL_MS = 25 * 60 * 1000L
        private val JSON_MEDIA = "application/json; charset=utf-8".toMediaType()
    }

    data class CachedStream(
        val url: String,
        val mime: String,
        val headers: Map<String, String>,
        val timestamp: Long
    )

    private val streamCache = ConcurrentHashMap<String, CachedStream>()
    private val searchCache = ConcurrentHashMap<String, Pair<String, Long>>()
    private val racePool = Executors.newFixedThreadPool(3)
    private val audioCacheDir = File(context.cacheDir, "audio_cache").apply { mkdirs() }
    private val httpClient = OkHttpClient.Builder()
        .followRedirects(true)
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(10, TimeUnit.SECONDS)
        .build()

    @Volatile
    var engineReady: Boolean = false

    override fun serve(session: IHTTPSession): Response {
        val uri = session.uri ?: "/"
        val method = session.method

        if (method == Method.OPTIONS) {
            return addCors(newFixedLengthResponse(Response.Status.OK, "text/plain", ""))
        }

        return try {
            val response = when {
                uri == "/api/health" -> handleHealth()
                uri == "/api/search" -> handleSearch(session.parameters["q"]?.firstOrNull().orEmpty())
                uri.startsWith("/api/resolve/") -> handleResolve(uri.removePrefix("/api/resolve/"))
                uri.startsWith("/api/stream/") -> handleStream(uri.removePrefix("/api/stream/"), session)
                uri == "/api/update-engine" -> handleEngineUpdate()
                uri == "/" -> serveAsset("web/index.html", "text/html; charset=utf-8")
                uri == "/styles.css" -> serveAsset("web/styles.css", "text/css; charset=utf-8")
                uri == "/app.js" -> serveAsset("web/app.js", "application/javascript; charset=utf-8")
                uri.startsWith("/assets/") -> {
                    val assetPath = "web$uri"
                    val mime = if (uri.endsWith(".png")) "image/png" else "application/octet-stream"
                    serveAsset(assetPath, mime)
                }
                else -> newFixedLengthResponse(
                    Response.Status.NOT_FOUND,
                    "application/json",
                    JSONObject().put("error", "Not found").toString()
                )
            }
            addCors(response)
        } catch (e: Exception) {
            Log.e(TAG, "Server error for $uri", e)
            addCors(
                newFixedLengthResponse(
                    Response.Status.INTERNAL_ERROR,
                    "application/json",
                    JSONObject().put("error", e.message ?: "Internal error").toString()
                )
            )
        }
    }

    private fun addCors(resp: Response): Response {
        resp.addHeader("Access-Control-Allow-Origin", "*")
        resp.addHeader("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        resp.addHeader("Access-Control-Allow-Headers", "Content-Type, Range")
        return resp
    }

    private fun serveAsset(path: String, mime: String): Response {
        val stream = context.assets.open(path)
        return newChunkedResponse(Response.Status.OK, mime, stream)
    }

    private fun handleHealth(): Response {
        val json = JSONObject()
            .put("status", "ok")
            .put("app", "SQUAD BEATS")
            .put("engine", "InnerTube + youtubedl-android")
            .put("local", true)
            .put("engineReady", true)
            .put("ytdlpReady", engineReady)
        return newFixedLengthResponse(Response.Status.OK, "application/json", json.toString())
    }

    private fun handleEngineUpdate(): Response {
        return try {
            val status = YoutubeDL.getInstance().updateYoutubeDL(
                context,
                YoutubeDL.UpdateChannel.NIGHTLY
            )
            val json = JSONObject()
                .put("ok", true)
                .put("status", status?.name ?: "ALREADY_UP_TO_DATE")
            newFixedLengthResponse(Response.Status.OK, "application/json", json.toString())
        } catch (e: Exception) {
            val json = JSONObject()
                .put("ok", false)
                .put("error", e.message ?: "Update failed")
            newFixedLengthResponse(Response.Status.INTERNAL_ERROR, "application/json", json.toString())
        }
    }

    // ------------------------------------------------------------------
    // Fast Search: InnerTube first, yt-dlp fallback
    // ------------------------------------------------------------------
    private fun handleSearch(query: String): Response {
        val clean = query.trim()
        if (clean.isEmpty()) {
            return newFixedLengthResponse(
                Response.Status.BAD_REQUEST,
                "application/json",
                JSONObject().put("error", "Missing query").toString()
            )
        }

        val cacheKey = clean.lowercase()
        val now = System.currentTimeMillis()
        searchCache[cacheKey]?.let { (cachedJson, ts) ->
            if (now - ts < 10 * 60 * 1000L) {
                return newFixedLengthResponse(Response.Status.OK, "application/json", cachedJson)
            }
        }

        val tracks = try {
            searchInnerTube(clean)
        } catch (e: Exception) {
            Log.w(TAG, "InnerTube search failed, falling back to yt-dlp", e)
            JSONArray()
        }

        val finalTracks = if (tracks.length() > 0) tracks else searchWithYtDlp(clean)
        val payloadStr = JSONObject()
            .put("query", clean)
            .put("tracks", finalTracks)
            .toString()
        if (finalTracks.length() > 0) {
            searchCache[cacheKey] = payloadStr to now
        }
        return newFixedLengthResponse(Response.Status.OK, "application/json", payloadStr)
    }

    private fun searchInnerTube(query: String): JSONArray {
        val bodyJson = JSONObject().apply {
            put("query", query)
            put("context", JSONObject().apply {
                put("client", JSONObject().apply {
                    put("clientName", "WEB")
                    put("clientVersion", "2.20261201.00.00")
                    put("hl", "en")
                    put("gl", "US")
                })
            })
        }
        val req = Request.Builder()
            .url("https://www.youtube.com/youtubei/v1/search?prettyPrint=false")
            .header("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36")
            .post(bodyJson.toString().toRequestBody(JSON_MEDIA))
            .build()

        httpClient.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) return JSONArray()
            val text = resp.body?.string() ?: return JSONArray()
            val root = JSONObject(text)
            val results = JSONArray()
            extractVideoRenderers(root, results, 14)
            return results
        }
    }

    private fun extractVideoRenderers(node: Any?, out: JSONArray, limit: Int) {
        if (node == null || out.length() >= limit) return
        when (node) {
            is JSONObject -> {
                if (node.has("videoRenderer")) {
                    val vr = node.optJSONObject("videoRenderer")
                    val vid = vr?.optString("videoId").orEmpty()
                    if (vid.isNotBlank()) {
                        val title = vr?.optJSONObject("title")?.optJSONArray("runs")
                            ?.optJSONObject(0)?.optString("text") ?: "Untitled Track"
                        val artist = vr?.optJSONObject("ownerText")?.optJSONArray("runs")
                            ?.optJSONObject(0)?.optString("text")
                            ?.replace(" - Topic", "") ?: "Unknown Artist"
                        val durStr = vr?.optJSONObject("lengthText")?.optString("simpleText") ?: "--:--"
                        val durSec = parseDurationSec(durStr)
                        out.put(
                            JSONObject()
                                .put("videoId", vid)
                                .put("title", title)
                                .put("artist", artist)
                                .put("duration", durStr)
                                .put("durationSec", durSec)
                                .put("thumbnail", "https://i.ytimg.com/vi/$vid/hqdefault.jpg")
                        )
                    }
                    return
                }
                val keys = node.keys()
                while (keys.hasNext() && out.length() < limit) {
                    extractVideoRenderers(node.opt(keys.next()), out, limit)
                }
            }
            is JSONArray -> {
                for (i in 0 until node.length()) {
                    if (out.length() >= limit) break
                    extractVideoRenderers(node.opt(i), out, limit)
                }
            }
        }
    }

    private fun parseDurationSec(durStr: String): Int {
        val parts = durStr.split(":").mapNotNull { it.toIntOrNull() }
        return when (parts.size) {
            2 -> parts[0] * 60 + parts[1]
            3 -> parts[0] * 3600 + parts[1] * 60 + parts[2]
            else -> 180
        }
    }

    private fun searchWithYtDlp(clean: String): JSONArray {
        val tracks = JSONArray()
        if (!engineReady) return tracks
        val req = YoutubeDLRequest("ytsearch12:$clean").apply {
            addOption("--flat-playlist")
            addOption("--dump-single-json")
            addOption("--no-warnings")
            addOption("--skip-download")
        }
        val out = YoutubeDL.getInstance().execute(req).out
        val root = JSONObject(out)
        val entries = root.optJSONArray("entries") ?: JSONArray()
        for (i in 0 until entries.length()) {
            val item = entries.optJSONObject(i) ?: continue
            val vid = item.optString("id")
            if (vid.isBlank()) continue
            val durSec = item.optDouble("duration", -1.0)
            val durStr = if (durSec > 0) {
                val total = durSec.toInt()
                "%d:%02d".format(total / 60, total % 60)
            } else "--:--"
            val artist = item.optString("uploader")
                .ifBlank { item.optString("channel") }
                .ifBlank { "Unknown Artist" }
                .replace(" - Topic", "")

            tracks.put(
                JSONObject()
                    .put("videoId", vid)
                    .put("title", item.optString("title", "Untitled Track"))
                    .put("artist", artist)
                    .put("duration", durStr)
                    .put("durationSec", if (durSec > 0) durSec.toInt() else 180)
                    .put("thumbnail", "https://i.ytimg.com/vi/$vid/hqdefault.jpg")
            )
        }
        return tracks
    }

    // ------------------------------------------------------------------
    // 3-Tier Audio Extraction (InnerTube ANDROID_VR/IOS -> yt-dlp -> Cache)
    // ------------------------------------------------------------------
    private fun findCachedAudio(videoId: String): File? {
        return audioCacheDir.listFiles()?.firstOrNull {
            it.isFile && it.name.startsWith("$videoId.") && !it.name.endsWith(".part") && it.length() > 1024
        }
    }

    private fun resolveSingleInnerTubeClient(
        videoId: String,
        clientName: String,
        clientVersion: String,
        ua: String
    ): CachedStream? {
        return try {
            val body = JSONObject().apply {
                put("videoId", videoId)
                put("contentCheckOk", true)
                put("racyCheckOk", true)
                put("context", JSONObject().apply {
                    put("client", JSONObject().apply {
                        put("clientName", clientName)
                        put("clientVersion", clientVersion)
                        put("hl", "en")
                        put("gl", "US")
                        if (clientName == "ANDROID_VR") {
                            put("deviceMake", "Oculus")
                            put("deviceModel", "Quest 3")
                            put("osName", "Android")
                            put("osVersion", "12L")
                            put("androidSdkVersion", 32)
                        } else if (clientName == "IOS") {
                            put("deviceMake", "Apple")
                            put("deviceModel", "iPhone16,2")
                            put("osName", "iPhone")
                            put("osVersion", "18.3.2.22D82")
                        }
                    })
                })
            }

            val req = Request.Builder()
                .url("https://www.youtube.com/youtubei/v1/player?prettyPrint=false")
                .header("User-Agent", ua)
                .header("X-YouTube-Client-Name", if (clientName == "IOS") "5" else "28")
                .header("X-YouTube-Client-Version", clientVersion)
                .post(body.toString().toRequestBody(JSON_MEDIA))
                .build()

            httpClient.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return null
                val raw = resp.body?.string() ?: return null
                val json = JSONObject(raw)
                val streamingData = json.optJSONObject("streamingData") ?: return null

                var bestUrl: String? = null
                var bestMime = "audio/mp4"
                var bestScore = -1

                fun inspectFormats(arr: JSONArray?) {
                    if (arr == null) return
                    for (i in 0 until arr.length()) {
                        val f = arr.optJSONObject(i) ?: continue
                        val url = f.optString("url")
                        if (url.isBlank() || url.contains(".m3u8")) continue
                        val mime = f.optString("mimeType")
                        val bitrate = f.optInt("bitrate", 0)
                        val score = when {
                            mime.startsWith("audio/mp4") -> 3000000 + bitrate
                            mime.startsWith("audio/webm") -> 2000000 + bitrate
                            mime.startsWith("audio/") -> 1500000 + bitrate
                            mime.startsWith("video/mp4") -> 500000 + bitrate
                            else -> -1
                        }
                        if (score > bestScore) {
                            bestScore = score
                            bestUrl = url
                            bestMime = mime.substringBefore(";").ifBlank { "audio/mp4" }
                        }
                    }
                }

                inspectFormats(streamingData.optJSONArray("adaptiveFormats"))
                if (bestUrl == null) inspectFormats(streamingData.optJSONArray("formats"))

                if (!bestUrl.isNullOrBlank()) {
                    CachedStream(bestUrl!!, bestMime, mapOf("User-Agent" to ua), System.currentTimeMillis())
                } else null
            }
        } catch (_: Exception) {
            null
        }
    }

    private fun resolveViaInnerTube(videoId: String): CachedStream? {
        val clients = listOf(
            Triple("ANDROID_VR", "1.60.19", "com.google.android.apps.youtube.vr.oculus/1.60.19 (Linux; U; Android 12L; eureka-user Build/SQ3A.220605.009.A1) gzip"),
            Triple("IOS", "20.10.4", "com.google.ios.youtube/20.10.4 (iPhone16,2; U; CPU iOS 18_3_2 like Mac OS X;)"),
            Triple("ANDROID_TESTSUITE", "1.9", "com.google.android.youtube/1.9 (Linux; U; Android 14) gzip")
        )

        val futures: List<Future<CachedStream?>> = clients.map { (name, ver, ua) ->
            racePool.submit<CachedStream?> { resolveSingleInnerTubeClient(videoId, name, ver, ua) }
        }

        for (f in futures) {
            try {
                val res = f.get(6, TimeUnit.SECONDS)
                if (res != null) {
                    streamCache[videoId] = res
                    futures.forEach { it.cancel(true) }
                    return res
                }
            } catch (_: Exception) {}
        }
        return null
    }

    private fun resolveDirectAudio(videoId: String): CachedStream {
        val now = System.currentTimeMillis()
        streamCache[videoId]?.let {
            if (now - it.timestamp < CACHE_TTL_MS) return it
        }

        // Tier 1: Fast native Kotlin InnerTube (no JS runtime required!)
        resolveViaInnerTube(videoId)?.let { return it }

        // Tier 2: youtubedl-android with 2026 JS-free clients
        if (!engineReady) {
            throw RuntimeException("InnerTube unavailable and yt-dlp engine still initializing")
        }

        val strategies = listOf(
            "youtube:player_client=visionos,android_vr",
            "youtube:player_client=ios_producer,tv_samsung",
            null
        )

        var lastError: Exception? = null
        val url = "https://www.youtube.com/watch?v=$videoId"

        for (extractorArgs in strategies) {
            try {
                val req = YoutubeDLRequest(url).apply {
                    addOption("-f", "bestaudio[ext=m4a]/bestaudio/best/18")
                    addOption("--dump-single-json")
                    addOption("--no-playlist")
                    addOption("--no-warnings")
                    if (extractorArgs != null) {
                        addOption("--extractor-args", extractorArgs)
                    }
                }
                val infoJson = JSONObject(YoutubeDL.getInstance().execute(req).out)
                val streamUrl = infoJson.optString("url")
                if (streamUrl.isNotBlank() && !streamUrl.contains(".m3u8")) {
                    val ext = infoJson.optString("ext", "m4a")
                    val mime = when (ext) {
                        "m4a", "mp4" -> "audio/mp4"
                        "webm" -> "audio/webm"
                        else -> "audio/mpeg"
                    }
                    val headersMap = mutableMapOf<String, String>()
                    val hdrObj = infoJson.optJSONObject("http_headers")
                    if (hdrObj != null) {
                        val keys = hdrObj.keys()
                        while (keys.hasNext()) {
                            val k = keys.next()
                            headersMap[k] = hdrObj.optString(k)
                        }
                    }
                    val cached = CachedStream(streamUrl, mime, headersMap, now)
                    streamCache[videoId] = cached
                    return cached
                }
            } catch (e: Exception) {
                lastError = e
            }
        }
        throw RuntimeException("Stream resolve failed: ${lastError?.message}")
    }

    private fun downloadToCache(videoId: String): File {
        findCachedAudio(videoId)?.let { return it }
        val url = "https://www.youtube.com/watch?v=$videoId"
        val req = YoutubeDLRequest(url).apply {
            addOption("-f", "bestaudio[ext=m4a]/bestaudio/best/18")
            addOption("--extractor-args", "youtube:player_client=visionos,android_vr,tv_samsung")
            addOption("--no-playlist")
            addOption("--no-warnings")
            addOption("-o", File(audioCacheDir, "$videoId.%(ext)s").absolutePath)
        }
        YoutubeDL.getInstance().execute(req)
        return findCachedAudio(videoId)
            ?: throw RuntimeException("Local cache download produced no audio file.")
    }

    private fun probeStreamUrl(url: String, headers: Map<String, String>): Boolean {
        return try {
            val rb = Request.Builder()
                .url(url)
                .header("Range", "bytes=0-1023")
            headers.forEach { (k, v) -> if (v.isNotBlank()) rb.header(k, v) }
            httpClient.newCall(rb.build()).execute().use { resp ->
                val ct = resp.header("Content-Type").orEmpty().lowercase()
                resp.isSuccessful && !ct.contains("text/html") && !ct.contains("mpegurl")
            }
        } catch (_: Exception) {
            false
        }
    }

    // Fast non-blocking prefetch for next track in queue
    fun prefetch(videoId: String) {
        val cleanId = videoId.substringBefore("?")
        if (findCachedAudio(cleanId) != null) return
        val now = System.currentTimeMillis()
        streamCache[cleanId]?.let { if (now - it.timestamp < CACHE_TTL_MS) return }
        try {
            resolveDirectAudio(cleanId)
        } catch (_: Exception) {}
    }

    // Instant target resolution without extra blocking probe round-trip
    fun resolvePlayableTarget(videoId: String): Pair<String, Map<String, String>> {
        val cleanId = videoId.substringBefore("?")
        findCachedAudio(cleanId)?.let { return it.absolutePath to emptyMap() }

        try {
            resolveDirectAudio(cleanId)
            return "http://127.0.0.1:8000/api/stream/$cleanId" to emptyMap()
        } catch (e: Exception) {
            Log.w(TAG, "Direct resolve failed for $cleanId, trying local cache download", e)
        }

        val cachedFile = downloadToCache(cleanId)
        return cachedFile.absolutePath to emptyMap()
    }

    fun downloadToCachePublic(videoId: String): String {
        val cleanId = videoId.substringBefore("?")
        streamCache.remove(cleanId)
        return downloadToCache(cleanId).absolutePath
    }

    private fun handleResolve(videoId: String): Response {
        val (target, headers) = resolvePlayableTarget(videoId)
        val hdrJson = JSONObject()
        headers.forEach { (k, v) -> hdrJson.put(k, v) }
        val json = JSONObject()
            .put("ok", true)
            .put("url", target)
            .put("headers", hdrJson)
        return newFixedLengthResponse(Response.Status.OK, "application/json", json.toString())
    }

    private fun handleStream(videoId: String, session: IHTTPSession): Response {
        val cleanId = videoId.substringBefore("?")
        val rangeHeader = session.headers["range"]

        findCachedAudio(cleanId)?.let { return serveLocalFile(it, rangeHeader) }

        try {
            val resolved = resolveDirectAudio(cleanId)
            val reqBuilder = Request.Builder().url(resolved.url)
            resolved.headers.forEach { (k, v) ->
                if (v.isNotBlank()) reqBuilder.header(k, v)
            }
            if (!rangeHeader.isNullOrBlank()) {
                reqBuilder.header("Range", rangeHeader)
            }

            val upstream = httpClient.newCall(reqBuilder.build()).execute()
            val contentType = upstream.header("Content-Type") ?: resolved.mime
            if (upstream.isSuccessful && !contentType.contains("mpegurl", ignoreCase = true)) {
                val body = upstream.body
                if (body != null) {
                    val status = if (upstream.code == 206) Response.Status.PARTIAL_CONTENT else Response.Status.OK
                    val contentLen = body.contentLength()
                    val resp = if (contentLen > 0) {
                        newFixedLengthResponse(status, contentType, body.byteStream(), contentLen)
                    } else {
                        newChunkedResponse(status, contentType, body.byteStream())
                    }
                    resp.addHeader("Accept-Ranges", "bytes")
                    upstream.header("Content-Range")?.let { resp.addHeader("Content-Range", it) }
                    return resp
                }
            }
            upstream.close()
            streamCache.remove(cleanId)
        } catch (e: Exception) {
            Log.w(TAG, "Direct proxy failed for $cleanId, falling back to cache", e)
            streamCache.remove(cleanId)
        }

        val cachedFile = downloadToCache(cleanId)
        return serveLocalFile(cachedFile, rangeHeader)
    }

    private fun serveLocalFile(file: File, rangeHeader: String?): Response {
        val fileLen = file.length()
        val mime = when (file.extension.lowercase()) {
            "m4a", "mp4" -> "audio/mp4"
            "webm" -> "audio/webm"
            "mp3" -> "audio/mpeg"
            else -> "audio/mp4"
        }

        if (rangeHeader != null && rangeHeader.startsWith("bytes=")) {
            val parts = rangeHeader.removePrefix("bytes=").split("-")
            val start = parts.getOrNull(0)?.toLongOrNull() ?: 0L
            val end = (parts.getOrNull(1)?.toLongOrNull() ?: (fileLen - 1)).coerceAtMost(fileLen - 1)
            val chunkLen = (end - start + 1).coerceAtLeast(1)
            val fis = FileInputStream(file)
            fis.skip(start)
            val bounded = BoundedInputStream(fis, chunkLen)
            val resp = newFixedLengthResponse(Response.Status.PARTIAL_CONTENT, mime, bounded, chunkLen)
            resp.addHeader("Accept-Ranges", "bytes")
            resp.addHeader("Content-Range", "bytes $start-$end/$fileLen")
            return resp
        }

        val resp = newFixedLengthResponse(Response.Status.OK, mime, FileInputStream(file), fileLen)
        resp.addHeader("Accept-Ranges", "bytes")
        return resp
    }

    private class BoundedInputStream(
        private val delegate: InputStream,
        private var remaining: Long
    ) : InputStream() {
        override fun read(): Int {
            if (remaining <= 0) return -1
            val b = delegate.read()
            if (b != -1) remaining--
            return b
        }

        override fun read(b: ByteArray, off: Int, len: Int): Int {
            if (remaining <= 0) return -1
            val toRead = minOf(len.toLong(), remaining).toInt()
            val count = delegate.read(b, off, toRead)
            if (count > 0) remaining -= count
            return count
        }

        override fun close() = delegate.close()
    }
}
