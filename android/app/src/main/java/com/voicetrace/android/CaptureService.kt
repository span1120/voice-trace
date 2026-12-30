package com.voicetrace.android

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.PixelFormat
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioPlaybackCaptureConfiguration
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.util.Log
import android.view.Gravity
import android.view.WindowManager
import android.widget.Toast
import androidx.core.app.NotificationCompat
import org.json.JSONObject
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.Executors
import kotlin.math.roundToInt

class CaptureService : Service() {
    private var captureThread: Thread? = null
    @Volatile private var stopFlag = false
    private var audioRecord: AudioRecord? = null
    private var projection: MediaProjection? = null
    private var overlayView: OverlayDialView? = null
    private var overlayParams: WindowManager.LayoutParams? = null
    private var overlayListener: ((LiveUpdate) -> Unit)? = null
    private val modelExec = Executors.newSingleThreadExecutor { r -> Thread(r, "vt-model") }
    @Volatile private var modelBusy = false
    @Volatile private var lastModelAt = 0L
    @Volatile private var lastModelPct: Double? = null
    @Volatile private var lastUpdate: LiveUpdate? = null
    private val mainHandler = Handler(Looper.getMainLooper())

    companion object {
        const val ACTION_START = "com.voicetrace.android.action.START"
        const val ACTION_STOP = "com.voicetrace.android.action.STOP"
        const val EXTRA_SOURCE = "source"
        private const val CHANNEL_ID = "vt_capture"
        private const val NOTIFICATION_ID = 4301
        @Volatile var instance: CaptureService? = null
            private set
    }

