package com.voicetrace.android

import android.content.Context
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.OutputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.URLDecoder
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicInteger
import kotlin.math.roundToInt

object LocalServer {
    @Volatile var port: Int = 0
        private set
    private var serverSocket: ServerSocket? = null
    private var appContext: Context? = null
    private val pool = Executors.newCachedThreadPool()
    private val lock = Any()

    fun start(ctx: Context) {
        synchronized(lock) {
            if (serverSocket != null) return
            appContext = ctx.applicationContext
            val ss = ServerSocket(0, 64, InetAddress.getByName("127.0.0.1"))
            serverSocket = ss
            port = ss.localPort
            Thread({
                while (!ss.isClosed) {
                    try {
                        val client = ss.accept()
                        client.tcpNoDelay = true
                        pool.execute { handleClient(client) }
                    } catch (e: Exception) {
                        if (!ss.isClosed) Log.w("LocalServer", "accept: ${e.message}")
                    }
                }
            }, "vt-http-accept").start()
        }
    }

    fun baseUrl(): String = "http://127.0.0.1:$port"

    private fun handleClient(socket: Socket) {
        try {
            socket.soTimeout = 60000
            val input = BufferedInputStream(socket.getInputStream())
            val output = socket.getOutputStream()
            val requestLine = readLine(input) ?: return
            val parts = requestLine.split(" ")
            if (parts.size < 2) return
            val method = parts[0].uppercase()
            val rawTarget = parts[1]
            val path = rawTarget.substringBefore("?")
            val query = parseQuery(rawTarget.substringAfter("?", ""))
            val headers = HashMap<String, String>()
            while (true) {
                val line = readLine(input) ?: break
                if (line.isEmpty()) break
                val idx = line.indexOf(':')
                if (idx > 0) headers[line.substring(0, idx).trim().lowercase()] = line.substring(idx + 1).trim()
            }
            if (path == "/ws/mic" && headers["upgrade"]?.lowercase() == "websocket") {
                val key = headers["sec-websocket-key"]
                if (key.isNullOrBlank()) { socket.close(); return }
                val ws = WsSession(socket, input, output)
                ws.handshake(key)
                CaptureController.addWs(ws)
                ws.readLoop { text -> onWsText(ws, text) }
                CaptureController.removeWs(ws)
                return
            }
            val contentLength = headers["content-length"]?.toIntOrNull() ?: 0
            val body = if (contentLength > 0) {
                if (contentLength > 320 * 1024 * 1024) {
                    sendJson(output, 413, JSONObject().put("detail", "文件过大（上限 320MB）"))
                    return
                }
                val buf = ByteArray(contentLength)
                var off = 0
                while (off < contentLength) {
                    val r = input.read(buf, off, contentLength - off)
                    if (r < 0) break
                    off += r
                }
                buf
            } else ByteArray(0)
            route(socket, method, path, query, headers, body, output)
        } catch (e: Exception) {
            Log.w("LocalServer", "client error: ${e.message}")
        } finally {
            try { if (!socket.isClosed) socket.close() } catch (_: Exception) {}
        }
    }

    private fun onWsText(ws: WsSession, text: String) {
        try {
            val obj = JSONObject(text)
            when (obj.optString("type")) {
                "start" -> {
                    val source = if (obj.optString("source") == "playback") CaptureSource.PLAYBACK else CaptureSource.MIC
                    CaptureController.startFromStore(source, ws)
                }
                "stop" -> CaptureController.stopFromUi()
                "pause" -> CaptureController.setPaused(true)
                "resume" -> CaptureController.setPaused(false)
                "toggle_pause" -> CaptureController.togglePaused()
                "ping" -> ws.sendText("""{"type":"pong"}""")
            }
        } catch (e: Exception) {
            Log.w("LocalServer", "ws text: ${e.message}")
        }
    }

