package com.voicetrace.android

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RectF
import android.graphics.Typeface
import android.os.Build
import android.os.SystemClock
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.widget.FrameLayout
import android.widget.Toast
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sin

/**
 * 安卓端原生悬浮窗（白瓷轻卡）：
 *  - 胶囊 / 圆形两种形态，三档尺寸，半透明磨砂白底 + 青绿声波线条
 *  - 数值升高时配色由青绿 → 琥珀 → 红白故障风渐变
 *  - 轻点展开快捷条（设置 / 收起 / 回APP / 关闭），双击切形状，拖动移动，长按设置
 *  - 原生设置面板可调形状、尺寸、透明度、报警线、锁定位置、点击穿透、震动提醒
 */
class OverlayDialView(
    context: Context,
    private val windowManager: WindowManager,
    private val params: WindowManager.LayoutParams,
    private val onClose: () -> Unit,
    private val onOpenApp: () -> Unit,
    private val onTogglePause: () -> Unit = {},
) : FrameLayout(context) {

    companion object {
        private const val MODE_COMPACT = 0
        private const val MODE_QUICK = 1
        private const val MODE_SETTINGS = 2
        private val TEAL = Color.parseColor("#0FA39B")
        private val AMBER = Color.parseColor("#D9830A")
        private val RED = Color.parseColor("#E5484D")
        private val RED_DEEP = Color.parseColor("#C4232B")
        private val INK = Color.parseColor("#14242A")
        private val INK_SOFT = Color.parseColor("#4C5F63")
        private val DARK_RED = Color.parseColor("#B8171D")
        private val WHITE_CARD = Color.parseColor("#FBFFFFFF")
        private val WARM_CARD = Color.parseColor("#FFF9F1")
        private val RED_CARD = Color.parseColor("#E5484D")
        private val PAUSED_CARD = Color.parseColor("#F5F4EF")
        private val BORDER_NORMAL = Color.parseColor("#DCE5E2")
        private val BORDER_WARM = Color.parseColor("#EBCB9E")
    }

    private val density = resources.displayMetrics.density
    private fun dp(v: Float) = v * density

    private var settings: OverlaySettings = OverlaySettings.load(context)
    private var mode = MODE_COMPACT
    private var settingsView: OverlaySettingsView? = null
    private var attached = false

    private val gauge = GaugeView(context)
    private val hostPadding = dp(4f).toInt()

    init {
        setWillNotDraw(true)
        setBackgroundColor(Color.TRANSPARENT)
        clipChildren = false
        setPadding(hostPadding, hostPadding, hostPadding, hostPadding)
        gauge.setBackgroundColor(Color.TRANSPARENT)
        addView(gauge, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT))
    }

    fun setTarget(pct: Double, level: Double, paused: Boolean = false) {
        gauge.setTarget(pct, level, paused)
    }

    /** 供 APP 主界面「悬浮窗」按钮调用：若处于点击穿透/锁定等状态，一键恢复交互。 */
    fun restoreInteraction(): Boolean {
        val needRestore = settings.clickThrough || mode != MODE_COMPACT
        if (settings.clickThrough) {
            settings = settings.copy(clickThrough = false)
            OverlaySettings.save(context, settings)
            applyTouchability()
        }
        if (mode == MODE_SETTINGS) closeSettingsPanel(false)
        else if (mode == MODE_QUICK) setMode(MODE_COMPACT)
        gauge.settings = settings
        gauge.invalidate()
        return needRestore
    }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        attached = true
        applyTouchability(update = false)
        gauge.startAnim()
        // Do not call WindowManager.updateViewLayout while addView() is still dispatching
        // onAttachedToWindow(); deferring to the next loop avoids OEM window-manager crashes.
        post { if (attached) applyWindowSize(preserveCenter = false) }
    }

    override fun onDetachedFromWindow() {
        attached = false
        gauge.stopAnim()
        super.onDetachedFromWindow()
    }

    private fun screenSizePx(): Pair<Int, Int> {
        return try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                val b = windowManager.currentWindowMetrics.bounds
                b.width() to b.height()
            } else {
                val m = resources.displayMetrics
                m.widthPixels to m.heightPixels
            }
        } catch (_: Exception) {
            val m = resources.displayMetrics
            m.widthPixels to m.heightPixels
        }
    }

    private fun targetWindowSizePx(): Pair<Int, Int> {
        val (sw, sh) = screenSizePx()
        val factor = when (settings.size) {
            OverlaySettings.SIZE_S -> 0.86f
            OverlaySettings.SIZE_L -> 1.16f
            else -> 1.0f
        }
        val contentW: Float
        val contentH: Float
        when (mode) {
            MODE_SETTINGS -> {
                val availW = max(240f, (sw / density) - 20f)
                val availH = max(220f, (sh / density) - 52f)
                contentW = min(332f, availW)
                contentH = min(526f, availH)
            }
            MODE_QUICK -> {
                contentW = 292f * factor
                contentH = 52f * factor
            }
            else -> {
                if (settings.shape == OverlaySettings.SHAPE_CIRCLE) {
                    contentW = 104f * factor
                    contentH = 104f * factor
                } else {
                    contentW = 170f * factor
                    contentH = 56f * factor
                }
            }
        }
        val totalW = (contentW * density).toInt() + hostPadding * 2
        val totalH = (contentH * density).toInt() + hostPadding * 2
        return max(totalW, 1) to max(totalH, 1)
    }

    private fun applyWindowSize(preserveCenter: Boolean) {
        val (newW, newH) = targetWindowSizePx()
        val oldW = if (params.width > 0) params.width else newW
        val oldH = if (params.height > 0) params.height else newH
        if (params.width == newW && params.height == newH) {
            clampPosition()
            return
        }
        val cx = params.x + oldW / 2
        val cy = params.y + oldH / 2
        if (preserveCenter) {
            params.x = cx - newW / 2
            params.y = cy - newH / 2
        }
        params.width = newW
        params.height = newH
        clampPosition()
        updateLayout()
    }

    private fun clampPosition() {
        val (sw, sh) = screenSizePx()
        val maxX = max(0, sw - params.width)
        val maxY = max(0, sh - params.height)
        params.x = params.x.coerceIn(0, maxX)
        params.y = params.y.coerceIn(0, maxY)
    }

    private fun updateLayout() {
        if (!attached) return
        try { windowManager.updateViewLayout(this, params) } catch (_: Exception) {}
    }

    private fun applyTouchability(update: Boolean = true) {
        var flags = params.flags
        flags = if (settings.clickThrough) flags or WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE
        else flags and WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE.inv()
        if (flags != params.flags) {
            params.flags = flags
            if (update) updateLayout()
        }
    }

    // ------------------------------------------------------------------ //
    // 模式切换：紧凑 / 快捷条 / 设置面板
    // ------------------------------------------------------------------ //
    private fun setMode(next: Int) {
        if (mode == next && next != MODE_SETTINGS) return
        val prev = mode
        if (next == MODE_SETTINGS) {
            // Build the panel BEFORE hiding the gauge; if an OEM WebView/theme resource is
            // missing the exception is caught by openSettings() and the compact card survives.
            removeSettingsView()
            val v = OverlaySettingsView(context, settings) { result ->
                settings = result
                OverlaySettings.save(context, settings)
                gauge.settings = settings
                val clickedThrough = settings.clickThrough
                applyTouchability()
                closeSettingsPanel(true)
                if (clickedThrough) {
                    Toast.makeText(context, "点击穿透已开启：回到声鉴 APP 点「悬浮窗」可恢复交互", Toast.LENGTH_LONG).show()
                }
            }
            settingsView = v
            mode = MODE_SETTINGS
            gauge.visibility = GONE
            addView(v, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT))
            applyWindowSize(preserveCenter = true)
            return
        }
        if (prev == MODE_SETTINGS) {
            removeSettingsView()
            gauge.visibility = VISIBLE
            gauge.settings = settings
        }
        mode = next
        applyWindowSize(preserveCenter = true)
        gauge.invalidate()
    }

    private fun removeSettingsView() {
        settingsView?.let { try { removeView(it) } catch (_: Exception) {} }
        settingsView = null
    }

    private fun closeSettingsPanel(notifyGauge: Boolean) {
        if (mode != MODE_SETTINGS) return
        removeSettingsView()
        gauge.visibility = VISIBLE
        mode = MODE_COMPACT
        gauge.settings = settings
        applyWindowSize(preserveCenter = true)
        if (notifyGauge) gauge.invalidate()
    }

    fun openSettings() {
        if (settings.clickThrough) return
        try {
            setMode(MODE_SETTINGS)
        } catch (t: Throwable) {
            android.util.Log.e("OverlayDialView", "open settings failed", t)
            // Roll back to the compact card so a broken settings panel can never crash the overlay.
            removeSettingsView()
            gauge.visibility = VISIBLE
            mode = MODE_COMPACT
            gauge.settings = settings
            applyWindowSize(preserveCenter = true)
            gauge.invalidate()
            Toast.makeText(context, "设置面板打开失败，已恢复悬浮窗：${t.javaClass.simpleName}", Toast.LENGTH_LONG).show()
        }
    }

    private fun openQuick() {
        if (mode != MODE_COMPACT) return
        setMode(MODE_QUICK)
    }

    private fun collapseQuick() {
        if (mode != MODE_QUICK) return
        setMode(MODE_COMPACT)
    }

    private fun toggleShape() {
        settings = settings.copy(
            shape = if (settings.shape == OverlaySettings.SHAPE_CIRCLE) OverlaySettings.SHAPE_CAPSULE
            else OverlaySettings.SHAPE_CIRCLE
        )
        OverlaySettings.save(context, settings)
        gauge.settings = settings
        if (mode == MODE_QUICK) mode = MODE_COMPACT
        applyWindowSize(preserveCenter = true)
        gauge.invalidate()
    }

    private fun onGaugeTap(x: Float, y: Float) {
        when (mode) {
            MODE_COMPACT -> openQuick()
            MODE_QUICK -> {
                val hit = gauge.quickHit(x, y)
                when (hit) {
                    0 -> {
                        collapseQuick()
                        onTogglePause()
                        vibrateOnce()
                    }
                    1 -> openSettings()
                    2 -> collapseQuick()
                    3 -> { collapseQuick(); onOpenApp() }
                    4 -> onClose()
                    else -> collapseQuick()
                }
            }
        }
    }

    // ------------------------------------------------------------------ //
    // 拖动（由 GaugeView 回调）
    // ------------------------------------------------------------------ //
    private var dragStartX = 0
    private var dragStartY = 0

    private fun onDragStart() {
        dragStartX = params.x
        dragStartY = params.y
    }

    private fun onDragMove(rawDx: Float, rawDy: Float) {
        if (settings.locked) return
        val (sw, sh) = screenSizePx()
        val nx = (dragStartX + rawDx).roundToInt().coerceIn(0, max(0, sw - params.width))
        val ny = (dragStartY + rawDy).roundToInt().coerceIn(0, max(0, sh - params.height))
        params.x = nx
        params.y = ny
        updateLayout()
    }

    private fun onDragEnd() {
        if (settings.locked) return
        val (sw, _) = screenSizePx()
        val margin = dp(8f).roundToInt()
        val centerX = params.x + params.width / 2
        params.x = if (centerX < sw / 2) margin else sw - params.width - margin
        clampPosition()
        updateLayout()
    }

    private fun vibrateOnce() {
        if (!settings.vibrate) return
        try {
            val vib: Vibrator? = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                (context.getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as? VibratorManager)?.defaultVibrator
            } else {
                @Suppress("DEPRECATION")
                context.getSystemService(Context.VIBRATOR_SERVICE) as? Vibrator
            }
            if (vib != null && vib.hasVibrator()) {
                vib.vibrate(VibrationEffect.createOneShot(45, VibrationEffect.DEFAULT_AMPLITUDE))
            }
        } catch (_: Exception) {}
    }

    // ================================================================== //
    // 绘制：白瓷轻卡
    // ================================================================== //
    private inner class GaugeView(context: Context) : View(context) {
        var settings: OverlaySettings = this@OverlayDialView.settings

        private var targetPct = 0.0
        private var shownPct = 0.0
        private var targetLevel = 0.0
        private var shownLevel = 0.0
        private var paused = false
        private var alarmHeld = false
        private var animating = false
        private var lastFrameAt = 0L
        private var lastWaveAt = 0L
        private val wave = FloatArray(40)
        private var waveCount = 0
        private var waveHead = 0

        private val fill = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.FILL }
        private val stroke = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            style = Paint.Style.STROKE
            strokeCap = Paint.Cap.ROUND
            strokeJoin = Paint.Join.ROUND
        }
        private val ink = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            typeface = Typeface.create("sans-serif-condensed", Typeface.BOLD)
        }
        private val body = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            typeface = Typeface.create("sans-serif", Typeface.NORMAL)
        }
        private val bold = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            typeface = Typeface.create("sans-serif", Typeface.BOLD)
        }
        private val path = Path()
        private val cardRect = RectF()
        private val ovalRect = RectF()
        private val quickRects = Array(5) { RectF() }

        // 触摸状态
        private var downRawX = 0f
        private var downRawY = 0f
        private var downAt = 0L
        private var dragging = false
        private var longFired = false
        private var lastTapAt = 0L
        private var lastTapX = 0f
        private var lastTapY = 0f

        private val longPressRunnable = Runnable {
            if (!dragging && !longFired && hostMode() != MODE_SETTINGS) {
                longFired = true
                performHapticFeedback(android.view.HapticFeedbackConstants.LONG_PRESS)
                openSettings()
            }
        }

        private val tapRunnable = Runnable {
            if (lastTapAt != 0L) {
                lastTapAt = 0L
                onSingleTap(lastTapX, lastTapY)
            }
        }
        private var pendingTapAt = 0L

        private val frameRunnable = object : Runnable {
            override fun run() {
                if (!animating) return
                val now = SystemClock.uptimeMillis()
                val dt = if (lastFrameAt == 0L) 0.016f else ((now - lastFrameAt) / 1000f).coerceIn(0.004f, 0.05f)
                lastFrameAt = now
                val ease = min(1f, dt * 6.5f)
                shownPct += (targetPct - shownPct) * ease
                if (abs(targetPct - shownPct) < 0.05) shownPct = targetPct
                shownLevel += (targetLevel - shownLevel) * min(1f, dt * 7.5f)

                val th = settings.threshold
                val nowAlarm = !paused && (if (alarmHeld) shownPct >= th - 10 else shownPct >= th)
                if (nowAlarm && !alarmHeld) {
                    alarmHeld = true
                    vibrateOnce()
                } else if (!nowAlarm && alarmHeld) {
                    alarmHeld = false
                }

                if (now - lastWaveAt >= 55L) {
                    lastWaveAt = now
                    val v = if (paused) 0.05f else max(targetLevel.toFloat(), if (shownPct > 1.0) 0.16f else 0.07f).coerceIn(0f, 1f)
                    wave[waveHead] = v
                    waveHead = (waveHead + 1) % wave.size
                    if (waveCount < wave.size) waveCount++
                }

                invalidate()
                postOnAnimation(this)
            }
        }

        private fun hostMode(): Int = this@OverlayDialView.mode

        fun startAnim() {
            if (animating) return
            animating = true
            lastFrameAt = SystemClock.uptimeMillis()
            lastWaveAt = 0L
            postOnAnimation(frameRunnable)
        }

        fun stopAnim() {
            animating = false
            removeCallbacks(frameRunnable)
        }

        fun setTarget(pct: Double, level: Double, paused: Boolean = false) {
            val wasPaused = this.paused
            this.paused = paused
            if (paused) {
                targetPct = 0.0
                targetLevel = 0.0
                alarmHeld = false
            } else {
                if (pct.isFinite()) targetPct = pct.coerceIn(0.0, 100.0)
                if (level.isFinite()) targetLevel = level.coerceIn(0.0, 1.0)
            }
            if (wasPaused != paused) invalidate()
            if (!animating && isAttachedToWindow) startAnim()
        }

        fun quickHit(x: Float, y: Float): Int {
            for (i in 0..4) {
                if (quickRects[i].contains(x, y)) return i
            }
            return -1
        }

        // ---------------- 触摸 ----------------
        override fun onTouchEvent(event: MotionEvent): Boolean {
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    downRawX = event.rawX
                    downRawY = event.rawY
                    downAt = SystemClock.uptimeMillis()
                    dragging = false
                    longFired = false
                    onGaugeDragStartForHost()
                    removeCallbacks(longPressRunnable)
                    postDelayed(longPressRunnable, 480L)
                    return true
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = event.rawX - downRawX
                    val dy = event.rawY - downRawY
                    if (!dragging && hypot(dx.toDouble(), dy.toDouble()) > dp(6f)) {
                        dragging = true
                        removeCallbacks(longPressRunnable)
                    }
                    if (dragging) {
                        if (!settings.locked && hostMode() != MODE_SETTINGS) {
                            onGaugeDragMoveForHost(dx, dy)
                        }
                    }
                    return true
                }
                MotionEvent.ACTION_UP -> {
                    removeCallbacks(longPressRunnable)
                    val upAt = SystemClock.uptimeMillis()
                    if (dragging) {
                        dragging = false
                        onGaugeDragEndForHost()
                        return true
                    }
                    if (longFired) return true
                    if (hostMode() == MODE_SETTINGS) return true
                    if (upAt - downAt < 480L) {
                        val x = event.x
                        val y = event.y
                        val now = SystemClock.uptimeMillis()
                        if (now - lastTapAt < 290L && abs(x - lastTapX) < dp(26f) && abs(y - lastTapY) < dp(26f)) {
                            lastTapAt = 0L
                            removeCallbacks(tapRunnable)
                            toggleShape()
                        } else {
                            lastTapAt = now
                            lastTapX = x
                            lastTapY = y
                            pendingTapAt = now
                            removeCallbacks(tapRunnable)
                            postDelayed({
                                if (pendingTapAt == now) {
                                    lastTapAt = 0L
                                    onSingleTap(x, y)
                                }
                            }, 270L)
                        }
                    }
                    return true
                }
                MotionEvent.ACTION_CANCEL -> {
                    removeCallbacks(longPressRunnable)
                    if (dragging) {
                        dragging = false
                        onGaugeDragEndForHost()
                    }
                    return true
                }
            }
            return super.onTouchEvent(event)
        }

        private fun onGaugeDragStartForHost() = this@OverlayDialView.onDragStart()
        private fun onGaugeDragMoveForHost(dx: Float, dy: Float) = this@OverlayDialView.onDragMove(dx, dy)
        private fun onGaugeDragEndForHost() = this@OverlayDialView.onDragEnd()
        private fun onSingleTap(x: Float, y: Float) = this@OverlayDialView.onGaugeTap(x, y)

        // ---------------- 颜色 ----------------
        private fun mix(a: Int, b: Int, t: Float): Int {
            val k = t.coerceIn(0f, 1f)
            return Color.rgb(
                (Color.red(a) + (Color.red(b) - Color.red(a)) * k).roundToInt(),
                (Color.green(a) + (Color.green(b) - Color.green(a)) * k).roundToInt(),
                (Color.blue(a) + (Color.blue(b) - Color.blue(a)) * k).roundToInt(),
            )
        }

        private fun isAlarm(pct: Float): Boolean = !paused && pct >= settings.threshold.toFloat()

        private fun accentFor(pct: Float): Int {
            if (paused) return INK_SOFT
            val th = settings.threshold.toFloat()
            return when {
                pct < 50f -> TEAL
                pct < th -> mix(TEAL, AMBER, (pct - 50f) / max(1f, th - 50f))
                // Alarm: white ink/waves on a strong red fault card.
                else -> Color.WHITE
            }
        }

        private fun bgFor(pct: Float): Int {
            if (paused) return PAUSED_CARD
            val th = settings.threshold.toFloat()
            return when {
                pct < 50f -> WHITE_CARD
                pct < th -> mix(WHITE_CARD, WARM_CARD, (pct - 50f) / max(1f, th - 50f))
                else -> mix(RED, RED_DEEP, ((pct - th) / max(1f, 100f - th)).coerceIn(0f, 1f))
            }
        }

        private fun borderFor(pct: Float): Int {
            if (paused) return Color.parseColor("#D8D8D2")
            val th = settings.threshold.toFloat()
            return when {
                pct < 50f -> BORDER_NORMAL
                pct < th -> mix(BORDER_NORMAL, BORDER_WARM, (pct - 50f) / max(1f, th - 50f))
                else -> mix(Color.WHITE, Color.parseColor("#FFD9DA"), ((pct - th) / max(1f, 100f - th)).coerceIn(0f, 1f))
            }
        }

        private fun glitchFor(pct: Float): Float {
            if (paused) return 0f
            val th = settings.threshold.toFloat()
            val start = max(50f, th - 10f)
            val base = ((pct - start) / max(1f, 100f - start)).coerceIn(0f, 1f)
            return if (pct >= th) max(base, 0.45f) else base * 0.45f
        }

        // ---------------- onDraw ----------------
        override fun onDraw(canvas: Canvas) {
            super.onDraw(canvas)
            val w = width.toFloat()
            val h = height.toFloat()
            if (w <= 1f || h <= 1f) return
            val pct = shownPct.toFloat().coerceIn(0f, 100f)
            if (hostMode() == MODE_QUICK) drawQuick(canvas, w, h, pct)
            else if (settings.shape == OverlaySettings.SHAPE_CIRCLE) drawCircle(canvas, w, h, pct)
            else drawCapsule(canvas, w, h, pct)
        }

        private fun beginLayer(canvas: Canvas, w: Float, h: Float) {
            val alpha = (settings.opacity / 100f * 255f).roundToInt().coerceIn(0, 255)
            canvas.saveLayerAlpha(0f, 0f, w, h, alpha)
        }

        private fun buildCardPath(w: Float, h: Float, radius: Float) {
            path.reset()
            path.addRoundRect(0f, 0f, w, h, radius, radius, Path.Direction.CW)
        }

        private fun drawCardBase(canvas: Canvas, w: Float, h: Float, radius: Float, pct: Float) {
            val alarm = isAlarm(pct)
            val border = borderFor(pct)
            fill.color = bgFor(pct)
            canvas.drawRoundRect(0f, 0f, w, h, radius, radius, fill)
            // 顶部高光，营造白瓷质感 / 报警时是红色卡面的高光
            fill.color = Color.argb(when { alarm -> 46; paused -> 110; else -> 150 }, 255, 255, 255)
            canvas.drawRoundRect(dp(2f), dp(1.5f), w - dp(2f), h * 0.42f, radius, radius, fill)
            stroke.color = border
            stroke.alpha = if (alarm) 255 else 170
            stroke.strokeWidth = dp(1.1f)
            canvas.drawRoundRect(dp(0.55f), dp(0.55f), w - dp(0.55f), h - dp(0.55f), radius, radius, stroke)
            stroke.alpha = 255
        }

        private fun waveValue(offsetFromNewest: Int, time: Long, phase: Float, glitch: Float): Float {
            if (waveCount == 0) return 0.12f
            val idx = ((waveHead - 1 - offsetFromNewest) % wave.size + wave.size) % wave.size
            val base = wave[idx]
            val t = time / 1000f
            var v = base * (0.72f + 0.28f * sin(t * 6.2f + phase * 1.9f))
            if (glitch > 0.25f) {
                v += (sin(t * 41f + phase * 5.3f) + sin(t * 67f + offsetFromNewest)) * 0.20f * glitch
            }
            return v.coerceIn(0.02f, 1f)
        }

        private fun drawWaves(canvas: Canvas, left: Float, right: Float, cy: Float, amp: Float, accent: Int, pct: Float, glitch: Float, time: Long) {
            val width = right - left
            if (width <= dp(8f)) return
            val ampNow = amp * (0.55f + 0.45f * shownLevel.toFloat())
            val layers = arrayOf(0.85f, 0.48f, 0.26f)
            for (lineIdx in 0 until 3) {
                stroke.color = if (glitch > 0.45f && lineIdx == 0) mix(accent, RED, 0.7f) else accent
                stroke.alpha = (layers[lineIdx] * 255).roundToInt()
                stroke.strokeWidth = dp(if (lineIdx == 0) 1.7f else 1.25f)
                val phase = lineIdx * 0.9f
                path.reset()
                val steps = 22
                for (i in 0..steps) {
                    val f = i / steps.toFloat()
                    val sample = waveValue((f * (waveCount.coerceAtMost(20) - 1).coerceAtLeast(1)).roundToInt(), time, phase, glitch)
                    val envelope = 0.30f + 0.70f * sin((f * 3.14f).toDouble()).toFloat()
                    var y = cy + (lineIdx - 1) * amp * 0.38f + (sample - 0.5f) * 2f * ampNow * envelope
                    if (glitch > 0.3f) {
                        y += sin((i * 1.7f + f * 9f + time / 37f + lineIdx)) * amp * 0.35f * glitch
                    }
                    val x = left + f * width
                    if (i == 0) path.moveTo(x, y) else path.lineTo(x, y)
                }
                canvas.drawPath(path, stroke)
            }
            stroke.alpha = 255
        }

        private fun drawGlitchOverlay(canvas: Canvas, w: Float, h: Float, pct: Float, glitch: Float, time: Long, clipPathNeeded: Boolean) {
            if (glitch < 0.2f) return
            canvas.save()
            if (clipPathNeeded) canvas.clipPath(path)
            val hot = isAlarm(pct)
            // 扫描线（红色卡面上用白色扫描线，否则会看不见）
            val scanAlpha = ((glitch - 0.2f) * 0.36f * 255f).roundToInt().coerceIn(0, 70)
            fill.color = if (hot) Color.argb(scanAlpha, 255, 255, 255) else Color.argb(scanAlpha, 229, 72, 77)
            var y = 0f
            var i = 0
            while (y < h) {
                val thick = if (i % 5 == 0) dp(1.4f) else dp(0.8f)
                canvas.drawRect(0f, y, w, y + thick, fill)
                y += dp(4.2f)
                i++
            }
            // 错位故障条
            val t = time / 1000f
            val bars = 3
            for (k in 0 until bars) {
                val phase = t * (7.3f + k * 2.1f) + k * 1.7f
                val gy = ((sin(phase) * 0.5f + 0.5f) * (h - dp(4f)))
                val gh = dp(1.6f) + dp(2.4f) * abs(sin(phase * 1.9f + k))
                fill.color = if (k % 2 == 0) {
                    if (hot) Color.argb((130 * glitch).roundToInt().coerceIn(0, 190), 255, 255, 255)
                    else Color.argb((110 * glitch).roundToInt().coerceIn(0, 160), 229, 72, 77)
                } else {
                    Color.argb((95 * glitch).roundToInt().coerceIn(0, 140), 0, 220, 255)
                }
                canvas.drawRect(0f, gy, w, gy + gh, fill)
            }
            canvas.restore()
        }

        private fun drawRgbText(canvas: Canvas, text: String, x: Float, baseline: Float, paint: Paint, glitch: Float, center: Boolean) {
            if (glitch < 0.18f) {
                canvas.drawText(text, x, baseline, paint)
                return
            }
            val dx = dp(1.2f) + dp(1.9f) * glitch
            val dy = dp(0.6f) * glitch
            val mainColor = paint.color
            val lightInk = mainColor == Color.WHITE
            paint.color = Color.argb((130 * glitch).roundToInt().coerceIn(0, if (lightInk) 220 else 150), 0, 225, 255)
            canvas.drawText(text, x - dx, baseline + dy, paint)
            paint.color = if (lightInk) Color.argb(150, 45, 8, 12) else Color.argb(135, 255, 36, 72)
            canvas.drawText(text, x + dx, baseline - dy, paint)
            paint.color = mainColor
            canvas.drawText(text, x, baseline, paint)
        }

        // ---------------- 胶囊形态 ----------------
        private fun drawCapsule(canvas: Canvas, w: Float, h: Float, pct: Float) {
            val time = SystemClock.uptimeMillis()
            val radius = h / 2f
            val accent = accentFor(pct)
            val th = settings.threshold
            val alarm = isAlarm(pct)
            val glitch = glitchFor(pct)
            val softInk = if (alarm) Color.parseColor("#FFE4E4") else INK_SOFT
            val mainInk = if (alarm) Color.WHITE else INK

            beginLayer(canvas, w, h)
            buildCardPath(w, h, radius)
            drawCardBase(canvas, w, h, radius, pct)
            if (paused) {
                // subtle amber/grey paused pill accent
                fill.color = Color.parseColor("#B7B8B0")
                canvas.drawCircle(dp(15f), h / 2f, dp(3.0f), fill)
            }
            if (alarm) {
                // make the whole card unmistakably red, even at the tolerance boundary
                fill.color = Color.argb(20, 255, 255, 255)
                canvas.drawRoundRect(dp(1f), h * 0.5f, w - dp(1f), h - dp(1f), radius, radius, fill)
            }

            val left = dp(13f)
            val pctText = if (paused) "暂停" else pct.roundToInt().toString()
            val bigSize = if (paused) h * 0.30f else h * 0.47f
            ink.textSize = bigSize
            ink.color = mainInk
            ink.textAlign = Paint.Align.LEFT
            val fm = ink.fontMetrics
            val baseline = h / 2f - (fm.ascent + fm.descent) / 2f + dp(0.5f)
            drawRgbText(canvas, pctText, left, baseline, ink, glitch, center = false)
            val numW = ink.measureText(pctText)
            val smallSize = h * 0.21f
            body.textSize = smallSize
            body.color = accent
            body.textAlign = Paint.Align.LEFT
            body.alpha = 220
            val pctSignX = left + numW + dp(1.2f)
            if (!paused) canvas.drawText("%", pctSignX, baseline - fm.descent * 0.72f - smallSize * 0.12f, body)
            body.alpha = 255

            val rightStart = if (paused) max(left + numW + dp(42f), dp(76f))
                             else max(pctSignX + dp(10f), left + numW + dp(16f))
            val rightEdge = w - dp(12f)

            // 标签行
            val dotY = dp(15.5f)
            fill.color = if (paused) Color.parseColor("#8D928C") else accent
            canvas.drawCircle(rightStart + dp(3f), dotY, dp(2.3f), fill)
            if (glitch > 0.5f) {
                fill.color = Color.argb(130, 0, 225, 255)
                canvas.drawCircle(rightStart + dp(3f) - dp(1.2f) * glitch, dotY, dp(1.2f), fill)
            }
            bold.textSize = h * 0.165f
            bold.textAlign = Paint.Align.LEFT
            bold.color = softInk
            val label = if (paused) "已暂停 · 继续" else "AI倾向 · 实时"
            canvas.drawText(label, rightStart + dp(9f), dp(18f), bold)

            // 声波线条
            if (rightEdge - rightStart > dp(16f)) {
                val waveCy = h * (if (alarm) 0.53f else 0.59f)
                drawWaves(canvas, rightStart, rightEdge, waveCy, dp(7.5f), accent, pct, glitch, time)
            }

            // 底部进度线与报警刻度
            val trackLeft = left
            val trackRight = rightEdge
            val trackY = h - dp(6.5f)
            stroke.strokeWidth = dp(2.0f)
            stroke.color = if (alarm) Color.argb(140, 255, 255, 255) else Color.argb(105, 23, 38, 44)
            canvas.drawLine(trackLeft, trackY, trackRight, trackY, stroke)
            val fillX = trackLeft + (trackRight - trackLeft) * (if (paused) 0f else pct / 100f)
            stroke.color = accent
            canvas.drawLine(trackLeft, trackY, fillX, trackY, stroke)
            val tickX = trackLeft + (trackRight - trackLeft) * (th / 100f)
            stroke.strokeWidth = dp(2.2f)
            stroke.color = if (alarm) Color.WHITE else mix(INK_SOFT, RED, 0.35f)
            canvas.drawLine(tickX, trackY - dp(2.2f), tickX, trackY + dp(2.2f), stroke)

            // 故障叠层
            drawGlitchOverlay(canvas, w, h, pct, glitch, time, clipPathNeeded = false)
            if (glitch > 0.2f) {
                // 切片重绘文字，形成横向撕裂
                val t = time / 1000f
                for (k in 0 until 2) {
                    val sy = h * (0.32f + 0.28f * k) + sin(t * 5.7f + k * 2.3f) * h * 0.10f
                    val sh = dp(5f) + dp(2f) * k
                    val off = sin(t * (13f + k * 4f)) * dp(5f) * glitch
                    canvas.save()
                    canvas.clipPath(path)
                    canvas.clipRect(0f, sy, w, sy + sh)
                    canvas.translate(off, 0f)
                    ink.color = if (k == 0) Color.argb(160, 0, 225, 255) else Color.argb(150, 45, 8, 12)
                    canvas.drawText(pctText, left, baseline, ink)
                    canvas.restore()
                }
            }
            canvas.restore()
        }

        // ---------------- 圆形形态 ----------------
        private fun drawCircle(canvas: Canvas, w: Float, h: Float, pct: Float) {
            val time = SystemClock.uptimeMillis()
            val r = min(w, h) / 2f
            val centerX = w / 2f
            val centerY = h / 2f
            val accent = accentFor(pct)
            val th = settings.threshold
            val alarm = isAlarm(pct)
            val glitch = glitchFor(pct)
            val softInk = if (alarm) Color.parseColor("#FFE4E4") else INK_SOFT
            val mainInk = if (alarm) Color.WHITE else INK

            beginLayer(canvas, w, h)
            path.reset()
            path.addCircle(centerX, centerY, r, Path.Direction.CW)
            drawCardBaseCircle(canvas, centerX, centerY, r, pct)

            // 环形进度
            val ringR = r - dp(7f)
            ovalRect.set(centerX - ringR, centerY - ringR, centerX + ringR, centerY + ringR)
            stroke.strokeWidth = dp(4.4f)
            stroke.color = if (alarm) Color.argb(130, 255, 255, 255) else Color.argb(90, 23, 38, 44)
            canvas.drawArc(ovalRect, -90f, 360f, false, stroke)
            stroke.color = accent
            if (!paused && pct > 0.4f) canvas.drawArc(ovalRect, -90f, 360f * pct / 100f, false, stroke)

            // 报警刻度
            val tickAngle = Math.toRadians((-90f + 360f * th / 100f).toDouble())
            val tx1 = centerX + cos(tickAngle).toFloat() * (ringR - dp(4.6f))
            val ty1 = centerY + sin(tickAngle).toFloat() * (ringR - dp(4.6f))
            val tx2 = centerX + cos(tickAngle).toFloat() * (ringR + dp(4.6f))
            val ty2 = centerY + sin(tickAngle).toFloat() * (ringR + dp(4.6f))
            stroke.strokeWidth = dp(1.8f)
            stroke.color = if (alarm) Color.WHITE else INK_SOFT
            canvas.drawLine(tx1, ty1, tx2, ty2, stroke)

            // 小标签
            bold.textAlign = Paint.Align.CENTER
            bold.textSize = dp(9.5f)
            bold.color = softInk
            canvas.drawText(if (paused) "已暂停" else "AI倾向", centerX, centerY - r * 0.25f, bold)

            // 大数字
            val pctText = if (paused) "暂停" else pct.roundToInt().toString()
            ink.textAlign = Paint.Align.CENTER
            ink.textSize = if (paused) r * 0.36f else r * 0.56f
            ink.color = mainInk
            val fm = ink.fontMetrics
            val baseline = centerY + (if (paused) r * 0.14f else r * 0.22f) - (fm.ascent + fm.descent) / 2f
            drawRgbText(canvas, pctText, centerX - dp(1.5f), baseline, ink, glitch, center = true)
            if (!paused) {
                body.textAlign = Paint.Align.LEFT
                body.textSize = r * 0.20f
                body.color = accent
                val numW = ink.measureText(pctText)
                canvas.drawText("%", centerX + numW * 0.5f - dp(0.5f), baseline - fm.descent * 0.5f, body)
            }

            // 底部声波线条
            val waveLeft = centerX - r * 0.55f
            val waveRight = centerX + r * 0.55f
            drawWaves(canvas, waveLeft, waveRight, centerY + r * 0.60f, r * 0.10f, accent, pct, glitch, time)
            if (paused) {
                bold.textAlign = Paint.Align.CENTER
                bold.textSize = dp(8.5f)
                bold.color = Color.parseColor("#8D928C")
                canvas.drawText("点按继续", centerX, centerY + r * 0.42f, bold)
            }

            drawGlitchOverlay(canvas, w, h, pct, glitch, time, clipPathNeeded = true)
            if (glitch > 0.2f) {
                val t = time / 1000f
                for (k in 0 until 2) {
                    val sy = centerY - r * 0.1f + k * r * 0.35f + sin(t * 5.3f + k * 2.1f) * r * 0.08f
                    val sh = dp(5f) + dp(2f) * k
                    val off = sin(t * (12f + k * 3.5f)) * dp(4f) * glitch
                    canvas.save()
                    canvas.clipPath(path)
                    canvas.clipRect(0f, sy, w, sy + sh)
                    canvas.translate(off, 0f)
                    ink.textAlign = Paint.Align.CENTER
                    ink.color = if (k == 0) Color.argb(160, 0, 225, 255) else Color.argb(150, 45, 8, 12)
                    canvas.drawText(pctText, centerX - dp(1.5f), baseline, ink)
                    canvas.restore()
                }
            }
            canvas.restore()
        }

        private fun drawCardBaseCircle(canvas: Canvas, cx: Float, cy: Float, r: Float, pct: Float) {
            val alarm = isAlarm(pct)
            val border = borderFor(pct)
            fill.color = bgFor(pct)
            canvas.drawCircle(cx, cy, r, fill)
            fill.color = Color.argb(when { alarm -> 46; paused -> 110; else -> 150 }, 255, 255, 255)
            canvas.drawCircle(cx, cy - r * 0.18f, r * 0.74f, fill)
            stroke.color = border
            stroke.alpha = if (alarm) 255 else 170
            stroke.strokeWidth = dp(1.1f)
            canvas.drawCircle(cx, cy, r - dp(0.55f), stroke)
            stroke.alpha = 255
        }

        // ---------------- 快捷操作条（暂停/继续 · 设置 · 收起 · 回APP · 关闭） ----------------
        private fun drawQuick(canvas: Canvas, w: Float, h: Float, pct: Float) {
            val time = SystemClock.uptimeMillis()
            val radius = h / 2f
            val accent = accentFor(pct)
            val alarm = isAlarm(pct)
            val glitch = glitchFor(pct)

            beginLayer(canvas, w, h)
            buildCardPath(w, h, radius)
            drawCardBase(canvas, w, h, radius, pct)
            drawGlitchOverlay(canvas, w, h, pct, glitch, time, clipPathNeeded = false)

            val padX = dp(5f)
            val gap = dp(1.5f)
            val cells = 5
            val cellW = (w - padX * 2f - gap * (cells - 1)) / cells
            val iconCy = h * 0.35f
            val labelBaseline = h * 0.80f
            val labels = arrayOf(if (paused) "继续" else "暂停", "设置", "收起", "回APP", "关闭")
            val baseInk = if (alarm) Color.WHITE else INK_SOFT

            for (i in 0 until cells) {
                val x0 = padX + i * (cellW + gap)
                quickRects[i].set(x0, 0f, x0 + cellW, h)
                val cx = x0 + cellW / 2f
                val iconColor = when {
                    alarm -> Color.WHITE
                    i == 0 -> TEAL
                    i == 4 -> mix(INK_SOFT, RED, 0.35f)
                    else -> baseInk
                }
                stroke.color = iconColor
                stroke.strokeWidth = dp(1.7f)
                when (i) {
                    0 -> { // 暂停（双竖线） / 继续（播放三角）
                        if (paused) {
                            path.reset()
                            path.moveTo(cx - dp(2.8f), iconCy - dp(4.6f))
                            path.lineTo(cx + dp(4.2f), iconCy)
                            path.lineTo(cx - dp(2.8f), iconCy + dp(4.6f))
                            path.close()
                            fill.color = iconColor
                            canvas.drawPath(path, fill)
                        } else {
                            stroke.strokeWidth = dp(2.3f)
                            canvas.drawLine(cx - dp(2.8f), iconCy - dp(4.2f), cx - dp(2.8f), iconCy + dp(4.2f), stroke)
                            canvas.drawLine(cx + dp(2.8f), iconCy - dp(4.2f), cx + dp(2.8f), iconCy + dp(4.2f), stroke)
                        }
                    }
                    1 -> drawGear(canvas, cx, iconCy, dp(5.0f), iconColor)
                    2 -> { // 收起：向上的折线
                        path.reset()
                        path.moveTo(cx - dp(4.5f), iconCy + dp(2f))
                        path.lineTo(cx, iconCy - dp(2.4f))
                        path.lineTo(cx + dp(4.5f), iconCy + dp(2f))
                        canvas.drawPath(path, stroke)
                    }
                    3 -> { // 回APP：圆角窗口 + 斜向箭头
                        val r2 = dp(4.6f)
                        path.reset()
                        path.addRoundRect(cx - r2, iconCy - r2, cx + r2, iconCy + r2, dp(1.8f), dp(1.8f), Path.Direction.CW)
                        canvas.drawPath(path, stroke)
                        stroke.strokeWidth = dp(1.5f)
                        canvas.drawLine(cx - dp(0.6f), iconCy + dp(0.6f), cx + dp(2.3f), iconCy - dp(2.3f), stroke)
                        path.reset()
                        path.moveTo(cx + dp(0.2f), iconCy - dp(2.3f))
                        path.lineTo(cx + dp(2.3f), iconCy - dp(2.3f))
                        path.lineTo(cx + dp(2.3f), iconCy - dp(0.2f))
                        canvas.drawPath(path, stroke)
                    }
                    4 -> {
                        canvas.drawLine(cx - dp(3.8f), iconCy - dp(3.8f), cx + dp(3.8f), iconCy + dp(3.8f), stroke)
                        canvas.drawLine(cx + dp(3.8f), iconCy - dp(3.8f), cx - dp(3.8f), iconCy + dp(3.8f), stroke)
                    }
                }
                bold.textAlign = Paint.Align.CENTER
                bold.textSize = h * 0.20f
                bold.color = iconColor
                canvas.drawText(labels[i], cx, labelBaseline, bold)
                if (i < cells - 1) {
                    stroke.color = if (alarm) Color.argb(80, 255, 255, 255) else Color.argb(46, 23, 38, 44)
                    stroke.strokeWidth = dp(1f)
                    val dx = x0 + cellW + gap / 2f
                    canvas.drawLine(dx, h * 0.28f, dx, h * 0.72f, stroke)
                }
            }
            // 底部细进度线
            val progY = h - dp(3f)
            stroke.strokeWidth = dp(2f)
            stroke.color = if (alarm) Color.argb(90, 255, 255, 255) else Color.argb(95, 23, 38, 44)
            canvas.drawLine(radius * 0.6f, progY, w - radius * 0.6f, progY, stroke)
            stroke.color = accent
            canvas.drawLine(radius * 0.6f, progY, radius * 0.6f + (w - radius * 1.2f) * (if (paused) 0f else pct / 100f), progY, stroke)
            canvas.restore()
        }

        private fun drawGear(canvas: Canvas, cx: Float, cy: Float, radius: Float, color: Int) {
            stroke.color = color
            stroke.strokeWidth = dp(1.6f)
            canvas.drawCircle(cx, cy, radius * 0.78f, stroke)
            fill.color = color
            canvas.drawCircle(cx, cy, radius * 0.23f, fill)
            stroke.strokeWidth = dp(1.5f)
            for (i in 0 until 6) {
                val a = Math.toRadians((i * 60).toDouble())
                val dx = cos(a).toFloat()
                val dy = sin(a).toFloat()
                canvas.drawLine(cx + dx * radius * 0.80f, cy + dy * radius * 0.80f,
                    cx + dx * radius * 1.12f, cy + dy * radius * 1.12f, stroke)
            }
        }

        private val TEAL = Color.parseColor("#0FA39B")
        private val AMBER = Color.parseColor("#D9830A")
        private val RED = Color.parseColor("#E5484D")
        private val INK = Color.parseColor("#14242A")
        private val INK_SOFT = Color.parseColor("#4C5F63")
        private val DARK_RED = Color.parseColor("#B8171D")
        private val WHITE_CARD = Color.parseColor("#FBFFFFFF")
        private val WARM_CARD = Color.parseColor("#FFF9F1")
        private val RED_CARD = Color.parseColor("#FFF0F1")
        private val BORDER_NORMAL = Color.parseColor("#DCE5E2")
        private val BORDER_WARM = Color.parseColor("#EBCB9E")
    }
}