    override fun onCreate() {
        super.onCreate()
        instance = this
        CaptureController.init(applicationContext)
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= 26) {
            val ch = NotificationChannel(CHANNEL_ID, "实时声鉴检测", NotificationManager.IMPORTANCE_LOW)
            ch.description = "实时麦克风/系统播放声音可疑度检测"
            nm.createNotificationChannel(ch)
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopSelf()
            return START_NOT_STICKY
        }
        val key = intent?.getStringExtra(EXTRA_SOURCE) ?: "mic"
        val src = if (key == "playback") CaptureSource.PLAYBACK else CaptureSource.MIC
        CaptureController.source = src
        val notif = buildNotification(src)
        try {
            if (Build.VERSION.SDK_INT >= 29) {
                val type = if (src == CaptureSource.PLAYBACK)
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION
                else ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
                startForeground(NOTIFICATION_ID, notif, type)
            } else {
                startForeground(NOTIFICATION_ID, notif)
            }
        } catch (e: Exception) {
            Log.e("CaptureService", "startForeground failed: ${e.message}")
            CaptureController.sendError(null, "无法启动前台采集服务：${e.message}")
            stopSelf()
            return START_NOT_STICKY
        }
        startCapture(src)
        // Do not let the system resurrect a microphone/projection service with a null intent.
        return START_NOT_STICKY
    }

    private fun buildNotification(src: CaptureSource): Notification {
        val text = when (src) {
            CaptureSource.MIC -> "正在监听手机麦克风 · 可疑度 ≥60% 报警"
            CaptureSource.PLAYBACK -> "正在内录设备播放声音 · 可疑度 ≥60% 报警"
        }
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_wave)
            .setContentTitle("声鉴 VoiceTrace · 实时检测中")
            .setContentText(text)
            .setOngoing(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .build()
    }

    private fun startCapture(src: CaptureSource) {
        stopFlag = true
        val oldThread = captureThread
        try { audioRecord?.stop() } catch (_: Exception) {}
        try { audioRecord?.release() } catch (_: Exception) {}
        audioRecord = null
        try { projection?.stop() } catch (_: Exception) {}
        projection = null
        captureThread = null
        stopFlag = false
        CaptureController.running = true
        lastModelAt = 0L
        lastModelPct = null

        if (src == CaptureSource.PLAYBACK) {
            if (Build.VERSION.SDK_INT < 29) {
                CaptureController.sendError(null, "系统播放内录需要 Android 10 及以上版本")
                stopSelf(); return
            }
            val data = CaptureController.projectionData
            val code = CaptureController.projectionResultCode
            if (data == null) {
                CaptureController.sendError(null, "未获得系统录音授权，请重新开始检测并允许屏幕/音频录制授权")
                stopSelf(); return
            }
            try {
                val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
                projection = mpm.getMediaProjection(code, data)
                CaptureController.projectionData = null
                if (projection == null) {
                    CaptureController.sendError(null, "系统录音授权已失效，请重新开始检测并授权")
                    stopSelf(); return
                }
                projection?.registerCallback(object : MediaProjection.Callback() {
                    override fun onStop() {
                        if (CaptureController.source == CaptureSource.PLAYBACK) {
                            CaptureController.sendError(null, "系统录音授权已结束，请重新点击开始检测")
                        }
                    }
                }, mainHandler)
            } catch (e: Exception) {
                CaptureController.sendError(null, "创建系统内录失败：${e.message}")
                stopSelf(); return
            }
        }

        val t = Thread({ captureLoop(src) }, "vt-capture-${src.key}")
        captureThread = t
        t.start()
    }

    private fun buildRecord(src: CaptureSource, rate: Int): AudioRecord {
        val minBufRaw = AudioRecord.getMinBufferSize(
            rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT
        )
        val minBuf = if (minBufRaw > 0) minBufRaw else rate / 5
        val builder = AudioRecord.Builder()
        // AudioRecord.Builder enforces call order:
        //   playback capture: setAudioPlaybackCaptureConfig -> setAudioFormat -> setBufferSizeInBytes
        //   microphone:       setAudioSource -> setAudioFormat -> setBufferSizeInBytes
        if (src == CaptureSource.PLAYBACK) {
            if (Build.VERSION.SDK_INT < 29) throw IllegalStateException("系统播放内录需要 Android 10+")
            val proj = projection ?: throw IllegalStateException("缺少录屏授权")
            val cfg = AudioPlaybackCaptureConfiguration.Builder(proj)
                .addMatchingUsage(AudioAttributes.USAGE_MEDIA)
                .addMatchingUsage(AudioAttributes.USAGE_GAME)
                .addMatchingUsage(AudioAttributes.USAGE_UNKNOWN)
                .build()
            builder.setAudioPlaybackCaptureConfig(cfg)
        } else {
            builder.setAudioSource(MediaRecorder.AudioSource.MIC)
        }
        builder.setAudioFormat(
            AudioFormat.Builder()
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setSampleRate(rate)
                .setChannelMask(AudioFormat.CHANNEL_IN_MONO)
                .build()
        ).setBufferSizeInBytes(minBuf * 2)
        return builder.build()
    }

    private fun captureLoop(src: CaptureSource) {
        var rec: AudioRecord? = null
        try {
            rec = buildRecord(src, Dsp.SR)
            var captureRate = Dsp.SR
            if (src == CaptureSource.PLAYBACK && rec.state != AudioRecord.STATE_INITIALIZED) {
                // Some devices reject 16 kHz playback capture; retry at 48 kHz and decimate 3:1.
                try { rec.release() } catch (_: Exception) {}
                rec = buildRecord(src, 48000)
                captureRate = 48000
            }
            if (rec.state != AudioRecord.STATE_INITIALIZED) {
                CaptureController.sendError(null, "音频采集器初始化失败（可能被其他应用占用，或系统内录被当前播放器禁止）")
                stopSelf(); return
            }
            audioRecord = rec
            rec.startRecording()
            CaptureController.broadcastJson(JSONObject()
                .put("type", "mic_ready")
                .put("session_id", "android-${src.key}")
                .put("source", src.key))
            // initial idle fast frame so the UI leaves "connecting"
            CaptureController.broadcastJson(JSONObject()
                .put("type", "mic_fast").put("pct", 0.0).put("active", false)
                .put("rms_db", -120.0).put("latency_ms", 0))
            CaptureController.broadcastLive(LiveUpdate(0.0, 0.0, false, "fast", "环境过静 · 等待声音"))
            lastUpdate = LiveUpdate(0.0, 0.0, false, "fast", "环境过静 · 等待声音")

            val ratio = (captureRate / Dsp.SR).coerceAtLeast(1) // 1 (16 kHz) or 3 (48 kHz fallback)
            val chunkShorts = ShortArray(1600 * ratio)
            val liveRing = FloatRing(LiveSuspicion.WINDOW)
            val modelRing = FloatRing(ModelEngine.WIN)
            var totalSamples = 0L
            var nextLiveEval = LiveSuspicion.FIRST.toLong()
            var firstModelDone = false
            var lastModelSubmitAt = 0L
            var firstEval = true
            val byteBuf = ByteBuffer.allocate(1600 * 4).order(ByteOrder.LITTLE_ENDIAN)

            while (!stopFlag) {
                val n = rec.read(chunkShorts, 0, chunkShorts.size)
                if (n < 0) {
                    if (!stopFlag) CaptureController.sendError(null, "音频采集中断（错误码 $n）")
                    break
                }
                val frames = n / ratio
                if (frames <= 0) continue
                val floats = FloatArray(frames) { i ->
                    if (ratio == 1) chunkShorts[i] / 32768f
                    else {
                        var acc = 0f
                        val base = i * ratio
                        for (k in 0 until ratio) acc += chunkShorts[base + k]
                        (acc / ratio) / 32768f
                    }
                }
                liveRing.add(floats, frames)
                modelRing.add(floats, frames)
                totalSamples += frames

                // stream Float32 PCM to WebView UI (archive/recording/real-time waveform)
                byteBuf.clear()
                for (v in floats) byteBuf.putFloat(v)
                CaptureController.broadcastBinary(byteBuf.array().copyOf(frames * 4))

                if (totalSamples >= nextLiveEval && liveRing.size >= LiveSuspicion.FIRST) {
                    val snap = liveRing.last(LiveSuspicion.WINDOW)
                    val t0 = SystemClock.uptimeMillis()
                    val r = LiveSuspicion.analyze(snap)
                    val lat = (SystemClock.uptimeMillis() - t0).toInt()
                    firstEval = false
                    nextLiveEval = totalSamples + LiveSuspicion.HOP
                    val fastJson = JSONObject()
                        .put("type", "mic_fast")
                        .put("pct", if (r.active) r.index else 0.0)
                        .put("active", r.active)
                        .put("rms_db", r.rmsDb)
                        .put("latency_ms", lat)
                        .put("voiced", r.voiced)
                    CaptureController.broadcastJson(fastJson)
                    val now = SystemClock.elapsedRealtime()
                    val useModel = lastModelPct != null && now - lastModelAt < 5000
                    val displayPct = if (useModel) lastModelPct!! else if (r.active) r.index else 0.0
                    val level = ((r.rmsDb + 58.0) / 46.0).coerceIn(0.0, 1.0)
                    val upd = LiveUpdate(displayPct, level, r.active, if (useModel) "model" else "fast",
                        if (!r.active) "环境过静 · 等待声音" else LiveSuspicion.level(displayPct))
                    lastUpdate = upd
                    CaptureController.broadcastLive(upd)

                    // dual flagship + SOFIA review every ~2 s when there is sound
                    if (modelRing.size >= ModelEngine.WIN && !modelBusy && ModelEngine.hasAnyModel()) {
                        val due = !firstModelDone || totalSamples - lastModelSubmitAt >= 32000
                        if (due && r.active) {
                            firstModelDone = true
                            lastModelSubmitAt = totalSamples
                            val win = modelRing.last(ModelEngine.WIN)
                            modelBusy = true
                            modelExec.execute {
                                try {
                                    val m0 = SystemClock.uptimeMillis()
                                    val sc = ModelEngine.scoreWindow(win)
                                    val mlat = (SystemClock.uptimeMillis() - m0).toInt()
                                    val modelP = sc.fusedP ?: sc.sofiaP
                                    if (modelP != null) {
                                        val pct = modelP * 100.0
                                        lastModelPct = pct
                                        lastModelAt = SystemClock.elapsedRealtime()
                                        val models = JSONObject()
                                        sc.aasist4P?.let { models.put("aasist4", Math.round(it * 1000.0) / 10.0) }
                                        sc.spectraP?.let { models.put("spectra", Math.round(it * 1000.0) / 10.0) }
                                        val j = JSONObject()
                                            .put("type", "mic_window")
                                            .put("p_ai", Math.round(pct * 10.0) / 10.0)
                                            .put("models", models)
                                            .put("latency_ms", mlat)
                                            .put("source", src.key)
                                        CaptureController.broadcastJson(j)
                                        val mu = LiveUpdate(Math.round(pct * 10.0) / 10.0,
                                            lastUpdate?.audioLevel ?: 0.5, true, "model", LiveSuspicion.level(pct))
                                        lastUpdate = mu
                                        CaptureController.broadcastLive(mu)
                                    }
                                } catch (e: Throwable) {
                                    Log.w("CaptureService", "model window failed: ${e.message}")
                                } finally {
                                    modelBusy = false
                                }
                            }
                        }
                    }
                }
            }
        } catch (e: SecurityException) {
            CaptureController.sendError(null, if (src == CaptureSource.MIC) "没有麦克风权限：请允许录音权限后重试" else "系统内录被拒绝或当前播放应用禁止被录制")
        } catch (e: Throwable) {
            Log.e("CaptureService", "capture failed: ${e.message}")
            if (!stopFlag) CaptureController.sendError(null, "采集失败：${e.message}")
        } finally {
            try { rec?.stop() } catch (_: Exception) {}
            try { rec?.release() } catch (_: Exception) {}
            if (audioRecord === rec) audioRecord = null
            CaptureController.running = false
            CaptureController.onServiceStopped()
        }
    }

    fun showOverlay() {
        if (overlayView != null) return
        if (!Settings.canDrawOverlays(this)) {
            Toast.makeText(this, "请先允许「显示在其他应用上层」权限", Toast.LENGTH_SHORT).show()
            return
        }
        val wm = getSystemService(Context.WINDOW_SERVICE) as WindowManager
        val size = (238 * resources.displayMetrics.density).toInt()
        val lp = WindowManager.LayoutParams(
            size, size,
            if (Build.VERSION.SDK_INT >= 26) WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
            else WindowManager.LayoutParams.TYPE_PHONE,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL,
            PixelFormat.TRANSLUCENT
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            x = (16 * resources.displayMetrics.density).toInt()
            y = (160 * resources.displayMetrics.density).toInt()
        }
        val view = OverlayDialView(this, wm, lp) { hideOverlay() }
        val listener: (LiveUpdate) -> Unit = { upd ->
            mainHandler.post {
                overlayView?.setTarget(upd.pct, upd.audioLevel)
                if (upd.pct >= 60.0) {
                    // subtle one-shot haptic when crossing alarm threshold
                }
            }
        }
        overlayListener = listener
        CaptureController.addListener(listener)
        wm.addView(view, lp)
        overlayView = view; overlayParams = lp
        CaptureController.overlayVisible = true
        val cur = lastUpdate
        view.setTarget(cur?.pct ?: 0.0, cur?.audioLevel ?: 0.0)
        Toast.makeText(this, "悬浮码表已开启 · 拖动移动 · 长按关闭", Toast.LENGTH_SHORT).show()
    }

    fun hideOverlay() {
        val view = overlayView ?: return
        val wm = getSystemService(Context.WINDOW_SERVICE) as WindowManager
        overlayListener?.let { CaptureController.removeListener(it) }
        overlayListener = null
        try { wm.removeView(view) } catch (_: Exception) {}
        overlayView = null; overlayParams = null
        CaptureController.overlayVisible = false
        if (!CaptureController.hasClients()) {
            CaptureController.stop()
        }
    }

    private fun stopCaptureInternal() {
        stopFlag = true
        try { audioRecord?.stop() } catch (_: Exception) {}
        threadSleep(60)
        try { audioRecord?.release() } catch (_: Exception) {}
        audioRecord = null
        try { projection?.stop() } catch (_: Exception) {}
        projection = null
    }

    private fun threadSleep(ms: Long) {
        try { Thread.sleep(ms) } catch (_: InterruptedException) {}
    }

    override fun onDestroy() {
        if (instance === this) instance = null
        stopCaptureInternal()
        hideOverlayInternalOnly()
        CaptureController.running = false
        CaptureController.overlayVisible = false
        try { modelExec.shutdownNow() } catch (_: Exception) {}
        CaptureController.onServiceStopped()
        super.onDestroy()
    }

    private fun hideOverlayInternalOnly() {
        val view = overlayView ?: return
        overlayListener?.let { CaptureController.removeListener(it) }
        overlayListener = null
        val wm = getSystemService(Context.WINDOW_SERVICE) as WindowManager
        try { wm.removeView(view) } catch (_: Exception) {}
        overlayView = null
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private class FloatRing(val cap: Int) {
        private val buf = FloatArray(cap)
        private var start = 0
        var size = 0
            private set

        fun add(src: FloatArray, n: Int) {
            for (i in 0 until n) {
                val idx = (start + size) % cap
                if (size < cap) {
                    buf[idx] = src[i]
                    size++
                } else {
                    buf[start] = src[i]
                    start = (start + 1) % cap
                }
            }
        }

        fun last(n: Int): FloatArray {
            val take = n.coerceAtMost(size)
            val out = FloatArray(take)
            val begin = (start + size - take) % cap
            for (i in 0 until take) out[i] = buf[(begin + i) % cap]
            return out
        }
    }
}