    private fun route(
        socket: Socket, method: String, path: String, query: Map<String, String>,
        headers: Map<String, String>, body: ByteArray, output: OutputStream,
    ) {
        val ctx = appContext ?: return
        try {
            when {
                path == "/api/health" && method == "GET" -> {
                    sendJson(output, 200, JSONObject()
                        .put("edition", "full")
                        .put("version", AppUpdater.VERSION_NAME)
                        .put("version_code", AppUpdater.VERSION_CODE)
                        .put("android", true)
                        .put("models", ModelEngine.flagshipFilesPresent()))
                    return
                }
                path == "/api/update/status" && method == "GET" -> {
                    sendJson(output, 200, AppUpdater.statusJson())
                    return
                }
                path == "/api/update/check" && method == "POST" -> {
                    val force = query["force"] != "0"
                    AppUpdater.checkAsync(ctx, force = force)
                    sendJson(output, 200, AppUpdater.statusJson())
                    return
                }
                path == "/api/update/download" && method == "POST" -> {
                    val r = AppUpdater.downloadAsync(ctx)
                    sendJson(output, if (r.optBoolean("ok", true)) 200 else 409, r)
                    return
                }
                path == "/api/update/cancel" && method == "POST" -> {
                    AppUpdater.cancelDownloadAsync()
                    sendJson(output, 200, AppUpdater.statusJson())
                    return
                }
                path == "/api/update/install" && method == "POST" -> {
                    val res = MainActivity.instance?.installUpdateApk()
                        ?: JSONObject().put("ok", false).put("detail", "请先回到 APP 主界面再点安装更新")
                    sendJson(output, 200, res)
                    return
                }
                path == "/api/float/clips" && method == "GET" -> {
                    sendJson(output, 200, clipsListJson())
                    return
                }
                path == "/api/float/clips" && method == "POST" -> {
                    val ct = headers["content-type"] ?: ""
                    val parts = parseMultipart(body, ct)
                    val filePart = parts.firstOrNull { it.filename != null && (it.name == "file" || it.data.isNotEmpty()) }
                    if (filePart == null) {
                        sendJson(output, 400, JSONObject().put("detail", "缺少音频文件"))
                        return
                    }
                    val name = sanitizeClipName(filePart.filename ?: "clip_${System.currentTimeMillis()}.wav")
                    val target = File(AppPaths.clipsDir, name)
                    target.writeBytes(filePart.data)
                    sendJson(output, 200, JSONObject().put("ok", true).put("name", name).put("size", target.length()))
                    return
                }
                path == "/api/float/clips/open" && method == "POST" -> {
                    MainActivity.instance?.let { act -> act.runOnUiThread { act.openClipsFolder() } }
                    sendJson(output, 200, JSONObject().put("ok", true).put("path", AppPaths.clipsDir.absolutePath))
                    return
                }
                path.startsWith("/api/float/clips/") && method == "GET" -> {
                    val name = decodeName(path.removePrefix("/api/float/clips/"))
                    val f = File(AppPaths.clipsDir, name)
                    if (!f.exists() || !f.isFile) { sendJson(output, 404, JSONObject().put("detail", "录音不存在")); return }
                    sendBytes(output, 200, "audio/wav", f.readBytes())
                    return
                }
                path == "/api/analysis" && method == "POST" -> {
                    val ct = headers["content-type"] ?: ""
                    if (ct.contains("application/json")) {
                        val obj = JSONObject(String(body, Charsets.UTF_8))
                        val clip = obj.optString("clip")
                        val f = File(AppPaths.clipsDir, sanitizeClipName(clip))
                        if (!f.exists()) { sendJson(output, 404, JSONObject().put("detail", "录音不存在")); return }
                        val jobId = AnalysisJobs.start(f, "录音档案 · $clip")
                        sendJson(output, 200, JSONObject().put("job_id", jobId))
                    } else {
                        val parts = parseMultipart(body, ct)
                        val part = parts.firstOrNull { it.filename != null } ?: parts.firstOrNull()
                        if (part == null || part.data.isEmpty()) { sendJson(output, 400, JSONObject().put("detail", "未收到文件")); return }
                        val safe = File(part.filename ?: "upload.bin").name.replace(Regex("[^A-Za-z0-9._\\-\\u4e00-\\u9fa5]"), "_")
                        val saved = File(AppPaths.uploadsDir, "an_${System.currentTimeMillis()}_$safe")
                        saved.writeBytes(part.data)
                        val jobId = AnalysisJobs.start(saved, part.filename ?: saved.name)
                        sendJson(output, 200, JSONObject().put("job_id", jobId).put("name", part.filename ?: saved.name))
                    }
                    return
                }
                path == "/api/analysis/status" && method == "GET" -> {
                    val jid = query["id"] ?: ""
                    val st = AnalysisJobs.status(jid)
                    if (st == null) sendJson(output, 404, JSONObject().put("detail", "任务不存在")) else sendJson(output, 200, st)
                    return
                }
                path == "/api/same-song" && method == "POST" -> {
                    val parts = parseMultipart(body, headers["content-type"] ?: "")
                    val a = parts.firstOrNull { it.name == "file_a" } ?: parts.getOrNull(0)
                    val b = parts.firstOrNull { it.name == "file_b" } ?: parts.getOrNull(1)
                    if (a == null || b == null) { sendJson(output, 400, JSONObject().put("detail", "需要两段音频")); return }
                    val ts = System.currentTimeMillis()
                    val fa = File(AppPaths.uploadsDir, "ss_a_${ts}_${File(a.filename ?: "a.wav").name}")
                    val fb = File(AppPaths.uploadsDir, "ss_b_${ts}_${File(b.filename ?: "b.wav").name}")
                    fa.writeBytes(a.data); fb.writeBytes(b.data)
                    val jobId = SameSongJobs.start(fa, a.filename ?: "版本 A", fb, b.filename ?: "版本 B")
                    sendJson(output, 200, JSONObject().put("job_id", jobId))
                    return
                }
                path == "/api/same-song/status" && method == "GET" -> {
                    val jid = query["id"] ?: ""
                    val st = SameSongJobs.status(jid)
                    if (st == null) sendJson(output, 404, JSONObject().put("detail", "任务不存在")) else sendJson(output, 200, st)
                    return
                }
                path == "/api/models/status" && method == "GET" -> {
                    val arr = JSONArray()
                    for (m in ModelEngine.status()) {
                        arr.put(JSONObject().put("key", m.key).put("label", m.label).put("file", m.file)
                            .put("installed", m.installed).put("bytes", m.bytes))
                    }
                    val st = ModelEngine.status()
                    val readyCount = st.count { it.installed }
                    sendJson(output, 200, JSONObject().put("models", arr)
                        .put("dir", AppPaths.modelsDir.absolutePath)
                        .put("flagship_ready", ModelEngine.flagshipFilesPresent())
                        .put("bundled_total", st.size)
                        .put("ready_count", readyCount)
                        .put("preparing", ModelEngine.provisioning)
                        .put("preparing_message", ModelEngine.provisioningMessage))
                    return
                }
                method == "OPTIONS" -> {
                    sendEmpty(output, 204); return
                }
                else -> {
                    serveStatic(ctx, path, output)
                    return
                }
            }
        } catch (e: Exception) {
            Log.e("LocalServer", "route $path failed: ${e.stackTraceToString().take(600)}")
            try { sendJson(output, 500, JSONObject().put("detail", e.message ?: "服务错误")) } catch (_: Exception) {}
        }
    }

