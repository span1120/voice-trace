package com.voicetrace.android

import android.content.Context
import android.content.SharedPreferences
import android.os.StatFs
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest
import java.util.Locale
import java.util.concurrent.Executors

/**
 * 安卓端应用自更新：检查 GitHub Releases 中带 APK 附件的最高版本，
 * 下载并强制校验 SHA-256，校验通过后交给 MainActivity 调起系统安装器。
 * 自动检查：启动后一次 + 每 6 小时一次；只提示/准备更新，安装始终由用户在系统界面确认。
 */
object AppUpdater {
    const val VERSION_NAME = "1.55.0-android"
    const val VERSION_CODE = 15500

    private const val TAG = "AppUpdater"
    private const val PREFS = "vt_app_updater"
    private const val KEY_LAST_CHECK = "last_check_ms"
    private const val KEY_CANDIDATE = "candidate_json"
    private const val KEY_DOWNLOADED_VERSION = "downloaded_version"
    private const val KEY_DOWNLOADED_SHA = "downloaded_sha"
    private const val API_URL = "https://api.github.com/repos/span1120/voice-trace/releases?per_page=20"
    private const val USER_AGENT = "VoiceTrace-Android/$VERSION_NAME"
    private const val AUTO_INTERVAL_MS = 6 * 60 * 60 * 1000L
    private const val CONNECT_TIMEOUT_MS = 15000
    private const val READ_TIMEOUT_MS = 30000
    private const val UPDATE_DIR = "updates"
    private const val UPDATE_FILE = "VoiceTrace-Android-update.apk"
    private const val MAX_APK_BYTES = 1_800_000_000L
    private const val BUFFER_BYTES = 256 * 1024

    private lateinit var appCtx: Context
    private val lock = Any()
    private val exec = Executors.newSingleThreadExecutor { r ->
        Thread(r, "vt-app-updater").apply { isDaemon = true }
    }

    @Volatile private var checking = false
    @Volatile private var downloading = false
    @Volatile private var cancelFlag = false
    @Volatile private var state = "idle"
    @Volatile private var message = ""
    @Volatile private var lastError = ""
    @Volatile private var lastCheckedAt = 0L
    @Volatile private var candidate: JSONObject? = null
    @Volatile private var downloadedBytes = 0L
    @Volatile private var totalBytes = 0L
    @Volatile private var progressPct = 0

    fun init(ctx: Context) {
        appCtx = ctx.applicationContext
        val p = prefs()
        lastCheckedAt = p.getLong(KEY_LAST_CHECK, 0L)
        candidate = try {
            p.getString(KEY_CANDIDATE, "")?.takeIf { it.isNotBlank() }?.let { JSONObject(it) }
        } catch (_: Exception) { null }
        val dir = File(appCtx.filesDir, UPDATE_DIR)
        try {
            dir.listFiles { f -> f.name.endsWith(".part") }?.forEach { it.delete() }
        } catch (_: Exception) {}
        val cand = candidate
        if (cand != null && compareVersions(cand.optString("version"), VERSION_NAME) > 0) {
            val f = updateFile(appCtx)
            val sha = cand.optString("sha256")
            val dlVer = p.getString(KEY_DOWNLOADED_VERSION, "") ?: ""
            val dlSha = p.getString(KEY_DOWNLOADED_SHA, "") ?: ""
            if (dlVer == cand.optString("version") && dlSha == sha && f.isFile && f.length() > 0) {
                state = "ready"
                downloadedBytes = f.length()
                totalBytes = maxOf(cand.optLong("size", 0L), f.length())
                progressPct = 100
                message = "更新包已下载并通过 SHA-256 校验，点「安装更新」"
            } else {
                state = if (lastCheckedAt > 0) "available" else "idle"
                message = if (lastCheckedAt > 0) "发现新版本 v${cand.optString("version")}" else ""
            }
        } else {
            state = if (lastCheckedAt > 0) "up_to_date" else "idle"
            if (lastCheckedAt > 0) {
                val lv = cand?.optString("version").orEmpty()
                message = if (lv.isNotBlank() && compareVersions(lv, VERSION_NAME) < 0) {
                    "当前已是最新版本（$VERSION_NAME）"
                } else "当前已是最新版本（$VERSION_NAME）"
            }
            // 清掉旧版本升级后遗留的更新包
            val f = updateFile(appCtx)
            val dlVer = p.getString(KEY_DOWNLOADED_VERSION, "") ?: ""
            if (f.exists() && (dlVer.isBlank() || compareVersions(dlVer, VERSION_NAME) <= 0)) {
                try { f.delete() } catch (_: Exception) {}
                p.edit().remove(KEY_DOWNLOADED_VERSION).remove(KEY_DOWNLOADED_SHA).apply()
            }
        }
    }

