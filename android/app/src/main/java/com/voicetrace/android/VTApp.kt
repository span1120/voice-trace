package com.voicetrace.android

import android.app.Application
import android.content.res.AssetManager
import android.util.Log
import java.io.File

class VTApp : Application() {
    override fun onCreate() {
        super.onCreate()
        instance = this
        AppPaths.init(this)
        AppUpdater.init(this)
        installCrashLogger()
        // Start the local UI server immediately so the app opens at once; the three
        // bundled INT8 models are provisioned from APK assets on this worker thread.
        Thread({
            try {
                LocalServer.start(this)
            } catch (e: Exception) {
                Log.e("VTApp", "local server failed", e)
            }
            // 应用自更新：启动约 8 秒后静默检查一次（之后每 6 小时一次），不阻塞模型部署
            Thread({
                try {
                    Thread.sleep(8000)
                    AppUpdater.autoCheckAsync(this)
                } catch (e: Exception) {
                    Log.w("VTApp", "auto update check failed: ${e.message}")
                }
            }, "vt-update-auto").start()
            provisionBundledModels()
            try {
                // Preload sessions in the background; the capture thread never blocks on this.
                ModelEngine.reload()
            } catch (e: Throwable) {
                Log.w("VTApp", "model preload failed: ${e.message}")
            }
        }, "vt-boot").start()
    }

    /** 把未捕获异常堆栈写入应用外部目录 vt_crash.log，便于真机反馈闪退时定位 */
    private fun installCrashLogger() {
        val prev = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { thread, throwable ->
            try {
                val dir = getExternalFilesDir(null) ?: filesDir
                val f = File(dir, "vt_crash.log")
                val stamp = java.text.SimpleDateFormat("yyyy-MM-dd HH:mm:ss", java.util.Locale.CHINA).format(java.util.Date())
                f.appendText("\n==== $stamp | thread=${thread.name} | v${AppUpdater.VERSION_NAME} ====\n")
                f.appendText(Log.getStackTraceString(throwable) + "\n")
            } catch (_: Throwable) {}
            prev?.uncaughtException(thread, throwable)
        }
    }

    private fun provisionBundledModels() {
        val bundled = listOf(
            "sofia_int8.onnx" to "SOFIA 歌声专项",
            "spectra_int8.onnx" to "Spectra-AASIST3",
            "aasist4_int8.onnx" to "AASIST4 旗舰",
        )
        val missing = bundled.filter { (name, _) -> !File(AppPaths.modelsDir, name).exists() }
        if (missing.isEmpty()) {
            ModelEngine.provisioning = false
            ModelEngine.provisioningMessage = ""
            return
        }
        ModelEngine.provisioning = true
        try {
            val am = assets
            missing.forEachIndexed { idx, (name, label) ->
                ModelEngine.provisioningMessage = "正在部署内置模型（${idx + 1}/${missing.size}）：$label"
                copyAssetModel(am, name)
            }
            ModelEngine.provisioningMessage = "内置模型部署完成，正在加载引擎…"
        } catch (e: Exception) {
            ModelEngine.provisioningMessage = "内置模型部署失败：${e.message}"
            Log.e("VTApp", "bundled model copy failed", e)
        } finally {
            ModelEngine.provisioning = false
        }
    }

    private fun copyAssetModel(am: AssetManager, name: String) {
        val target = File(AppPaths.modelsDir, name)
        val tmp = File(AppPaths.modelsDir, "$name.tmp")
        try { if (tmp.exists()) tmp.delete() } catch (_: Exception) {}
        am.open("models/$name").use { input ->
            tmp.outputStream().use { out -> input.copyTo(out, 256 * 1024) }
        }
        if (!tmp.renameTo(target)) {
            tmp.copyTo(target, overwrite = true)
            tmp.delete()
        }
        if (target.length() < 1_000_000L) throw IllegalStateException("$name 写入不完整")
    }

    companion object {
        lateinit var instance: VTApp
            private set
    }
}
