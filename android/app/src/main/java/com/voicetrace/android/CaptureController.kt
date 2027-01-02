package com.voicetrace.android

import android.content.Context
import android.content.Intent
import org.json.JSONObject
import java.util.concurrent.CopyOnWriteArrayList

enum class CaptureSource(val key: String, val label: String) {
    MIC("mic", "手机麦克风"),
    PLAYBACK("playback", "系统播放声音（扬声器内录）")
}

data class LiveUpdate(
    val pct: Double,
    val audioLevel: Double,
    val active: Boolean,
    val stage: String,
    val text: String,
    val paused: Boolean = false,
)

object CaptureController {
    @Volatile var source: CaptureSource = CaptureSource.MIC
    @Volatile var running: Boolean = false
    @Volatile var paused: Boolean = false
    @Volatile var overlayVisible: Boolean = false
    @Volatile var projectionResultCode: Int = 0
    @Volatile var projectionData: Intent? = null
    @Volatile var appContext: Context? = null

    private val wsList = CopyOnWriteArrayList<WsSession>()
    private val listeners = CopyOnWriteArrayList<(LiveUpdate) -> Unit>()
    private val jsonListeners = CopyOnWriteArrayList<(JSONObject) -> Unit>()

    fun init(ctx: Context) {
        appContext = ctx.applicationContext
    }

    fun addWs(ws: WsSession) {
        wsList.add(ws)
    }

    fun hasClients(): Boolean = wsList.isNotEmpty()

    fun removeWs(ws: WsSession) {
        wsList.remove(ws)
        ws.close()
        if (wsList.isEmpty() && !overlayVisible) {
            stop()
        }
    }

    fun addListener(l: (LiveUpdate) -> Unit) {
        listeners.add(l)
    }

    fun removeListener(l: (LiveUpdate) -> Unit) {
        listeners.remove(l)
    }

    /** Native listeners for control/state JSON (used by the floating window for interval test state). */
    fun addJsonListener(l: (JSONObject) -> Unit) {
        jsonListeners.add(l)
    }

    fun removeJsonListener(l: (JSONObject) -> Unit) {
        jsonListeners.remove(l)
    }

    fun startFromStore(src: CaptureSource, ws: WsSession? = null) {
        val ctx = appContext ?: return
        if (src == CaptureSource.PLAYBACK) {
            // When the service was already started by MainActivity (which consumed the projection grant),
            // a duplicate start while playback is already running must not ask for a new grant.
            if (running && source == src) return
            if (android.os.Build.VERSION.SDK_INT < 29) {
                sendError(ws, "系统播放内录需要 Android 10 及以上版本")
                return
            }
            if (projectionData == null) {
                sendError(ws, "未获得系统录音授权：请重新点击开始检测并允许屏幕/音频录制授权")
                return
            }
        } else if (running && source == src) {
            return
        }
        source = src
        if (running) {
            // restart for the new source
            stopInternal(keepWs = true)
        }
        val intent = Intent(ctx, CaptureService::class.java).apply {
            action = CaptureService.ACTION_START
            putExtra(CaptureService.EXTRA_SOURCE, src.key)
        }
        ctx.startForegroundService(intent)
    }

    fun stopFromUi() {
        stop()
    }

    fun stop() {
        val ctx = appContext
        stopInternal(keepWs = false)
        if (ctx != null) {
            try { ctx.stopService(Intent(ctx, CaptureService::class.java)) } catch (_: Exception) {}
        }
    }

    private fun stopInternal(keepWs: Boolean) {
        running = false
        paused = false
        if (!keepWs) {
            for (ws in wsList) ws.sendJson(JSONObject().put("type", "mic_stopped"))
            for (ws in wsList) ws.close()
            wsList.clear()
            overlayVisible = false
        }
    }

    internal fun onServiceStopped() {
        running = false
        paused = false
        for (ws in wsList) {
            if (!ws.closed) ws.sendJson(JSONObject().put("type", "mic_stopped"))
        }
    }

    /** Pause/resume without tearing down the foreground service or WebSocket. */
    fun setPaused(p: Boolean): Boolean {
        val svc = CaptureService.instance ?: return false
        return svc.setPaused(p)
    }

    fun togglePaused(): Boolean {
        val svc = CaptureService.instance ?: return false
        return svc.setPaused(!paused)
    }

    fun broadcastJson(obj: JSONObject) {
        for (ws in wsList) {
            try { if (!ws.closed) ws.sendJson(obj) } catch (_: Throwable) {}
        }
        for (l in jsonListeners) {
            try { l(obj) } catch (_: Throwable) {}
        }
    }

    fun broadcastBinary(data: ByteArray) {
        for (ws in wsList) {
            if (!ws.closed) ws.sendBinary(data)
        }
    }

    fun broadcastLive(update: LiveUpdate) {
        for (l in listeners) {
            try { l(update) } catch (_: Exception) {}
        }
    }

    fun sendError(ws: WsSession?, message: String, fatal: Boolean = true) {
        val obj = JSONObject().put("type", if (fatal) "mic_error" else "mic_error").put("message", message).put("fatal", fatal)
        if (ws != null) ws.sendJson(obj) else broadcastJson(obj)
    }
}