    private fun prefs(): SharedPreferences = appCtx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun updateFile(ctx: Context): File = File(File(ctx.filesDir, UPDATE_DIR), UPDATE_FILE)

    private fun updateDir(ctx: Context): File = File(ctx.filesDir, UPDATE_DIR).apply { if (!exists()) mkdirs() }

    fun autoCheckAsync(ctx: Context) {
        val now = System.currentTimeMillis()
        if (checking || downloading) return
        synchronized(lock) {
            if (state == "ready") return
            if (lastCheckedAt > 0 && now - lastCheckedAt < AUTO_INTERVAL_MS) return
        }
        checkAsync(ctx, force = false)
    }

    fun checkAsync(ctx: Context, force: Boolean): JSONObject {
        if (!::appCtx.isInitialized) init(ctx)
        synchronized(lock) {
            if (checking || downloading) return statusJson()
            if (state == "ready") return statusJson()
            val now = System.currentTimeMillis()
            if (!force && lastCheckedAt > 0 && now - lastCheckedAt < AUTO_INTERVAL_MS && state != "idle") {
                return statusJson()
            }
            checking = true
            state = "checking"
            lastError = ""
            message = "正在检查最新版本…"
        }
        exec.execute {
            try {
                doCheck()
            } catch (e: Exception) {
                Log.w(TAG, "check failed: ${e.message}")
                synchronized(lock) {
                    lastError = "检查更新失败：${e.message ?: "网络不可用"}"
                    message = lastError
                    state = if (candidateHasNewer()) "available" else if (lastCheckedAt > 0) "up_to_date" else "error"
                }
            } finally {
                checking = false
            }
        }
        return statusJson()
    }

    fun downloadAsync(ctx: Context): JSONObject {
        if (!::appCtx.isInitialized) init(ctx)
        val cand = candidate
        synchronized(lock) {
            if (downloading) return statusJson().put("ok", true)
            if (cand == null || compareVersions(cand.optString("version"), VERSION_NAME) <= 0) {
                return statusJson().put("ok", false).put("detail", "当前没有可下载的新版本，请先检查更新")
            }
            if (state == "ready" && updateFile(ctx).isFile) return statusJson().put("ok", true)
            val url = cand.optString("url")
            val sha = cand.optString("sha256").lowercase(Locale.US)
            if (url.isBlank()) return statusJson().put("ok", false).put("detail", "更新地址为空")
            if (sha.length != 64) return statusJson().put("ok", false).put("detail", "发布页缺少 SHA-256 校验文件，已拒绝自动下载；请打开发布页手动下载")
            val need = cand.optLong("size", 0L)
            val avail = try { StatFs(ctx.filesDir.absolutePath).availableBytes } catch (_: Exception) { Long.MAX_VALUE }
            val reserve = 220L * 1024 * 1024
            if (need > 0 && avail < need + reserve) {
                lastError = "存储空间不足：更新包约 ${fmtBytes(need)}，建议至少预留 ${fmtBytes(need + reserve)}，当前可用 ${fmtBytes(avail)}"
                message = lastError
                state = "available"
                return statusJson().put("ok", false).put("detail", lastError)
            }
            downloading = true
            cancelFlag = false
            state = "downloading"
            lastError = ""
            message = "正在下载更新包（${fmtBytes(need)}）…"
            downloadedBytes = 0L
            totalBytes = need
            progressPct = 0
        }
        exec.execute {
            try { doDownload(ctx.applicationContext, cand!!) }
            catch (e: Exception) {
                Log.w(TAG, "download failed: ${e.message}")
                synchronized(lock) {
                    lastError = "下载失败：${e.message ?: "网络错误"}"
                    message = lastError
                    state = if (cancelFlag) "available" else "error"
                }
            } finally {
                downloading = false
                cancelFlag = false
            }
        }
        return statusJson().put("ok", true)
    }

