package com.voicetrace.android

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RadialGradient
import android.graphics.RectF
import android.graphics.Shader
import android.graphics.SweepGradient
import android.graphics.Typeface
import android.os.SystemClock
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.exp
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sin

/** Transparent-background floating gauge: only the live suspicion dial is drawn. */
class OverlayDialView(
    context: Context,
    private val windowManager: WindowManager,
    private val params: WindowManager.LayoutParams,
    private val onClose: () -> Unit,
) : View(context) {
    private var targetPct = 0.0
    private var shownPct = 0.0
    private var targetLevel = 0.0
    private var shownLevel = 0.0
    private var lastFrame = 0L
    private var running = false
    private var lastUpdateAt = 0L
    private var alarmPhase = 0f
    private var alarm = false

    private val density = resources.displayMetrics.density
    private fun dp(v: Float) = v * density

    private val arcPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE; strokeCap = Paint.Cap.ROUND }
    private val tickPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { strokeCap = Paint.Cap.ROUND }
    private val needlePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { strokeCap = Paint.Cap.ROUND }
    private val textPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { textAlign = Paint.Align.CENTER; typeface = Typeface.create("sans-serif-condensed", Typeface.BOLD) }
    private val smallPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { textAlign = Paint.Align.CENTER; typeface = Typeface.create("sans-serif", Typeface.NORMAL) }
    private val hubPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.FILL }
    private val glowPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.FILL }
    private val triPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.FILL }
    private val triStroke = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE; strokeJoin = Paint.Join.ROUND }
    private val triPath = Path()
    private val arcRect = RectF()

    private var downRawX = 0f
    private var downRawY = 0f
    private var downX = 0
    private var downY = 0
    private var dragging = false
    private var downAt = 0L

    init {
        setLayerType(LAYER_TYPE_HARDWARE, null)
        isClickable = true
        isLongClickable = true
    }

    fun setTarget(pct: Double, level: Double) {
        if (pct.isFinite()) targetPct = pct.coerceIn(0.0, 100.0)
        if (level.isFinite()) targetLevel = level.coerceIn(0.0, 1.0)
        lastUpdateAt = SystemClock.uptimeMillis()
        if (!running) {
            running = true
            lastFrame = SystemClock.uptimeMillis()
            postOnAnimation(frameRunnable)
        }
    }

    private val frameRunnable = object : Runnable {
        override fun run() {
            if (!running) return
            val now = SystemClock.uptimeMillis()
            val dt = ((now - lastFrame).coerceIn(0, 80)) / 1000.0
            lastFrame = now
            val k = 1.0 - exp(-dt * 7.0)
            shownPct += (targetPct - shownPct) * k
            shownLevel += (targetLevel - shownLevel) * k
            if (!alarm && shownPct >= 70.0) alarm = true
            else if (alarm && shownPct < 60.0) alarm = false
            if (alarm) alarmPhase = ((now % 900) / 900f)
            invalidate()
            postOnAnimation(this)
        }
    }

    override fun onDetachedFromWindow() {
        running = false
        super.onDetachedFromWindow()
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val w = width.toFloat()
        val h = height.toFloat()
        val cx = w / 2f
        val cy = h * 0.54f
        val r = min(w, h) * 0.34f
        val pct = shownPct
        val critical = pct >= 80.0
        val redMix = ((pct - 35.0) / 55.0).coerceIn(0.0, 1.0).toFloat()
        val accent = blend(0xFF39E6D0.toInt(), 0xFFFF3B30.toInt(), redMix)
        val warm = blend(0xFF39E6D0.toInt(), 0xFFFFB21C.toInt(), (redMix * 1.6f).coerceAtMost(1f))

        // Soft glow hugging the arc only (no rectangular panel/background)
        val glowAlpha = (30 + 80 * redMix + if (alarm) (sin(alarmPhase * 2 * Math.PI).toFloat() * 0.5f + 0.5f) * 46 else 0f).toInt().coerceIn(0, 180)
        glowPaint.shader = RadialGradient(cx, cy, r * 1.28f,
            intArrayOf(Color.argb(glowAlpha, Color.red(accent), Color.green(accent), Color.blue(accent)), Color.TRANSPARENT),
            floatArrayOf(0.68f, 1f), Shader.TileMode.CLAMP)
        canvas.drawCircle(cx, cy, r * 1.28f, glowPaint)

        val stroke = dp(9f)
        val startAngle = 150f
        val sweep = 240f
        arcPaint.strokeWidth = stroke
        arcRect.set(cx - r, cy - r, cx + r, cy + r)
        arcPaint.shader = null
        arcPaint.color = Color.argb(150, 20, 36, 44)
        canvas.drawArc(arcRect, startAngle, sweep, false, arcPaint)

        // tick marks
        for (i in 0..20) {
            val a = Math.toRadians((startAngle + sweep * i / 20.0))
            val inner = r + stroke * 0.72f
            val outer = inner + if (i % 5 == 0) dp(8f) else dp(4f)
            tickPaint.strokeWidth = if (i % 5 == 0) dp(2.2f) else dp(1.2f)
            tickPaint.color = if (i >= 14) Color.argb(220, 255, 86, 70) else Color.argb(170, 120, 190, 200)
            canvas.drawLine(cx + cos(a).toFloat() * inner, cy + sin(a).toFloat() * inner,
                cx + cos(a).toFloat() * outer, cy + sin(a).toFloat() * outer, tickPaint)
        }

        // progress arc with sweep gradient teal -> amber -> red
        val colors = intArrayOf(0xFF2BD4C4.toInt(), 0xFF45E0A0.toInt(), 0xFFFFB21C.toInt(), 0xFFFF5A2E.toInt(), 0xFFFF2D2D.toInt())
        val positions = floatArrayOf(0f, 0.28f, 0.56f, 0.78f, 1f)
        arcPaint.shader = SweepGradient(cx, cy, colors, positions)
        arcPaint.strokeWidth = stroke
        val matrix = android.graphics.Matrix()
        matrix.setRotate(startAngle - 90f, cx, cy)
        arcPaint.shader.setLocalMatrix(matrix)
        val prog = (pct / 100.0 * sweep).toFloat().coerceAtLeast(0.6f)
        canvas.drawArc(arcRect, startAngle, prog, false, arcPaint)

        // needle
        val angle = Math.toRadians(startAngle + sweep * pct / 100.0)
        val nx = cos(angle).toFloat()
        val ny = sin(angle).toFloat()
        needlePaint.strokeWidth = dp(3.2f)
        needlePaint.color = if (alarm) Color.rgb(255, 70, 56) else blend(0xFFB8F7EE.toInt(), 0xFFFFC766.toInt(), redMix)
        canvas.drawLine(cx - nx * r * 0.16f, cy - ny * r * 0.16f, cx + nx * r * 0.86f, cy + ny * r * 0.86f, needlePaint)
        hubPaint.color = if (alarm) Color.rgb(255, 74, 58) else Color.rgb(60, 210, 198)
        canvas.drawCircle(cx, cy, dp(8f), hubPaint)
        hubPaint.color = Color.argb(230, 12, 22, 26)
        canvas.drawCircle(cx, cy, dp(3.4f), hubPaint)

        // percentage text
        textPaint.textSize = dp(46f)
        textPaint.color = if (alarm) Color.rgb(255, 86, 72) else Color.rgb(225, 251, 248)
        val label = if (lastUpdateAt == 0L) "--" else pct.roundToInt().toString()
        canvas.drawText(label, cx, cy + r * 0.66f, textPaint)
        val pW = textPaint.measureText(label)
        smallPaint.textSize = dp(11f)
        smallPaint.color = Color.argb(220, 160, 220, 224)
        canvas.drawText("%  AI倾向", cx + pW / 2f + dp(8f), cy + r * 0.66f, smallPaint)

        smallPaint.textSize = dp(10.5f)
        smallPaint.color = if (alarm) Color.rgb(255, 120, 100) else Color.argb(200, 130, 200, 205)
        val srcText = if (CaptureController.source == CaptureSource.PLAYBACK) "PLAYBACK · 系统播放" else "MIC · 麦克风"
        canvas.drawText(srcText, cx, cy - r * 0.52f, smallPaint)

        // Yellow warning triangle only when alarm (>= 70%, releases below 60%)
        if (alarm) {
            val pulse = 0.72f + 0.28f * (sin(alarmPhase * 2 * Math.PI).toFloat() * 0.5f + 0.5f)
            val tx = cx + r * 0.78f
            val ty = cy - r * 0.92f
            val s = dp(19f)
            triPath.reset()
            triPath.moveTo(tx, ty - s * 0.92f)
            triPath.lineTo(tx + s * 0.95f, ty + s * 0.70f)
            triPath.lineTo(tx - s * 0.95f, ty + s * 0.70f)
            triPath.close()
            triPaint.color = Color.argb((255 * pulse).toInt().coerceIn(180, 255), 255, 205, 46)
            canvas.drawPath(triPath, triPaint)
            triStroke.strokeWidth = dp(1.8f)
            triStroke.color = Color.rgb(38, 24, 4)
            canvas.drawPath(triPath, triStroke)
            val exPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                color = Color.rgb(30, 18, 2); strokeWidth = dp(3f); strokeCap = Paint.Cap.ROUND; style = Paint.Style.STROKE
            }
            canvas.drawLine(tx, ty - s * 0.28f, tx, ty + s * 0.24f, exPaint)
            hubPaint.color = Color.rgb(30, 18, 2)
            canvas.drawCircle(tx, ty + s * 0.50f, dp(1.9f), hubPaint)
        }

        // subtle edge ring when critical
        if (critical) {
            val a = (90 + 90 * (sin(alarmPhase * 2 * Math.PI).toFloat() * 0.5f + 0.5f)).toInt()
            arcPaint.shader = null
            arcPaint.color = Color.argb(a, 255, 60, 48)
            arcPaint.strokeWidth = dp(2f)
            canvas.drawCircle(cx, cy, r * 1.25f, arcPaint)
        }
    }

    private fun blend(c1: Int, c2: Int, t: Float): Int {
        val tt = t.coerceIn(0f, 1f)
        return Color.rgb(
            (Color.red(c1) + (Color.red(c2) - Color.red(c1)) * tt).toInt(),
            (Color.green(c1) + (Color.green(c2) - Color.green(c1)) * tt).toInt(),
            (Color.blue(c1) + (Color.blue(c2) - Color.blue(c1)) * tt).toInt(),
        )
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                downRawX = event.rawX; downRawY = event.rawY
                downX = params.x; downY = params.y
                dragging = false
                downAt = SystemClock.uptimeMillis()
                return true
            }
            MotionEvent.ACTION_MOVE -> {
                val dx = event.rawX - downRawX
                val dy = event.rawY - downRawY
                if (abs(dx) > dp(4f) || abs(dy) > dp(4f)) dragging = true
                if (dragging) {
                    params.x = downX + dx.toInt()
                    params.y = downY + dy.toInt()
                    try { windowManager.updateViewLayout(this, params) } catch (_: Exception) {}
                }
                return true
            }
            MotionEvent.ACTION_UP -> {
                if (!dragging && SystemClock.uptimeMillis() - downAt > 600) {
                    onClose()
                }
                return true
            }
        }
        return super.onTouchEvent(event)
    }
}
