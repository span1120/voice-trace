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
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.UUID
import java.util.concurrent.Executors
import kotlin.math.min
import kotlin.math.roundToInt

class CaptureService : Service() {
    private var captureThread: Thread? = null
    @Volatile private var activeGen = 0
    @Volatile private var serviceStopped = false
    @Volatile private var paused = false
    @Volatile private var ringResetPending = false
    @Volatile private var modelEpoch = 0
    private var audioRecord: AudioRecord? = null
    private var projection: MediaProjection? = null
    private var overlayView: OverlayDialView? = null
    private var overlayParams: WindowManager.LayoutParams? = null
    private var overlayListener: ((LiveUpdate) -> Unit)? = null
    private var overlayJsonListener: ((JSONObject) -> Unit)? = null
    private val modelExec = Executors.newSingleThreadExecutor { r -> Thread(r, "vt-model") }
    private val intervalExec = Executors.newSingleThreadExecutor { r -> Thread(r, "vt-interval") }
    @Volatile private var modelBusy = false
    @Volatile private var lastUpdate: LiveUpdate? = null
    private val stabilizer = LiveScoreStabilizer()
    private val stabilizerLock = Any()
    private val mainHandler = Handler(Looper.getMainLooper())

    // ---- 15 s interval test recorder (captured on the audio thread, independent of WebView) ----
    private val intervalLock = Any()
    private var intervalBuf: FloatArray? = null
    private var intervalPos = 0
    private var intervalActive = false
    @Volatile private var intervalId = ""
    private var intervalClip = ""
    private var intervalLastTickAt = 0L
    @Volatile private var intervalPhase = "idle"   // idle | recording | analyzing | done | error
    // v1.55: 每次检测只测按下后的 15 秒。窗口结束（或被取消）后采集线程释放麦克风并退出，
    // 但服务、WebSocket 与悬浮窗保留下来显示结果 / 等待下一次检测。
    @Volatile private var windowEnded = false
    private var alarmStopRunnable: Runnable? = null

    // 报警持续震动：进入报警后循环震动，回落到解除线 / 暂停 / 停止检测时立刻取消
    private var alarmVibrating = false
    private var vibrator: android.os.Vibrator? = null

    companion object {
        const val ACTION_START = "com.voicetrace.android.action.START"
        const val ACTION_STOP = "com.voicetrace.android.action.STOP"
        const val EXTRA_SOURCE = "source"
        const val INTERVAL_SEC = 15
        /** 单次检测结果报警后，持续震动的上限（毫秒）；用户主动点完成/再测/关闭会立刻停止 */
        private const val RESULT_ALARM_CAP_MS = 60_000L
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
        val alreadyRunningSameSource = CaptureController.running && CaptureController.source == src &&
            captureThread?.isAlive == true && !serviceStopped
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
        if (!alreadyRunningSameSource) startCapture(src)
        // Do not let the system resurrect a microphone/projection service with a null intent.
        return START_NOT_STICKY
    }

    private fun buildNotification(src: CaptureSource): Notification {
        val text = when {
            paused -> "已暂停识别 · 在悬浮窗或 APP 点「继续」恢复"
            src == CaptureSource.MIC -> "正在检测未来 15 秒 · 可疑度 ≥70% 报警"
            else -> "正在内录未来 15 秒 · 可疑度 ≥70% 报警"
        }
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_wave)
            .setContentTitle("声鉴 VoiceTrace · 15 秒检测中")
            .setContentText(text)
            .setOngoing(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .build()
    }