    fun cancelDownloadAsync() {
        if (downloading) {
            cancelFlag = true
            synchronized(lock) { message = "正在取消下载…" }
        }
    }

    fun statusJson(): JSONObject = synchronized(lock) {
        val cand = candidate
        val latest = cand?.optString("version").orEmpty()
        val newer = cand != null && compareVersions(latest, VERSION_NAME) > 0
        val readyFile = if (::appCtx.isInitialized) updateFile(appCtx) else null
        val fileReady = state == "ready" && readyFile != null && readyFile.isFile
        val p = if (::appCtx.isInitialized) prefs() else null
        JSONObject()
            .put("current_version", VERSION_NAME)
            .put("current_code", VERSION_CODE)
            .put("version", VERSION_NAME)
            .put("state", state)
            .put("latest_version", latest.ifBlank { if (state == "up_to_date") VERSION_NAME else "" })
            .put("available", newer)
            .put("downloading", downloading)
            .put("progress", progressPct)
            .put("downloaded_bytes", downloadedBytes)
            .put("total_bytes", totalBytes)
            .put("asset_name", cand?.optString("asset_name").orEmpty())
            .put("asset_size", cand?.optLong("size", 0L) ?: 0L)
            .put("sha256", cand?.optString("sha256").orEmpty())
            .put("release_tag", cand?.optString("tag").orEmpty())
            .put("release_url", cand?.optString("release_url").orEmpty())
            .put("published_at", cand?.optString("published_at").orEmpty())
            .put("notes", cand?.optString("notes").orEmpty().take(3500))
            .put("last_checked_at", lastCheckedAt)
            .put("checked_at", lastCheckedAt)
            .put("source", "github")
            .put("auto_interval_hours", 6)
            .put("auto_update", true)
            .put("can_install", fileReady)
            .put("download_ready", fileReady)
            .put("file_size", if (readyFile != null && readyFile.isFile) readyFile.length() else 0L)
            .put("downloaded_version", p?.getString(KEY_DOWNLOADED_VERSION, "").orEmpty())
            .put("error", lastError)
            .put("detail", lastError)
            .put("message", message)
    }

    private fun candidateHasNewer(): Boolean {
        val c = candidate ?: return false
        return compareVersions(c.optString("version"), VERSION_NAME) > 0
    }

    // ------------------------------------------------------------------
    // 检查
    // ------------------------------------------------------------------

