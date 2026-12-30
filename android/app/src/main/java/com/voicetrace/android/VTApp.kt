package com.voicetrace.android

import android.app.Application
import android.util.Log
import java.io.File

class VTApp : Application() {
    override fun onCreate() {
        super.onCreate()
        instance = this
        AppPaths.init(this)
        // Boot sequence on one worker thread: first copy the bundled SOFIA model (if needed),
        // then start the local HTTP server so the WebView never reads model state before the copy finishes.
        Thread({
            try {
                val bundled = File(AppPaths.modelsDir, "sofia_int8.onnx")
                if (!bundled.exists()) {
                    assets.open("models/sofia_int8.onnx").use { input ->
                        val tmp = File(AppPaths.modelsDir, "sofia_int8.onnx.tmp")
                        tmp.outputStream().use { out -> input.copyTo(out) }
                        if (!tmp.renameTo(bundled)) {
                            // Some filesystems refuse rename over an existing path; fall back to a direct copy.
                            tmp.copyTo(bundled, overwrite = true)
                            tmp.delete()
                        }
                    }
                }
            } catch (e: Exception) {
                Log.w("VTApp", "bundled model copy skipped: ${e.message}")
            }
            try {
                LocalServer.start(this)
            } catch (e: Exception) {
                Log.e("VTApp", "local server failed", e)
            }
        }, "vt-boot").start()
    }

    companion object {
        lateinit var instance: VTApp
            private set
    }
}
