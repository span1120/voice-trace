package com.voicetrace.android

import android.Manifest
import android.annotation.SuppressLint
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.provider.MediaStore
import android.provider.Settings
import android.util.Log
import android.view.ViewGroup
import android.webkit.JavascriptInterface
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.FileProvider
import org.json.JSONObject
import java.io.File
import java.net.URLEncoder
import java.util.zip.ZipInputStream

class MainActivity : ComponentActivity() {

    companion object {
        @Volatile var instance: MainActivity? = null
            private set
    }

    private lateinit var webView: WebView
    private var pendingCapture: String? = null
    private var pendingOverlayAfterPermission = false
    @Volatile private var pendingApkInstall = false
    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private val mainHandler = android.os.Handler(android.os.Looper.getMainLooper())

    private val permLauncher = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        val src = pendingCapture
        if (src != null) {
            if (granted) proceedCapture(src)
            else captureReady(false, "未授予麦克风/录音权限，无法开始检测")
            pendingCapture = null
        }
    }

    private val projectionLauncher = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { res ->
        val src = pendingCapture
        pendingCapture = null
        if (res.resultCode == RESULT_OK && res.data != null) {
            CaptureController.projectionResultCode = res.resultCode
            CaptureController.projectionData = res.data
            startCaptureService("playback")
            captureReady(true, "已获得系统录音授权")
        } else {
            captureReady(false, "已取消系统内录授权（需要允许屏幕/音频录制才能抓取设备播放声音）")
        }
    }

    private val overlayLauncher = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) {
        if (!pendingOverlayAfterPermission) return@registerForActivityResult
        pendingOverlayAfterPermission = false
        if (Settings.canDrawOverlays(this)) launchOverlayNow()
        else eval("window.__vtOverlayReady && window.__vtOverlayReady(false, '未授予「显示在其他应用上层」权限')")
    }

    private val modelPicker = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri == null) {
            eval("window.__vtModelsChanged && window.__vtModelsChanged(false, '已取消选择模型包')")
            return@registerForActivityResult
        }
        Thread {
            val msg = importModelPack(uri)
            runOnUiThread {
                ModelEngine.reload()
                Toast.makeText(this, msg, Toast.LENGTH_LONG).show()
                eval("window.__vtModelsChanged && window.__vtModelsChanged(${msg.startsWith("已导入")}, ${JSONObject.quote(msg)})")
            }
        }.start()
    }

    private val docPicker = registerForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        val cb = filePathCallback
        filePathCallback = null
        cb?.onReceiveValue(uris.toTypedArray())
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        instance = this
        CaptureController.init(applicationContext)

        val root = FrameLayout(this).apply { setBackgroundColor(0xFFF4F6F4.toInt()) }
        webView = WebView(this).apply {
            layoutParams = FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
            setBackgroundColor(0xFFF4F6F4.toInt())
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.allowFileAccess = true
            settings.allowContentAccess = true
            settings.mediaPlaybackRequiresUserGesture = false
            settings.cacheMode = WebSettings.LOAD_NO_CACHE
            settings.textZoom = 100
            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                    val u = request?.url?.toString() ?: return false
                    return !u.startsWith("http://127.0.0.1:")
                }
            }
            webChromeClient = object : WebChromeClient() {
                override fun onShowFileChooser(v: WebView?, cb: ValueCallback<Array<Uri>>?, params: FileChooserParams?): Boolean {
                    filePathCallback?.onReceiveValue(null)
                    filePathCallback = cb
                    try {
                        val mime = params?.acceptTypes?.filter { it.isNotBlank() }?.toTypedArray()
                        docPicker.launch(if (mime == null || mime.isEmpty()) arrayOf("*/*") else mime)
                    } catch (e: Exception) {
                        filePathCallback = null
                        cb?.onReceiveValue(null)
                        toast("无法打开文件选择器：${e.message}")
                    }
                    return true
                }
            }
            addJavascriptInterface(Bridge(), "NativeBridge")
        }
        root.addView(webView)
        setContentView(root)

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                val u = webView.url ?: ""
                if (webView.canGoBack() && !u.contains("/live.html") && !u.contains("/float.html")) webView.goBack()
                else moveTaskToBack(true)
            }
        })

        // wait briefly for the local server thread started in VTApp
        Thread {
            var waited = 0
            while (LocalServer.port == 0 && waited < 8000) {
                Thread.sleep(60); waited += 60
            }
            val url = if (LocalServer.port != 0) "${LocalServer.baseUrl()}/live.html"
            else "file:///android_asset/www/fallback.html"
            runOnUiThread { webView.loadUrl(url) }
        }.start()
    }

    override fun onResume() {
        super.onResume()
        if (pendingApkInstall) {
            val allowed = Build.VERSION.SDK_INT < 26 || packageManager.canRequestPackageInstalls()
            if (allowed) {
                pendingApkInstall = false
                try { launchUpdateInstaller() } catch (e: Exception) {
                    toast("无法打开系统安装器：${e.message}")
                }
            }
        }
    }

    override fun onDestroy() {
        if (instance === this) instance = null
        try { webView.destroy() } catch (_: Exception) {}
        super.onDestroy()
    }

    // ---------------- app update installer ----------------

    /** Called by LocalServer /api/update/install; UI work is posted to the main thread. */
    fun installUpdateApk(): JSONObject {
        val file = AppUpdater.updateFile(this)
        if (!file.isFile || file.length() <= 0) {
            return JSONObject().put("ok", false)
                .put("detail", "尚未下载更新包，请先点「下载更新」")
        }
        val needPermission = Build.VERSION.SDK_INT >= 26 && !packageManager.canRequestPackageInstalls()
        if (needPermission) pendingApkInstall = true
        runOnUiThread {
            try {
                if (needPermission) {
                    startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName"))
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                } else {
                    launchUpdateInstaller()
                }
            } catch (e: Exception) {
                pendingApkInstall = false
                toast(if (needPermission) "无法打开「安装未知应用」设置：${e.message}" else "无法调起系统安装器：${e.message}")
            }
        }
        return if (needPermission) {
            JSONObject().put("ok", true).put("need_permission", true)
                .put("message", "请在系统设置里允许「安装未知应用」，返回后会自动打开安装界面")
        } else {
            JSONObject().put("ok", true).put("need_permission", false)
                .put("message", "已打开系统安装界面，请点「更新」完成安装")
        }
    }

    private fun launchUpdateInstaller() {
        val file = AppUpdater.updateFile(this)
        if (!file.isFile) throw IllegalStateException("更新包不存在，请重新下载")
        val uri = FileProvider.getUriForFile(this, "$packageName.files", file)
        val intent = Intent(Intent.ACTION_VIEW)
            .setDataAndType(uri, "application/vnd.android.package-archive")
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
        intent.clipData = ClipData.newRawUri("apk", uri)
        if (intent.resolveActivity(packageManager) == null) throw IllegalStateException("未找到系统安装器")
        startActivity(intent)
    }

    // ---------------- bridge ----------------

    inner class Bridge {
        @JavascriptInterface
        fun prepareCapture(source: String) {
            runOnUiThread {
                pendingCapture = if (source == "playback") "playback" else "mic"
                val need = Manifest.permission.RECORD_AUDIO
                if (checkSelfPermission(need) != PackageManager.PERMISSION_GRANTED) {
                    permLauncher.launch(need)
                } else {
                    val s = pendingCapture!!
                    if (s == "mic") { pendingCapture = null; startCaptureService("mic"); captureReady(true, "麦克风采集已启动") }
                    else proceedCapture("playback")
                }
            }
        }

        @JavascriptInterface
        fun stopCapture() {
            runOnUiThread {
                CaptureController.stopFromUi()
                eval("window.__vtCaptureStopped && window.__vtCaptureStopped()")
            }
        }

        @JavascriptInterface
        fun setPaused(paused: Boolean): Boolean {
            return try { CaptureService.instance?.setPaused(paused) ?: false } catch (_: Throwable) { false }
        }

        @JavascriptInterface
        fun startInterval(): String {
            return try {
                val svc = CaptureService.instance
                if (svc == null) JSONObject().put("ok", false).put("detail", "请先开始实时检测，再进行区间测假").toString()
                else svc.startInterval().toString()
            } catch (e: Throwable) {
                JSONObject().put("ok", false).put("detail", "启动区间测假失败：${e.message}").toString()
            }
        }

        @JavascriptInterface
        fun cancelInterval(): Boolean {
            return try { CaptureService.instance?.cancelIntervalFromUi() ?: false } catch (_: Throwable) { false }
        }

        /** v1.55：在已启动的服务/连接上直接开始新的一次 15 秒检测（麦克风），不用重建 WebSocket。 */
        @JavascriptInterface
        fun startDetection(): String {
            return try {
                val svc = CaptureService.instance
                if (svc == null) JSONObject().put("ok", false).put("detail", "服务未启动，请重新点开始检测").toString()
                else svc.startNewDetection().toString()
            } catch (e: Throwable) {
                JSONObject().put("ok", false).put("detail", "启动检测失败：${e.message}").toString()
            }
        }

        /** APP 用户点「完成 / 再测 / 关闭」时主动停止报警震动 */
        @JavascriptInterface
        fun stopAlarm(): Boolean {
            return try { CaptureService.instance?.stopAlarmFromUi() ?: false } catch (_: Throwable) { false }
        }

        @JavascriptInterface
        fun launchOverlay() {
            runOnUiThread {
                if (CaptureService.instance == null || !CaptureController.running) {
                    eval("window.__vtOverlayReady && window.__vtOverlayReady(false, '请先开始检测，再开启悬浮窗')")
                    return@runOnUiThread
                }
                if (!Settings.canDrawOverlays(this@MainActivity)) {
                    pendingOverlayAfterPermission = true
                    try {
                        overlayLauncher.launch(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName")))
                    } catch (e: Exception) {
                        pendingOverlayAfterPermission = false
                        eval("window.__vtOverlayReady && window.__vtOverlayReady(false, '无法打开悬浮窗权限设置：${e.message}')")
                    }
                } else if (CaptureController.overlayVisible && CaptureService.instance?.restoreOverlayInteraction() == true) {
                    eval("window.__vtOverlayReady && window.__vtOverlayReady(true, '悬浮窗已恢复交互')")
                } else launchOverlayNow()
            }
        }

        @JavascriptInterface
        fun openAnalyze(name: String) {
            runOnUiThread {
                val base = if (LocalServer.port != 0) LocalServer.baseUrl() else ""
                val enc = URLEncoder.encode(name, "UTF-8").replace("+", "%20")
                webView.loadUrl("$base/analyze.html?clip=$enc")
            }
        }

        @JavascriptInterface
        fun openClipDir() {
            runOnUiThread { openClipsFolder() }
        }

        @JavascriptInterface
        fun pickModelPack() {
            runOnUiThread {
                try { modelPicker.launch(arrayOf("*/*")) }
                catch (e: Exception) { toast("无法打开文件选择器：${e.message}") }
            }
        }

        @JavascriptInterface
        fun openPage(page: String) {
            runOnUiThread {
                val base = if (LocalServer.port != 0) LocalServer.baseUrl() else ""
                val url = when (page) {
                    "live" -> "$base/live.html"
                    "analyze" -> "$base/analyze.html"
                    "same" -> "$base/same.html"
                    "models" -> "$base/models.html"
                    else -> return@runOnUiThread
                }
                if (webView.url != url) webView.loadUrl(url)
            }
        }

        @JavascriptInterface
        fun getCapabilities(): String =
            JSONObject().put("android", true).put("sdk", Build.VERSION.SDK_INT)
                .put("overlayPermission", Settings.canDrawOverlays(this@MainActivity))
                .put("playbackSupported", Build.VERSION.SDK_INT >= 29)
                .put("running", CaptureController.running)
                .put("paused", CaptureController.paused)
                .put("source", CaptureController.source.key)
                .put("version", AppUpdater.VERSION_NAME)
                .put("versionCode", AppUpdater.VERSION_CODE).toString()

        @JavascriptInterface
        fun openExternal(url: String) {
            runOnUiThread {
                try {
                    val u = Uri.parse(url)
                    val scheme = u.scheme?.lowercase()
                    if (scheme != "https" && scheme != "http") return@runOnUiThread
                    startActivity(Intent(Intent.ACTION_VIEW, u).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                } catch (e: Exception) {
                    toast("无法打开链接：${e.message}")
                }
            }
        }

        @JavascriptInterface
        fun openModelsUpdate() {
            openPage("models")
        }

        @JavascriptInterface
        fun toast(message: String) { runOnUiThread { toast(message) } }
    }

    // ---------------- capture ----------------

    private fun proceedCapture(source: String) {
        if (source == "playback") {
            if (Build.VERSION.SDK_INT < 29) {
                captureReady(false, "系统播放内录需要 Android 10 及以上版本")
                return
            }
            try {
                val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
                projectionLauncher.launch(mpm.createScreenCaptureIntent())
            } catch (e: Exception) {
                captureReady(false, "无法请求系统内录授权：${e.message}")
            }
        } else {
            startCaptureService("mic")
            captureReady(true, "麦克风采集已启动")
        }
    }

    private fun startCaptureService(source: String) {
        val intent = Intent(this, CaptureService::class.java).apply {
            action = CaptureService.ACTION_START
            putExtra(CaptureService.EXTRA_SOURCE, source)
        }
        try {
            startForegroundService(intent)
        } catch (e: Exception) {
            captureReady(false, "无法启动采集服务：${e.message}")
        }
    }

    private fun captureReady(ok: Boolean, msg: String) {
        eval("window.__vtCaptureReady && window.__vtCaptureReady($ok, ${JSONObject.quote(msg)})")
    }

    private fun launchOverlayNow() {
        val svc = CaptureService.instance
        if (svc == null) {
            eval("window.__vtOverlayReady && window.__vtOverlayReady(false, '请先开始实时检测，再开启悬浮码表')")
            return
        }
        svc.showOverlay()
        eval("window.__vtOverlayReady && window.__vtOverlayReady(true, '悬浮窗已开启 · 可拖动、轻点展开、双击切形状、长按设置')")
    }

    // ---------------- clips folder ----------------

    fun openClipsFolder() {
        val files = AppPaths.clipsDir.listFiles { f -> f.isFile && f.name.lowercase().endsWith(".wav") }.orEmpty()
        var exported = 0
        if (Build.VERSION.SDK_INT >= 29) {
            try {
                val values0 = ContentValues()
                val resolver = contentResolver
                for (f in files) {
                    val values = ContentValues().apply {
                        put(MediaStore.Downloads.DISPLAY_NAME, f.name)
                        put(MediaStore.Downloads.MIME_TYPE, "audio/wav")
                        put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/VoiceTrace")
                        put(MediaStore.Downloads.IS_PENDING, 1)
                    }
                    val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values) ?: continue
                    try {
                        resolver.openOutputStream(uri)?.use { out -> f.inputStream().use { it.copyTo(out) } }
                        val done = ContentValues().apply { put(MediaStore.Downloads.IS_PENDING, 0) }
                        resolver.update(uri, done, null, null)
                        exported++
                    } catch (_: Exception) { try { resolver.delete(uri, null, null) } catch (_: Exception) {} }
                }
            } catch (e: Exception) { Log.w("MainActivity", "export clips: ${e.message}") }
        }
        val destText = if (Build.VERSION.SDK_INT >= 29) "文件管理 > 下载 > VoiceTrace" else AppPaths.clipsDir.absolutePath
        if (exported > 0) toast("已同步 $exported 个录音到 $destText")
        else toast("录音目录：${AppPaths.clipsDir.absolutePath}")
        try { (getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager).setPrimaryClip(ClipData.newPlainText("录音目录", AppPaths.clipsDir.absolutePath)) } catch (_: Exception) {}
        // try to open the public folder in a file manager
        try {
            val uri = Uri.parse("content://com.android.externalstorage.documents/document/primary%3ADownload%2FVoiceTrace")
            val i = Intent(Intent.ACTION_VIEW).setDataAndType(uri, "vnd.android.document/directory")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
            startActivity(Intent.createChooser(i, "打开录音档案目录"))
        } catch (_: Exception) {
            try {
                val uri = FileProvider.getUriForFile(this, "$packageName.files", AppPaths.clipsDir)
                val i = Intent(Intent.ACTION_VIEW).setDataAndType(uri, "resource/folder")
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                startActivity(Intent.createChooser(i, "打开录音档案目录"))
            } catch (_: Exception) {
                toast("当前设备没有可浏览该目录的文件管理器，路径已复制到剪贴板")
            }
        }
    }

    // ---------------- model import ----------------

    private fun importModelPack(uri: Uri): String {
        return try {
            val name = queryDisplayName(uri) ?: "model.onnx"
            val lower = name.lowercase()
            var imported = 0
            val allowed = setOf("aasist4_int8.onnx", "spectra_int8.onnx", "sofia_int8.onnx", "aasist4.onnx", "spectra.onnx", "sofia.onnx")
            if (lower.endsWith(".zip")) {
                contentResolver.openInputStream(uri)?.use { ins ->
                    ZipInputStream(ins).use { zis ->
                        var entry = zis.nextEntry
                        while (entry != null) {
                            val base = File(entry.name).name
                            if (!entry.isDirectory && base.lowercase().endsWith(".onnx")) {
                                val targetName = if (base in allowed) base else base
                                val tmp = File(AppPaths.modelsDir, "$targetName.tmp")
                                tmp.outputStream().use { out -> zis.copyTo(out) }
                                val target = File(AppPaths.modelsDir, targetName)
                                if (tmp.renameTo(target)) imported++ else tmp.delete()
                            }
                            entry = zis.nextEntry
                        }
                    }
                }
            } else if (lower.endsWith(".onnx")) {
                val base = File(name).name
                val tmp = File(AppPaths.modelsDir, "$base.tmp")
                contentResolver.openInputStream(uri)?.use { ins -> tmp.outputStream().use { ins.copyTo(it) } }
                    ?: return "无法读取所选文件"
                if (tmp.renameTo(File(AppPaths.modelsDir, base))) imported++ else tmp.delete()
            } else return "仅支持导入 .zip 模型包或 .onnx 模型文件"
            if (imported == 0) "未在所选文件中找到可导入的 .onnx 模型（支持 aasist4_int8.onnx / spectra_int8.onnx / sofia_int8.onnx）"
            else "已导入 $imported 个模型文件并重新加载"
        } catch (e: Exception) {
            "导入失败：${e.message}"
        }
    }

    private fun queryDisplayName(uri: Uri): String? {
        return try {
            contentResolver.query(uri, arrayOf(MediaStore.MediaColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                if (c.moveToFirst()) c.getString(0) else null
            }
        } catch (_: Exception) { uri.lastPathSegment }
    }

    private fun eval(js: String) {
        mainHandler.post { try { webView.evaluateJavascript(js, null) } catch (_: Exception) {} }
    }

    private fun toast(msg: String) {
        Toast.makeText(this, msg, Toast.LENGTH_LONG).show()
    }
}