    private fun doCheck() {
        val releases = fetchReleases()
        var bestStable: JSONObject? = null
        var bestPre: JSONObject? = null
        var newestVersion = ""
        var missingShaVersion = ""
        var newerWithoutApk = ""
        var highestReleaseVersion = ""
        for (i in 0 until releases.length()) {
            val rel = releases.optJSONObject(i) ?: continue
            if (rel.optBoolean("draft", false)) continue
            val tag = rel.optString("tag_name")
            val ver = normalizeVersion(tag).ifBlank { normalizeVersion(rel.optString("name")) }
            if (ver.isBlank()) continue
            if (highestReleaseVersion.isBlank() || compareVersions(ver, highestReleaseVersion) > 0) highestReleaseVersion = ver
            if (newestVersion.isBlank() || compareVersions(ver, newestVersion) > 0) newestVersion = ver
            val assets = rel.optJSONArray("assets") ?: JSONArray()
            val apk = pickApkAsset(assets)
            if (apk != null) {
                val sha = expectedShaFor(apk, assets)
                if (sha.length != 64) {
                    if (missingShaVersion.isBlank() || compareVersions(ver, missingShaVersion) > 0) missingShaVersion = ver
                    continue
                }
                val cand = buildCandidate(rel, ver, apk, sha)
                if (rel.optBoolean("prerelease", false)) {
                    if (bestPre == null || compareVersions(ver, bestPre.optString("version")) > 0) bestPre = cand
                } else {
                    if (bestStable == null || compareVersions(ver, bestStable.optString("version")) > 0) bestStable = cand
                }
            } else if (compareVersions(ver, VERSION_NAME) > 0) {
                if (newerWithoutApk.isBlank() || compareVersions(ver, newerWithoutApk) > 0) newerWithoutApk = ver
            }
        }
        val best = bestStable ?: bestPre
        val now = System.currentTimeMillis()
        synchronized(lock) {
            lastCheckedAt = now
            if (best != null && compareVersions(best.optString("version"), VERSION_NAME) > 0) {
                candidate = best
                val file = updateFile(appCtx)
                val p = prefs()
                val sha = best.optString("sha256")
                val dlVer = p.getString(KEY_DOWNLOADED_VERSION, "") ?: ""
                val dlSha = p.getString(KEY_DOWNLOADED_SHA, "") ?: ""
                if (dlVer == best.optString("version") && dlSha == sha && file.isFile && file.length() > 0) {
                    state = "ready"
                    downloadedBytes = file.length()
                    totalBytes = maxOf(best.optLong("size", 0L), file.length())
                    progressPct = 100
                    message = "更新包已下载并通过 SHA-256 校验，点「安装更新」"
                } else {
                    state = "available"
                    downloadedBytes = 0L
                    totalBytes = best.optLong("size", 0L)
                    progressPct = 0
                    message = "发现新版本 v${best.optString("version")}（当前 $VERSION_NAME）"
                }
                lastError = ""
                p.edit().putLong(KEY_LAST_CHECK, now).putString(KEY_CANDIDATE, best.toString()).apply()
            } else {
                candidate = null
                state = "up_to_date"
                downloadedBytes = 0L
                totalBytes = 0L
                progressPct = 0
                lastError = ""
                val shownLatest = highestReleaseVersion.ifBlank { VERSION_NAME }
                message = when {
                    missingShaVersion.isNotBlank() -> "发现 v$missingShaVersion 的 APK，但发布页缺少 SHA-256 校验文件，已拒绝自动更新；请打开发布页手动下载"
                    newerWithoutApk.isNotBlank() -> "发布页最新 v$newerWithoutApk 尚未提供 Android APK 附件，暂无法自动更新；当前为 v$VERSION_NAME"
                    compareVersions(shownLatest, VERSION_NAME) > 0 -> "发布页最新 v$shownLatest，当前已是最新可用版本（$VERSION_NAME）"
                    else -> "当前已是最新版本（$VERSION_NAME）"
                }
                prefs().edit().putLong(KEY_LAST_CHECK, now).remove(KEY_CANDIDATE).apply()
            }
        }
    }

    private fun fetchReleases(): JSONArray {
        val text = httpGetString(API_URL, 3 * 1024 * 1024)
        return JSONArray(text)
    }

    private fun pickApkAsset(assets: JSONArray): JSONObject? {
        var fallback: JSONObject? = null
        for (i in 0 until assets.length()) {
            val a = assets.optJSONObject(i) ?: continue
            val name = a.optString("name")
            val lower = name.lowercase(Locale.US)
            if (!lower.endsWith(".apk")) continue
            if (lower.contains("android")) return a
            if (fallback == null && (lower.contains("voicetrace") || lower.contains("voice-trace"))) fallback = a
        }
        return fallback
    }

    private fun expectedShaFor(apk: JSONObject, assets: JSONArray): String {
        val digest = apk.optString("digest").trim().lowercase(Locale.US)
        if (digest.startsWith("sha256:")) {
            val h = digest.substringAfter("sha256:").trim()
            if (h.length == 64 && h.all { it in "0123456789abcdef" }) return h
        }
        val apkName = apk.optString("name")
        for (i in 0 until assets.length()) {
            val a = assets.optJSONObject(i) ?: continue
            val n = a.optString("name")
            if (n.equals("$apkName.sha256", true) || (n.lowercase(Locale.US).endsWith(".apk.sha256") && n.startsWith(apkName.removeSuffix(".apk"), true))) {
                val u = a.optString("browser_download_url")
                if (u.isBlank()) continue
                try {
                    val txt = httpGetString(u, 8192)
                    val m = Regex("[0-9a-fA-F]{64}").find(txt)
                    if (m != null) return m.value.lowercase(Locale.US)
                } catch (e: Exception) {
                    Log.w(TAG, "fetch sha256 failed: ${e.message}")
                }
            }
        }
        return ""
    }