    private fun serveStatic(ctx: Context, path: String, output: OutputStream) {
        val rel = when {
            path == "/" || path == "/float" || path == "/index.html" -> "www/float.html"
            path.startsWith("/static/") -> "www" + path
            path.startsWith("/assets/") -> "www/static" + path
            path == "/favicon.ico" -> "www/static/assets/favicon-32.png"
            else -> "www" + path
        }
        if (rel.contains("..")) { sendJson(output, 403, JSONObject().put("detail", "forbidden")); return }
        val bytes = try { ctx.assets.open(rel).use { it.readBytes() } } catch (e: Exception) { null }
        if (bytes == null) { sendText(output, 404, "Not found: $path"); return }
        val mime = when {
            rel.endsWith(".html") -> "text/html; charset=utf-8"
            rel.endsWith(".css") -> "text/css; charset=utf-8"
            rel.endsWith(".js") -> "application/javascript; charset=utf-8"
            rel.endsWith(".png") -> "image/png"
            rel.endsWith(".svg") -> "image/svg+xml"
            rel.endsWith(".json") -> "application/json"
            else -> "application/octet-stream"
        }
        sendBytes(output, 200, mime, bytes)
    }

    private fun clipsListJson(): JSONObject {
        val arr = JSONArray()
        val files = AppPaths.clipsDir.listFiles { f -> f.isFile && f.name.lowercase().endsWith(".wav") }
            ?.sortedByDescending { it.lastModified() } ?: emptyList()
        for (f in files) {
            val (dur, _) = wavInfo(f)
            val d = Date(f.lastModified())
            val item = JSONObject()
                .put("name", f.name)
                .put("size", f.length())
                .put("duration_s", dur)
                .put("created_at", SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.CHINA).format(d))
                .put("url", "/api/float/clips/" + java.net.URLEncoder.encode(f.name, "UTF-8").replace("+", "%20"))
            // 区间测假录音会带一个同名 .json 旁注文件（score/verdict），档案列表直接展示分数
            try {
                val metaFile = File(f.absolutePath + ".json")
                if (metaFile.isFile) {
                    val meta = JSONObject(metaFile.readText())
                    if (meta.optString("type") == "interval") {
                        item.put("kind", "interval")
                        item.put("interval_pct", meta.optDouble("interval_pct", 0.0))
                        item.put("verdict", meta.optString("verdict"))
                    }
                }
            } catch (_: Throwable) {}
            arr.put(item)
        }
        return JSONObject().put("clips", arr).put("profile", "full")
    }

    fun wavInfo(f: File): Pair<Double, Int> {
        try {
            val bytes = f.readBytes()
            if (bytes.size < 44) return 0.0 to 16000
            var byteRate = 32000
            var sr = 16000
            var p = 12
            while (p + 8 <= bytes.size) {
                val id = String(bytes, p, 4, Charsets.US_ASCII)
                val size = le32(bytes, p + 4)
                if (id == "fmt " && p + 16 <= bytes.size) {
                    sr = le16(bytes, p + 12)
                    byteRate = le32(bytes, p + 16).let { if (it > 0) it else sr * 2 }
                } else if (id == "data") {
                    val dataLen = size.coerceAtMost(bytes.size - p - 8).coerceAtLeast(0)
                    val dur = if (byteRate > 0) dataLen.toDouble() / byteRate else 0.0
                    return dur to sr
                }
                p += 8 + size + (size and 1)
            }
        } catch (_: Exception) {}
        return 0.0 to 16000
    }

    private fun le16(b: ByteArray, p: Int): Int = (b[p].toInt() and 0xFF) or ((b[p + 1].toInt() and 0xFF) shl 8)
    private fun le32(b: ByteArray, p: Int): Int = (b[p].toInt() and 0xFF) or ((b[p + 1].toInt() and 0xFF) shl 8) or
        ((b[p + 2].toInt() and 0xFF) shl 16) or ((b[p + 3].toInt() and 0xFF) shl 24)

    private fun sanitizeClipName(input: String): String {
        var name = input.replace("\\", "/").substringAfterLast('/')
        name = name.replace(Regex("[\\r\\n\\u0000]"), "_").trim()
        if (name.isEmpty() || name == "." || name == "..") name = "clip_${System.currentTimeMillis()}.wav"
        if (!name.lowercase().endsWith(".wav")) name += ".wav"
        return name.take(120)
    }

    private fun decodeName(segment: String): String {
        val decoded = URLDecoder.decode(segment, "UTF-8").replace("\\", "/").substringAfterLast('/')
        return decoded.replace("..", "_")
    }

    private fun parseQuery(q: String): Map<String, String> {
        if (q.isEmpty()) return emptyMap()
        val out = HashMap<String, String>()
        for (kv in q.split("&")) {
            val i = kv.indexOf('=')
            if (i > 0) out[URLDecoder.decode(kv.substring(0, i), "UTF-8")] = URLDecoder.decode(kv.substring(i + 1), "UTF-8")
        }
        return out
    }

    private fun readLine(input: BufferedInputStream): String? {
        val bos = ByteArrayOutputStream()
        var prev = -1
        while (true) {
            val b = input.read()
            if (b < 0) return if (bos.size() == 0) null else bos.toString("ISO-8859-1")
            if (b == '\n'.code) {
                val s = bos.toString("ISO-8859-1")
                return s.removeSuffix("\r")
            }
            bos.write(b)
            prev = b
        }
    }

    data class FormPart(val name: String, val filename: String?, val data: ByteArray)

    private fun parseMultipart(body: ByteArray, contentType: String): List<FormPart> {
        val m = Regex("boundary=(?:\"([^\"]+)\"|([^;\\s]+))").find(contentType) ?: return emptyList()
        val boundary = m.groupValues[1].ifEmpty { m.groupValues[2] }
        val delim = "--$boundary".toByteArray(Charsets.ISO_8859_1)
        val out = ArrayList<FormPart>()
        var start = indexOf(body, delim, 0)
        while (start >= 0) {
            var p = start + delim.size
            if (p + 2 <= body.size && body[p] == '-'.code.toByte() && body[p + 1] == '-'.code.toByte()) break
            if (p + 2 <= body.size && body[p] == '\r'.code.toByte() && body[p + 1] == '\n'.code.toByte()) p += 2
            val next = indexOf(body, delim, p)
            if (next < 0) break
            var end = next
            if (end >= 2 && body[end - 1] == '\n'.code.toByte() && body[end - 2] == '\r'.code.toByte()) end -= 2
            val headerEnd = indexOf(body, "\r\n\r\n".toByteArray(), p, end)
            if (headerEnd >= 0) {
                val headerStr = String(body, p, headerEnd - p, Charsets.UTF_8)
                val dataStart = headerEnd + 4
                val data = if (dataStart <= end) body.copyOfRange(dataStart, end) else ByteArray(0)
                val name = Regex("name=\"([^\"]*)\"").find(headerStr)?.groupValues?.get(1) ?: ""
                val fn = Regex("filename=\"([^\"]*)\"").find(headerStr)?.groupValues?.get(1)
                out.add(FormPart(name, fn, data))
            }
            start = next
        }
        return out
    }

    private fun indexOf(hay: ByteArray, needle: ByteArray, from: Int, to: Int = hay.size): Int {
        if (needle.isEmpty() || from < 0) return 0
        val last = to - needle.size
        var i = from
        outer@ while (i <= last) {
            var j = 0
            while (j < needle.size) {
                if (hay[i + j] != needle[j]) { i++; continue@outer }
                j++
            }
            return i
        }
        return -1
    }

    private fun sendJson(output: OutputStream, code: Int, obj: JSONObject) {
        sendBytes(output, code, "application/json; charset=utf-8", obj.toString().toByteArray(Charsets.UTF_8))
    }

    private fun sendText(output: OutputStream, code: Int, text: String) {
        sendBytes(output, code, "text/plain; charset=utf-8", text.toByteArray(Charsets.UTF_8))
    }

    private fun sendEmpty(output: OutputStream, code: Int) {
        val reason = if (code == 204) "No Content" else "OK"
        val head = "HTTP/1.1 $code $reason\r\nAccess-Control-Allow-Origin: *\r\nAccess-Control-Allow-Methods: GET,POST,OPTIONS\r\nAccess-Control-Allow-Headers: Content-Type\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        output.write(head.toByteArray(Charsets.US_ASCII)); output.flush()
    }

    private fun sendBytes(output: OutputStream, code: Int, mime: String, data: ByteArray) {
        val reason = when (code) { 200 -> "OK"; 400 -> "Bad Request"; 403 -> "Forbidden"; 404 -> "Not Found"; 413 -> "Payload Too Large"; 500 -> "Internal Server Error"; else -> "OK" }
        val head = "HTTP/1.1 $code $reason\r\n" +
            "Content-Type: $mime\r\n" +
            "Content-Length: ${data.size}\r\n" +
            "Cache-Control: no-store\r\n" +
            "Access-Control-Allow-Origin: *\r\n" +
            "Connection: close\r\n\r\n"
        output.write(head.toByteArray(Charsets.US_ASCII))
        output.write(data)
        output.flush()
    }
}