    private fun startCapture(src: CaptureSource) {
        // Invalidate any previous capture session first. Each loop owns a generation id and
        // only the newest generation is allowed to update UI state or close the service, so
        // rapid start/stop/source-switch never leaves two AudioRecords competing.
        activeGen++
        val gen = activeGen
        serviceStopped = false
        windowEnded = false
        stopAlarmVibration()
        cancelInterval("检测来源已切换，检测已取消")
        paused = false
        CaptureController.paused = false
        modelEpoch++
        ringResetPending = false
        synchronized(stabilizerLock) { stabilizer.reset() }

        val oldRec = audioRecord
        audioRecord = null
        try { oldRec?.stop() } catch (_: Exception) {}
        try { oldRec?.release() } catch (_: Exception) {}
        try { captureThread?.interrupt() } catch (_: Exception) {}
        captureThread = null
        try { projection?.stop() } catch (_: Exception) {}
        projection = null
        CaptureController.running = true
        try {
            (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager)
                .notify(NOTIFICATION_ID, buildNotification(src))
        } catch (_: Exception) {}

        if (src == CaptureSource.PLAYBACK) {
            if (Build.VERSION.SDK_INT < 29) {
                CaptureController.sendError(null, "系统播放内录需要 Android 10 及以上版本")
                CaptureController.running = false
                stopSelf(); return
            }
            val data = CaptureController.projectionData
            val code = CaptureController.projectionResultCode
            if (data == null) {
                CaptureController.sendError(null, "未获得系统录音授权，请重新开始检测并允许屏幕/音频录制授权")
                CaptureController.running = false
                stopSelf(); return
            }
            try {
                val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
                projection = mpm.getMediaProjection(code, data)
                CaptureController.projectionData = null
                if (projection == null) {
                    CaptureController.sendError(null, "系统录音授权已失效，请重新开始检测并授权")
                    CaptureController.running = false
                    stopSelf(); return
                }
                projection?.registerCallback(object : MediaProjection.Callback() {
                    override fun onStop() {
                        if (CaptureController.source == CaptureSource.PLAYBACK && gen == activeGen) {
                            CaptureController.sendError(null, "系统录音授权已结束，请重新点击开始检测")
                        }
                    }
                }, mainHandler)
            } catch (e: Exception) {
                CaptureController.sendError(null, "创建系统内录失败：${e.message}")
                CaptureController.running = false
                stopSelf(); return
            }
        }

        val t = Thread({ captureLoop(src, gen) }, "vt-capture-${src.key}-$gen")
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

    private fun captureLoop(src: CaptureSource, gen: Int) {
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
            if (gen != activeGen || serviceStopped) return
            if (rec.state != AudioRecord.STATE_INITIALIZED) {
                CaptureController.sendError(null, "音频采集器初始化失败（可能被其他应用占用，或系统内录被当前播放器禁止）")
                stopSelf(); return
            }
            val record = rec
            audioRecord = record
            record.startRecording()
            if (gen != activeGen || serviceStopped) return
            CaptureController.broadcastJson(JSONObject()
                .put("type", "mic_ready")
                .put("session_id", "android-${src.key}-$gen")
                .put("source", src.key)
                .put("alarm_on_pct", 70)
                .put("alarm_off_pct", 60)
                .put("alarm_recent_windows", 2)
                .put("singing_confirm_windows", 2)
                .put("paused", false))
            // initial idle fast frame so the UI leaves "connecting"
            CaptureController.broadcastJson(JSONObject()
                .put("type", "mic_fast").put("pct", 0.0).put("active", false)
                .put("rms_db", -120.0).put("latency_ms", 0).put("paused", false))
            val boot = LiveUpdate(0.0, 0.0, false, "fast", "环境过静 · 等待声音", paused = false)
            CaptureController.broadcastLive(boot)
            lastUpdate = boot

            // v1.55：每次检测只在按下后的 15 秒窗口内进行；采集线程一起来就自动开始这一个窗口。
            try {
                val auto = startInterval()
                if (!auto.optBoolean("ok", false)) {
                    Log.w("CaptureService", "auto detection window not started: ${auto.optString("detail")}")
                }
            } catch (t: Throwable) {
                Log.w("CaptureService", "auto detection start failed: ${t.message}")
            }

            val ratio = (captureRate / Dsp.SR).coerceAtLeast(1) // 1 (16 kHz) or 3 (48 kHz fallback)
            val chunkShorts = ShortArray(1600 * ratio)
            val liveRing = FloatRing(LiveSuspicion.WINDOW)
            val modelRing = FloatRing(ModelEngine.WIN)
            var totalSamples = 0L
            var nextLiveEval = LiveSuspicion.FIRST.toLong()
            var lastModelSubmitAt = 0L
            var silentLive = 0
            val byteBuf = ByteBuffer.allocate(1600 * 4).order(ByteOrder.LITTLE_ENDIAN)

            while (gen == activeGen && !serviceStopped && !windowEnded) {
                val n = record.read(chunkShorts, 0, chunkShorts.size)
                if (gen != activeGen || serviceStopped) break
                if (n < 0) {
                    CaptureController.sendError(null, "音频采集中断（错误码 $n）")
                    break
                }
                if (ringResetPending) {
                    ringResetPending = false
                    liveRing.clear(); modelRing.clear()
                    totalSamples = 0L
                    nextLiveEval = LiveSuspicion.FIRST.toLong()
                    lastModelSubmitAt = 0L
                    silentLive = 0
                }
                val frames = n / ratio
                if (frames <= 0) continue
                if (paused) continue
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

                // Stream Float32 PCM to the WebView archive/recording path. This is non-blocking:
                // WsSession drops stale PCM frames if the WebView cannot keep up.
                byteBuf.clear()
                for (v in floats) byteBuf.putFloat(v)
                CaptureController.broadcastBinary(byteBuf.array().copyOf(frames * 4))

                // 15 s interval test captures directly from the audio thread (not from WebView),
                // so UI jank or a throttled WebView can never truncate the recording.
                appendInterval(floats, frames, gen)

                if (totalSamples >= nextLiveEval && liveRing.size >= LiveSuspicion.FIRST) {
                    val snap = liveRing.last(LiveSuspicion.WINDOW)
                    val t0 = SystemClock.uptimeMillis()
                    val r = LiveSuspicion.analyze(snap)
                    val lat = (SystemClock.uptimeMillis() - t0).toInt()
                    nextLiveEval = totalSamples + LiveSuspicion.HOP
                    // The fast acoustic heuristic is NOT P(AI). On Android we only use it to
                    // gate model submissions and show input level; the main meter always shows
                    // the on-device flagship model result (same scale as desktop v1.53).
                    val fastJson = JSONObject()
                        .put("type", "mic_fast")
                        .put("pct", 0.0)
                        .put("active", r.active)
                        .put("rms_db", r.rmsDb)
                        .put("latency_ms", lat)
                        .put("voiced", r.voiced)
                        .put("model_only", true)
                        .put("paused", false)
                    CaptureController.broadcastJson(fastJson)
                    val level = ((r.rmsDb + 58.0) / 46.0).coerceIn(0.0, 1.0)
                    if (r.active) silentLive = 0 else silentLive++
                    if (silentLive >= 8) {
                        synchronized(stabilizerLock) { stabilizer.reset() }
                        updateAlarmVibration(false)
                        val upd = LiveUpdate(0.0, 0.0, false, "fast", "环境过静 · 等待声音", paused = false)
                        lastUpdate = upd
                        CaptureController.broadcastLive(upd)
                    } else {
                        val prev = lastUpdate
                        if (prev != null && prev.stage == "model" && !prev.paused) {
                            val upd = LiveUpdate(prev.pct, level, r.active, "model", prev.text, paused = false)
                            lastUpdate = upd
                            CaptureController.broadcastLive(upd)
                        } else {
                            val txt = if (!r.active) "环境过静 · 等待声音"
                            else if (ModelEngine.anyModelFilePresent()) "端侧模型分析中 · 等待首窗"
                            else "内置模型部署中 · 请稍候"
                            val upd = LiveUpdate(0.0, level, r.active, "fast", txt, paused = false)
                            lastUpdate = upd
                            CaptureController.broadcastLive(upd)
                        }
                    }

                    // 0.25 s submission cadence on the freshest 4.04 s window. Only one inference
                    // runs at a time; when the phone is slower than real time, the next job uses
                    // the newest window as soon as the previous finishes (no queue, no backlog).
                    // Live scoring skips SOFIA (supporting signal only) to cut per-window latency.
                    if (modelRing.size >= ModelEngine.WIN && !modelBusy && ModelEngine.anyModelFilePresent()) {
                        val due = lastModelSubmitAt == 0L || totalSamples - lastModelSubmitAt >= 4000L
                        if (due && r.active) {
                            lastModelSubmitAt = totalSamples
                            val win = modelRing.last(ModelEngine.WIN)
                            modelBusy = true
                            val myGen = gen
                            val myEpoch = modelEpoch
                            modelExec.execute {
                                try {
                                    val m0 = SystemClock.uptimeMillis()
                                    val sc = ModelEngine.scoreWindow(win, includeSofia = false)
                                    val mlat = (SystemClock.uptimeMillis() - m0).toInt()
                                    if (myGen != activeGen || myEpoch != modelEpoch || paused || serviceStopped || windowEnded) return@execute
                                    val modelP = sc.fusedP ?: sc.sofiaP
                                    if (modelP != null) {
                                        val rawPct = (modelP * 100.0).coerceIn(0.0, 100.0)
                                        val out = synchronized(stabilizerLock) { stabilizer.update(rawPct, true) }
                                        updateAlarmVibration(out.alarm && !paused && !serviceStopped && !windowEnded)
                                        val models = JSONObject()
                                        sc.aasist4P?.let { models.put("aasist4", Math.round(it * 1000.0) / 10.0) }
                                        sc.spectraP?.let { models.put("spectra", Math.round(it * 1000.0) / 10.0) }
                                        val j = JSONObject()
                                            .put("type", "mic_window")
                                            .put("p_ai", out.pAi)
                                            .put("p_window", out.pWindow ?: rawPct)
                                            .put("alarm", out.alarm)
                                            .put("pending", out.pending)
                                            .put("models", models)
                                            .put("latency_ms", mlat)
                                            .put("source", src.key)
                                            .put("windows", out.windows)
                                            .put("paused", false)
                                        CaptureController.broadcastJson(j)
                                        val statusText = when {
                                            out.pending -> "复核确认中 · 暂不报警"
                                            out.alarm -> if (out.pAi >= 80.0) "高度可疑" else "可疑偏高"
                                            else -> LiveScoreStabilizer.level(out.pAi)
                                        }
                                        val mu = LiveUpdate(out.pAi,
                                            lastUpdate?.audioLevel ?: 0.5, true, "model", statusText, paused = false)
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
            if (gen == activeGen) CaptureController.sendError(null, if (src == CaptureSource.MIC) "没有麦克风权限：请允许录音权限后重试" else "系统内录被拒绝或当前播放应用禁止被录制")
        } catch (e: Throwable) {
            Log.e("CaptureService", "capture failed: ${e.message}")
            if (gen == activeGen && !serviceStopped) CaptureController.sendError(null, "采集失败：${e.message}")
        } finally {
            try { rec?.stop() } catch (_: Exception) {}
            try { rec?.release() } catch (_: Exception) {}
            if (audioRecord === rec) audioRecord = null
            if (gen == activeGen) {
                CaptureController.paused = false
                paused = false
                if (windowEnded) {
                    // 15 秒窗口正常结束 / 被用户取消：麦克风已释放，但保留服务与悬浮窗，
                    // 不发送 mic_stopped，让分析结果能继续显示，也允许再按一次「检测」。
                    cancelInterval("检测已取消")
                } else {
                    CaptureController.running = false
                    cancelInterval("实时采集已停止，检测已取消")
                    CaptureController.onServiceStopped()
                }
            }
        }
    }

    // ------------------------------------------------------------------ //
    // 暂停 / 继续识别（悬浮窗与 APP 共用）
    // ------------------------------------------------------------------ //
    fun setPaused(p: Boolean): Boolean {
        if (!CaptureController.running || captureThread?.isAlive != true) return paused
        if (paused == p) return paused
        paused = p
        CaptureController.paused = p
        modelEpoch++
        ringResetPending = true
        synchronized(stabilizerLock) { stabilizer.reset() }
        if (p) { stopAlarmVibration(); cancelInterval("已暂停识别，检测已取消") }
        val upd = if (p) LiveUpdate(0.0, 0.0, false, "fast", "已暂停识别 · 点悬浮窗继续", paused = true)
        else LiveUpdate(0.0, 0.0, false, "fast", "继续识别中 · 重新采集首窗", paused = false)
        lastUpdate = upd
        CaptureController.broadcastLive(upd)
        CaptureController.broadcastJson(JSONObject().put("type", "mic_paused").put("paused", p))
        try {
            (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager)
                .notify(NOTIFICATION_ID, buildNotification(CaptureController.source))
        } catch (_: Exception) {}
        return paused
    }

    // ------------------------------------------------------------------ //
    // 区间测假：录制接下来的 15 秒，写入录音档案后做端侧多窗分析
    // ------------------------------------------------------------------ //
    fun startInterval(): JSONObject {
        synchronized(intervalLock) {
            if (!CaptureController.running || captureThread?.isAlive != true) {
                return JSONObject().put("ok", false).put("detail", "采集未就绪，请重新点「开始检测」")
            }
            if (paused || CaptureController.paused) {
                return JSONObject().put("ok", false).put("detail", "已暂停识别，请先在悬浮窗点「继续」")
            }
            if (intervalActive || intervalPhase == "recording") {
                return JSONObject().put("ok", false).put("detail", "正在进行检测，请等待完成")
            }
            if (intervalPhase == "analyzing") {
                return JSONObject().put("ok", false).put("detail", "上一段检测正在分析，请稍候")
            }
            val name = uniqueIntervalName()
            val id = UUID.randomUUID().toString().take(8)
            intervalBuf = FloatArray(INTERVAL_SEC * Dsp.SR)
            intervalPos = 0
            intervalActive = true
            windowEnded = false
            intervalPhase = "recording"
            intervalId = id
            intervalClip = name
            intervalLastTickAt = 0L
            val ev = JSONObject().put("type", "interval_state").put("state", "recording")
                .put("id", id).put("clip", name).put("total_s", INTERVAL_SEC).put("elapsed_s", 0.0)
                .put("from_overlay", false)
            CaptureController.broadcastJson(ev)
            return JSONObject().put("ok", true).put("id", id).put("clip", name).put("total_s", INTERVAL_SEC)
        }
    }

    /**
     * 悬浮窗快捷条「检测」：每次只检测按下后的 15 秒。
     * 录制中再按 = 取消本次；分析中提示等待；空闲/有结果 = 立刻开始新的一次 15 秒检测。
     */
    fun toggleIntervalFromOverlay(): Boolean {
        val phase = intervalPhase
        if (phase == "recording" || intervalActive) {
            stopAlarmVibration()
            cancelInterval("已取消本次检测")
            return true
        }
        if (phase == "analyzing") {
            Toast.makeText(this, "上一条正在分析，请稍候", Toast.LENGTH_SHORT).show()
            return false
        }
        val r = startNewDetection()
        if (!r.optBoolean("ok", false)) {
            Toast.makeText(this, r.optString("detail", "无法开始检测"), Toast.LENGTH_SHORT).show()
            return false
        }
        return true
    }

    /**
     * 开始新的一次 15 秒检测。
     * - 采集线程还活着（极端情况）：直接开启新窗口；
     * - 上一次检测已结束（采集线程已释放麦克风，但服务还在）：用同一来源重新启动采集，
     *   采集线程起来后会自动开始这一个 15 秒窗口；
     * - 系统播放声音（内录）需要重新授权 MediaProjection，返回 need_auth 让 APP 走完整流程。
     */
    fun startNewDetection(): JSONObject {
        val phase = intervalPhase
        if (intervalActive || phase == "recording") {
            return JSONObject().put("ok", false).put("detail", "正在进行检测，请稍候")
        }
        if (phase == "analyzing") {
            return JSONObject().put("ok", false).put("detail", "上一条正在分析，请稍候")
        }
        if (paused) return JSONObject().put("ok", false).put("detail", "请先恢复识别")
        if (captureThread?.isAlive == true) {
            return startInterval()
        }
        val src = CaptureController.source
        if (src == CaptureSource.PLAYBACK && CaptureController.projectionData == null) {
            return JSONObject().put("ok", false).put("need_auth", true)
                .put("detail", "系统播放声音需要重新授权内录，请在 APP 里点「重新检测」")
        }
        windowEnded = false
        serviceStopped = false
        try {
            startCapture(src)
        } catch (t: Throwable) {
            return JSONObject().put("ok", false).put("detail", "启动采集失败：${t.message}")
        }
        return JSONObject().put("ok", true).put("starting", true).put("total_s", INTERVAL_SEC)
    }

    /** APP 用户点「完成 / 再测 / 关闭」时主动停掉报警震动 */
    fun stopAlarmFromUi(): Boolean {
        stopAlarmVibration()
        return true
    }

    private fun notifyResult(pct: Double) {
        try {
            val text = String.format(Locale.CHINA, "本次 15 秒检测：%.1f%% · %s", pct, if (pct >= 70.0) "高度可疑" else "未达报警线")
            val notif = NotificationCompat.Builder(this, CHANNEL_ID)
                .setSmallIcon(R.drawable.ic_stat_wave)
                .setContentTitle("声鉴 VoiceTrace · 检测完成")
                .setContentText(text)
                .setOngoing(true)
                .setPriority(NotificationCompat.PRIORITY_LOW)
                .build()
            (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager).notify(NOTIFICATION_ID, notif)
        } catch (_: Throwable) {}
    }

    private fun uniqueIntervalName(): String {
        val stamp = SimpleDateFormat("yyyyMMdd_HHmmss", Locale.CHINA).format(Date())
        var name = "声鉴检测_$stamp.wav"
        var n = 2
        while (File(AppPaths.clipsDir, name).exists() || File(AppPaths.clipsDir, "$name.json").exists()) {
            name = "声鉴检测_${stamp}_$n.wav"; n++
        }
        return name
    }

    private fun appendInterval(floats: FloatArray, frames: Int, gen: Int) {
        var tick: JSONObject? = null
        var doneId = ""
        var doneClip = ""
        var doneSamples: FloatArray? = null
        synchronized(intervalLock) {
            if (!intervalActive || gen != activeGen) return
            val buf = intervalBuf ?: return
            val remain = buf.size - intervalPos
            if (remain > 0) {
                val take = min(remain, frames)
                System.arraycopy(floats, 0, buf, intervalPos, take)
                intervalPos += take
            }
            val now = SystemClock.uptimeMillis()
            if (intervalPos >= buf.size) {
                doneId = intervalId
                doneClip = intervalClip
                doneSamples = buf
                intervalActive = false
                intervalBuf = null
                intervalPos = 0
                windowEnded = true
            } else if (now - intervalLastTickAt >= 250L) {
                intervalLastTickAt = now
                tick = JSONObject().put("type", "interval_tick").put("id", intervalId)
                    .put("elapsed_s", Math.round(intervalPos.toDouble() / Dsp.SR * 10.0) / 10.0)
                    .put("total_s", INTERVAL_SEC)
            }
        }
        tick?.let { CaptureController.broadcastJson(it) }
        val samples = doneSamples
        if (samples != null) completeInterval(doneId, doneClip, samples)
    }

    fun cancelIntervalFromUi(): Boolean {
        val active = synchronized(intervalLock) { intervalActive }
        if (active) cancelInterval("已取消本次检测")
        return active
    }

    private fun cancelInterval(reason: String) {
        var ev: JSONObject? = null
        synchronized(intervalLock) {
            if (!intervalActive) return
            intervalActive = false
            intervalBuf = null
            intervalPos = 0
            intervalPhase = "idle"
            windowEnded = true
            ev = JSONObject().put("type", "interval_state").put("state", "cancelled")
                .put("id", intervalId).put("message", reason)
        }
        ev?.let { CaptureController.broadcastJson(it) }
    }

    private fun completeInterval(id: String, clip: String, samples: FloatArray) {
        if (intervalExec.isShutdown) return
        intervalPhase = "analyzing"
        try {
            intervalExec.execute {
                val wav = File(AppPaths.clipsDir, clip)
                try {
                    WaveIO.writeWav16(wav, samples, Dsp.SR)
                    val jobId = AnalysisJobs.start(
                        wav, "15 秒检测 · $clip", maxWindows = 5, includeSofia = false
                    ) { result ->
                        try {
                            if (result.optString("state") == "done") {
                                val pct = result.optDouble("p_ai", 0.0)
                                val verdict = result.optString("verdict")
                                val meta = JSONObject().put("type", "interval")
                                    .put("interval_pct", pct).put("verdict", verdict)
                                    .put("created_at", SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.CHINA).format(Date()))
                                File(wav.absolutePath + ".json").writeText(meta.toString())
                                intervalPhase = "done"
                                updateAlarmVibration(pct >= 70.0, RESULT_ALARM_CAP_MS)
                                notifyResult(pct)
                                CaptureController.broadcastJson(JSONObject()
                                    .put("type", "interval_state").put("state", "done")
                                    .put("id", id).put("clip", clip).put("job_id", result.optString("id"))
                                    .put("p_ai", pct).put("verdict", verdict)
                                    .put("alarm", pct >= 70.0))
                            } else {
                                intervalPhase = "error"
                                updateAlarmVibration(false)
                                CaptureController.broadcastJson(JSONObject()
                                    .put("type", "interval_state").put("state", "error")
                                    .put("id", id).put("clip", clip)
                                    .put("message", result.optString("detail", "分析失败")))
                            }
                        } catch (_: Throwable) {}
                    }
                    CaptureController.broadcastJson(JSONObject()
                        .put("type", "interval_state").put("state", "analyzing")
                        .put("id", id).put("clip", clip).put("job_id", jobId))
                } catch (e: Throwable) {
                    intervalPhase = "error"
                    CaptureController.broadcastJson(JSONObject()
                        .put("type", "interval_state").put("state", "error")
                        .put("id", id).put("message", e.message ?: "写入区间录音失败"))
                }
            }
        } catch (e: Throwable) {
            intervalPhase = "error"
            Log.w("CaptureService", "interval enqueue failed: ${e.message}")
        }
    }

    // ------------------------------------------------------------------ //
    // 报警持续震动
    // ------------------------------------------------------------------ //
    private fun getVib(): android.os.Vibrator? {
        return try {
            if (vibrator == null) {
                val ac = applicationContext
                vibrator = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                    (ac.getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as? android.os.VibratorManager)?.defaultVibrator
                } else {
                    @Suppress("DEPRECATION")
                    ac.getSystemService(Context.VIBRATOR_SERVICE) as? android.os.Vibrator
                }
            }
            vibrator
        } catch (_: Throwable) { null }
    }

    /**
     * 报警期间持续循环震动（震 420ms、停 260ms，无限循环），直到解除/暂停/停止。
     * autoStopMs > 0 时额外安排一个兜底停止时间（用于单次 15 秒检测已出结果、用户一直没操作的情况）。
     */
    private fun updateAlarmVibration(alarm: Boolean, autoStopMs: Long = 0L) {
        if (!alarm) { stopAlarmVibration(); return }
        if (autoStopMs > 0L) {
            val r = Runnable { stopAlarmVibration() }
            synchronized(this) {
                alarmStopRunnable?.let { mainHandler.removeCallbacks(it) }
                alarmStopRunnable = r
                mainHandler.postDelayed(r, autoStopMs)
            }
        } else {
            synchronized(this) {
                alarmStopRunnable?.let { mainHandler.removeCallbacks(it) }
                alarmStopRunnable = null
            }
        }
        if (alarmVibrating) return
        // 悬浮窗设置里关闭「震动提醒」时不震
        val enabled = try { OverlaySettings.load(this).vibrate } catch (_: Throwable) { true }
        if (!enabled) return
        synchronized(this) {
            if (alarmVibrating) return
            try {
                val v = getVib()
                if (v != null && v.hasVibrator()) {
                    if (Build.VERSION.SDK_INT >= 26) {
                        v.vibrate(android.os.VibrationEffect.createWaveform(longArrayOf(0L, 420L, 260L), 0))
                    } else {
                        @Suppress("DEPRECATION")
                        v.vibrate(longArrayOf(0L, 420L, 260L), 0)
                    }
                    alarmVibrating = true
                }
            } catch (t: Throwable) {
                Log.w("CaptureService", "alarm vibrate failed: ${t.message}")
            }
        }
    }

    private fun stopAlarmVibration() {
        synchronized(this) {
            alarmStopRunnable?.let { mainHandler.removeCallbacks(it) }
            alarmStopRunnable = null
        }
        synchronized(this) {
            if (!alarmVibrating && vibrator == null) return
            alarmVibrating = false
            try { vibrator?.cancel() } catch (_: Throwable) {}
        }
    }

    // ------------------------------------------------------------------ //
    // 悬浮窗
    // ------------------------------------------------------------------ //
    fun showOverlay() {
        if (overlayView != null) return
        if (!Settings.canDrawOverlays(this)) {
            Toast.makeText(this, "请先允许「显示在其他应用上层」权限", Toast.LENGTH_SHORT).show()
            return
        }
        val wm = getSystemService(Context.WINDOW_SERVICE) as WindowManager
        val density = resources.displayMetrics.density
        // 默认圆形：首次 addView 就按圆形尺寸创建，onAttached 后再按设置精确校正
        val initSide = (112 * density).toInt()
        val lp = WindowManager.LayoutParams(
            initSide, initSide,
            if (Build.VERSION.SDK_INT >= 26) WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
            else WindowManager.LayoutParams.TYPE_PHONE,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL,
            PixelFormat.TRANSPARENT
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            x = (12 * density).toInt()
            y = (140 * density).toInt()
            dimAmount = 0f
            windowAnimations = 0
        }
        val view = OverlayDialView(
            this, wm, lp,
            onClose = { hideOverlay() },
            onOpenApp = {
                try {
                    startActivity(Intent(this, MainActivity::class.java).addFlags(
                        Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
                    ))
                } catch (_: Exception) {}
            },
            onTogglePause = { setPaused(!paused) },
            onToggleInterval = { toggleIntervalFromOverlay() },
        )
        val listener: (LiveUpdate) -> Unit = { upd ->
            mainHandler.post { overlayView?.setTarget(upd.pct, upd.audioLevel, upd.paused) }
        }
        val jsonListener: (JSONObject) -> Unit = { msg ->
            mainHandler.post { overlayView?.onServiceEvent(msg) }
        }
        overlayListener = listener
        overlayJsonListener = jsonListener
        CaptureController.addListener(listener)
        CaptureController.addJsonListener(jsonListener)
        try {
            wm.addView(view, lp)
        } catch (t: Throwable) {
            CaptureController.removeListener(listener)
            CaptureController.removeJsonListener(jsonListener)
            overlayListener = null; overlayJsonListener = null
            Log.e("CaptureService", "add overlay failed", t)
            Toast.makeText(this, "悬浮窗添加失败：${t.javaClass.simpleName}", Toast.LENGTH_SHORT).show()
            return
        }
        overlayView = view; overlayParams = lp
        CaptureController.overlayVisible = true
        val cur = lastUpdate
        view.setTarget(cur?.pct ?: 0.0, cur?.audioLevel ?: 0.0, cur?.paused ?: paused)
        // 如果打开悬浮窗时正好在区间测假中，把当前进度同步过去
        val phase = intervalPhase
        if (phase == "recording" || phase == "analyzing") {
            view.syncIntervalPhase(phase, intervalClip)
        }
        Toast.makeText(this, "悬浮窗已开启 · 轻点展开 · 双击切形状 · 长按设置", Toast.LENGTH_LONG).show()
    }

    /** 从 APP 主界面「悬浮窗」按钮恢复交互（尤其用于关闭点击穿透 / 收起快捷条）。 */
    fun restoreOverlayInteraction(): Boolean {
        val v = overlayView ?: return false
        return v.restoreInteraction()
    }

    fun hideOverlay() {
        val view = overlayView ?: return
        val wm = getSystemService(Context.WINDOW_SERVICE) as WindowManager
        overlayListener?.let { CaptureController.removeListener(it) }
        overlayListener = null
        overlayJsonListener?.let { CaptureController.removeJsonListener(it) }
        overlayJsonListener = null
        try { wm.removeView(view) } catch (_: Exception) {}
        overlayView = null; overlayParams = null
        CaptureController.overlayVisible = false
        if (!CaptureController.hasClients()) {
            CaptureController.stop()
        }
    }

    private fun stopCaptureInternal() {
        activeGen++
        serviceStopped = true
        stopAlarmVibration()
        cancelInterval("实时采集已停止，检测已取消")
        paused = false
        CaptureController.paused = false
        val rec = audioRecord
        audioRecord = null
        try { rec?.stop() } catch (_: Exception) {}
        try { rec?.release() } catch (_: Exception) {}
        try { captureThread?.interrupt() } catch (_: Exception) {}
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
        CaptureController.paused = false
        CaptureController.overlayVisible = false
        try { modelExec.shutdownNow() } catch (_: Exception) {}
        try { intervalExec.shutdownNow() } catch (_: Exception) {}
        CaptureController.onServiceStopped()
        super.onDestroy()
    }

    private fun hideOverlayInternalOnly() {
        val view = overlayView ?: return
        overlayListener?.let { CaptureController.removeListener(it) }
        overlayListener = null
        overlayJsonListener?.let { CaptureController.removeJsonListener(it) }
        overlayJsonListener = null
        stopAlarmVibration()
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

        fun clear() {
            start = 0
            size = 0
        }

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