    private fun buildCandidate(rel: JSONObject, ver: String, apk: JSONObject, sha: String): JSONObject {
        val notes = rel.optString("body").take(3500)
        return JSONObject()
            .put("version", ver)
            .put("tag", rel.optString("tag_name"))
            .put("release_url", rel.optString("html_url"))
            .put("published_at", rel.optString("published_at"))
            .put("notes", notes)
            .put("prerelease", rel.optBoolean("prerelease", false))
            .put("asset_name", apk.optString("name"))
            .put("size", apk.optLong("size", 0L))
            .put("url", apk.optString("browser_download_url"))
            .put("sha256", sha)
    }

    // ------------------------------------------------------------------
    // 下载与校验
    // ------------------------------------------------------------------

    private fun doDownload(ctx: Context, cand: JSONObject) {
        val url = cand.optString("url")
        val expected = cand.optString("sha256").lowercase(Locale.US)
        val declaredSize = cand.optLong("size", 0L)
        val dir = updateDir(ctx)
        val part = File(dir, "$UPDATE_FILE.part")
        val target = updateFile(ctx)
        try {
            if (part.exists()) part.delete()
            if (target.exists()) target.delete()
        } catch (_: Exception) {}
        val md = MessageDigest.getInstance("SHA-256")
        var conn: HttpURLConnection? = null
        try {
            val c = openFollowingRedirects(url, READ_TIMEOUT_MS)
            conn = c
            val code = c.responseCode
            if (code != 200) throw IllegalStateException("服务器返回 HTTP $code")
            val len = c.contentLengthLong.takeIf { it > 0 } ?: declaredSize
            if (len > MAX_APK_BYTES) throw IllegalStateException("安装包体积异常（${fmtBytes(len)}）")
            synchronized(lock) {
                totalBytes = len
                downloadedBytes = 0L
                progressPct = 0
                state = "downloading"
            }
            var written = 0L
            c.inputStream.use { input ->
                part.outputStream().use { out ->
                    val buf = ByteArray(BUFFER_BYTES)
                    while (true) {
                        if (cancelFlag) {
                            throw CancelledException()
                        }
                        val n = input.read(buf)
                        if (n < 0) break
                        if (n == 0) continue
                        out.write(buf, 0, n)
                        md.update(buf, 0, n)
                        written += n
                        if (written > MAX_APK_BYTES) throw IllegalStateException("安装包超过体积上限")
                        val pct = if (len > 0) ((written * 100) / len).toInt().coerceIn(0, 100) else 0
                        if (written - downloadedBytes >= 512 * 1024 || pct != progressPct) {
                            synchronized(lock) {
                                downloadedBytes = written
                                progressPct = pct
                                message = if (len > 0) "正在下载更新包：${fmtBytes(written)} / ${fmtBytes(len)}（$pct%）" else "正在下载更新包：${fmtBytes(written)}"
                            }
                        } else {
                            downloadedBytes = written
                        }
                    }
                }
            }
            if (len > 0 && written != len) throw IllegalStateException("下载不完整（$written / $len 字节）")
            synchronized(lock) {
                state = "verifying"
                downloadedBytes = written
                progressPct = 100
                message = "下载完成，正在校验 SHA-256…"
            }
            val actual = md.digest().joinToString("") { "%02x".format(it) }
            if (actual != expected) {
                try { part.delete() } catch (_: Exception) {}
                throw IllegalStateException("SHA-256 校验失败（下载文件不完整或已被篡改），请重试")
            }
            if (target.exists()) target.delete()
            if (!part.renameTo(target)) {
                part.copyTo(target, overwrite = true)
                part.delete()
            }
            val p = prefs()
            p.edit()
                .putString(KEY_DOWNLOADED_VERSION, cand.optString("version"))
                .putString(KEY_DOWNLOADED_SHA, expected)
                .apply()
            synchronized(lock) {
                state = "ready"
                downloadedBytes = target.length()
                totalBytes = maxOf(len, target.length())
                progressPct = 100
                lastError = ""
                message = "更新包已下载并通过 SHA-256 校验，点「安装更新」"
            }
        } catch (e: CancelledException) {
            try { part.delete() } catch (_: Exception) {}
            synchronized(lock) {
                state = "available"
                downloadedBytes = 0L
                progressPct = 0
                message = "已取消下载，可稍后重新下载"
                lastError = ""
            }
        } catch (e: Exception) {
            try { part.delete() } catch (_: Exception) {}
            throw e
        } finally {
            try { conn?.disconnect() } catch (_: Exception) {}
        }
    }

    private class CancelledException : RuntimeException("cancelled")

    // ------------------------------------------------------------------
    // 网络与版本工具
    // ------------------------------------------------------------------

    private fun httpGetString(url: String, maxBytes: Int): String {
        var conn: HttpURLConnection? = null
        try {
            val c = openFollowingRedirects(url, CONNECT_TIMEOUT_MS)
            conn = c
            val code = c.responseCode
            if (code != 200) throw IllegalStateException("HTTP $code")
            val buf = java.io.ByteArrayOutputStream()
            c.inputStream.use { ins ->
                val b = ByteArray(16 * 1024)
                while (true) {
                    val n = ins.read(b)
                    if (n < 0) break
                    if (buf.size() + n > maxBytes) break
                    buf.write(b, 0, n)
                }
            }
            return buf.toString("UTF-8")
        } finally {
            try { conn?.disconnect() } catch (_: Exception) {}
        }
    }

    private fun openFollowingRedirects(startUrl: String, timeoutMs: Int): HttpURLConnection {
        var url = URL(startUrl)
        for (hop in 0..6) {
            val c = (url.openConnection() as HttpURLConnection).apply {
                instanceFollowRedirects = false
                connectTimeout = CONNECT_TIMEOUT_MS
                readTimeout = timeoutMs
                setRequestProperty("User-Agent", USER_AGENT)
                setRequestProperty("Accept", "application/vnd.github+json, application/json, application/octet-stream, text/plain, */*")
                setRequestProperty("X-GitHub-Api-Version", "2022-11-28")
            }
            val code = c.responseCode
            if (code in 300..399) {
                val loc = c.getHeaderField("Location")
                c.disconnect()
                if (loc.isNullOrBlank()) throw IllegalStateException("HTTP $code 跳转缺少地址")
                url = URL(url, loc)
                continue
            }
            if (code != 200) {
                val err = try { c.errorStream?.bufferedReader()?.use { it.readText().take(300) } } catch (_: Exception) { null }
                c.disconnect()
                throw IllegalStateException("HTTP $code${if (!err.isNullOrBlank()) "：$err" else ""}")
            }
            return c
        }
        throw IllegalStateException("重定向次数过多")
    }

    fun normalizeVersion(raw: String?): String {
        val m = Regex("v?(\\d+(?:\\.\\d+){1,3})", RegexOption.IGNORE_CASE).find(raw ?: "") ?: return ""
        val parts = m.groupValues[1].split(".").mapNotNull { it.toIntOrNull() }.toMutableList()
        if (parts.isEmpty()) return ""
        while (parts.size < 3) parts.add(0)
        return "${parts[0]}.${parts[1]}.${parts[2]}"
    }

    fun compareVersions(a: String?, b: String?): Int {
        val pa = normalizeVersion(a).ifBlank { "0.0.0" }.split(".").map { it.toIntOrNull() ?: 0 }
        val pb = normalizeVersion(b).ifBlank { "0.0.0" }.split(".").map { it.toIntOrNull() ?: 0 }
        for (i in 0 until 3) {
            val x = pa.getOrElse(i) { 0 }
            val y = pb.getOrElse(i) { 0 }
            if (x != y) return if (x > y) 1 else -1
        }
        return 0
    }

    private fun fmtBytes(b: Long): String {
        if (b >= 1024L * 1024 * 1024) return String.format(Locale.US, "%.2f GB", b / (1024.0 * 1024 * 1024))
        if (b >= 1024L * 1024) return String.format(Locale.US, "%.1f MB", b / (1024.0 * 1024))
        if (b >= 1024L) return String.format(Locale.US, "%.0f KB", b / 1024.0)
        return "$b B"
    }
}
