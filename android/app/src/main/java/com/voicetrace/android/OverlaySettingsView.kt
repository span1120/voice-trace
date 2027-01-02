package com.voicetrace.android

import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.SeekBar
import android.widget.Switch
import android.widget.TextView

/**
 * 白瓷简约风悬浮窗设置面板（原生 View 构建，无 XML 布局）。
 * 分「外观」「报警与交互」两组，所有更改在点「完成」后写回并立即生效。
 */
class OverlaySettingsView(
    context: Context,
    initial: OverlaySettings,
    private val onDone: (OverlaySettings) -> Unit,
) : FrameLayout(context) {

    private val density = resources.displayMetrics.density
    private fun dp(v: Float) = v * density
    private fun sp(v: Float) = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_SP, v, resources.displayMetrics)

    private var cur = initial
    private var suppress = false

    private val ink = Color.parseColor("#17262C")
    private val muted = Color.parseColor("#75858A")
    private val teal = Color.parseColor("#0FA39B")
    private val tealSoft = Color.parseColor("#E4F5F3")
    private val track = Color.parseColor("#E7ECEA")
    private val card = Color.parseColor("#FCFFFFFF")
    private val line = Color.parseColor("#E4EAE8")

    private lateinit var shapeGroup: LinearLayout
    private lateinit var sizeGroup: LinearLayout
    private lateinit var opacitySeek: SeekBar
    private lateinit var opacityVal: TextView
    private lateinit var thresholdSeek: SeekBar
    private lateinit var thresholdVal: TextView
    private lateinit var lockSwitch: Switch
    private lateinit var passSwitch: Switch
    private lateinit var vibrateSwitch: Switch
    private lateinit var thresholdHint: TextView

    init {
        setPadding((4 * density).toInt(), (4 * density).toInt(), (4 * density).toInt(), (4 * density).toInt())
        setBackgroundColor(Color.TRANSPARENT)

        val sheet = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            background = roundBg(card, line, 26f, 1f)
            setPadding(dpInt(16f), dpInt(14f), dpInt(16f), dpInt(12f))
            clipToOutline = true
        }
        addView(sheet, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT))

        // ---------- header ----------
        val header = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val title = TextView(context).apply {
            text = "悬浮窗设置"
            setTextColor(ink)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 18f)
            typeface = Typeface.create("sans-serif", Typeface.BOLD)
        }
        header.addView(title, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        val close = TextView(context).apply {
            text = "×"
            setTextColor(muted)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 22f)
            gravity = Gravity.CENTER
            setPadding(dpInt(10f), 0, dpInt(2f), 0)
            setOnClickListener { onDone(cur) }
        }
        header.addView(close)
        sheet.addView(header, LinearLayout.LayoutParams(LayoutParams.MATCH_PARENT, dpInt(38f)))

        val subtitle = TextView(context).apply {
            text = "白瓷轻卡 · 实时声鉴"
            setTextColor(muted)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
            setPadding(0, 0, 0, dpInt(4f))
        }
        sheet.addView(subtitle)

        // ---------- scroll content ----------
        val scroll = ScrollView(context).apply { isVerticalScrollBarEnabled = false }
        val content = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
        scroll.addView(content, ViewGroup.LayoutParams(LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        sheet.addView(scroll, LinearLayout.LayoutParams(LayoutParams.MATCH_PARENT, 0, 1f))

        content.addView(sectionLabel("外观"))
        shapeGroup = segmented(cur.shape, arrayOf("胶囊", "圆形")) { idx ->
            if (!suppress) cur = cur.copy(shape = idx)
            refreshSegments()
        }
        content.addView(labeledRow("形状", shapeGroup))
        sizeGroup = segmented(cur.size, arrayOf("小", "中", "大")) { idx ->
            if (!suppress) cur = cur.copy(size = idx)
            refreshSegments()
        }
        content.addView(labeledRow("尺寸", sizeGroup))
        refreshSegments()

        opacityVal = valueText()
        opacitySeek = styledSeek(40, 100, cur.opacity) { v ->
            if (!suppress) cur = cur.copy(opacity = v)
            opacityVal.text = "$v%"
        }
        content.addView(seekRow("透明度", opacitySeek, opacityVal))

        content.addView(sectionLabel("报警与交互"))
        // Create the hint before the seek bar so no framework callback fired during
        // attach/restore can ever touch an uninitialized lateinit TextView.
        thresholdHint = TextView(context).apply {
            text = "达到 ${cur.threshold}% 进入红色报警，回落到 ${cur.threshold - 10}% 解除 · 80% 以上高危"
            setTextColor(muted)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 10.5f)
            setPadding(dpInt(2f), 0, 0, dpInt(6f))
        }
        thresholdVal = valueText()
        thresholdSeek = styledSeek(60, 85, cur.threshold) { v ->
            if (!suppress) cur = cur.copy(threshold = v)
            thresholdVal.text = "$v%"
            thresholdHint.text = "达到 $v% 进入红色报警，回落到 ${v - 10}% 解除 · 80% 以上高危"
        }
        content.addView(seekRow("报警线", thresholdSeek, thresholdVal))
        content.addView(thresholdHint)

        lockSwitch = styledSwitch(cur.locked) { on ->
            if (!suppress) cur = cur.copy(locked = on)
        }
        content.addView(switchRow("锁定位置", "开启后不可拖动，轻点与设置仍可用", lockSwitch))

        passSwitch = styledSwitch(cur.clickThrough) { on ->
            if (!suppress) cur = cur.copy(clickThrough = on)
        }
        content.addView(switchRow("点击穿透", "悬浮窗不拦截触摸，回 APP 点「悬浮窗」恢复", passSwitch))

        vibrateSwitch = styledSwitch(cur.vibrate) { on ->
            if (!suppress) cur = cur.copy(vibrate = on)
        }
        content.addView(switchRow("震动提醒", "越过报警线时震动一次", vibrateSwitch))

        // ---------- footer ----------
        val footer = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dpInt(10f), 0, 0)
        }
        val reset = TextView(context).apply {
            text = "恢复默认"
            gravity = Gravity.CENTER
            setTextColor(muted)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
            typeface = Typeface.create("sans-serif", Typeface.BOLD)
            background = roundBg(Color.parseColor("#F1F4F2"), 0, 14f, 0f)
            setOnClickListener { applyDefaults() }
        }
        footer.addView(reset, LinearLayout.LayoutParams(0, dpInt(44f), 1f).apply { rightMargin = dpInt(10f) })
        val done = TextView(context).apply {
            text = "完成"
            gravity = Gravity.CENTER
            setTextColor(Color.WHITE)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
            typeface = Typeface.create("sans-serif", Typeface.BOLD)
            background = roundBg(teal, 0, 14f, 0f)
            setOnClickListener { onDone(cur) }
        }
        footer.addView(done, LinearLayout.LayoutParams(0, dpInt(44f), 1.5f))
        sheet.addView(footer, LinearLayout.LayoutParams(LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
    }

    private fun dpInt(v: Float) = dp(v).toInt()

    private fun roundBg(fill: Int, stroke: Int, radiusDp: Float, strokeDp: Float): GradientDrawable {
        return GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            cornerRadius = dp(radiusDp)
            setColor(fill)
            if (strokeDp > 0f) setStroke(dp(strokeDp).toInt().coerceAtLeast(1), stroke)
        }
    }

    private fun sectionLabel(text: String): TextView = TextView(context).apply {
        this.text = text
        setTextColor(muted)
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
        typeface = Typeface.create("sans-serif", Typeface.BOLD)
        letterSpacing = 0.12f
        setPadding(dpInt(2f), dpInt(10f), 0, dpInt(4f))
    }

    private fun valueText(): TextView = TextView(context).apply {
        setTextColor(teal)
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f)
        typeface = Typeface.create("sans-serif", Typeface.BOLD)
        gravity = Gravity.END or Gravity.CENTER_VERTICAL
    }

    private fun rowLabel(text: String): TextView = TextView(context).apply {
        this.text = text
        setTextColor(ink)
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 13.5f)
        gravity = Gravity.CENTER_VERTICAL
    }

    private fun labeledRow(label: String, control: View): LinearLayout {
        val row = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            minimumHeight = dpInt(40f)
        }
        row.addView(rowLabel(label), LinearLayout.LayoutParams(dpInt(58f), ViewGroup.LayoutParams.WRAP_CONTENT))
        row.addView(control, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        return row
    }

    private fun segmented(initialIndex: Int, labels: Array<String>, onPick: (Int) -> Unit): LinearLayout {
        val group = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            background = roundBg(Color.parseColor("#F0F3F1"), 0, 13f, 0f)
            setPadding(dpInt(3f), dpInt(3f), dpInt(3f), dpInt(3f))
        }
        labels.forEachIndexed { idx, label ->
            val b = TextView(context).apply {
                text = label
                gravity = Gravity.CENTER
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f)
                typeface = Typeface.create("sans-serif", Typeface.BOLD)
                tag = idx
                setOnClickListener { onPick(idx) }
            }
            group.addView(b, LinearLayout.LayoutParams(0, dpInt(30f), 1f).apply {
                if (idx > 0) leftMargin = dpInt(3f)
            })
        }
        group.tag = initialIndex
        return group
    }

    private fun refreshSegments() {
        paintSegmentGroup(shapeGroup, cur.shape)
        paintSegmentGroup(sizeGroup, cur.size)
    }

    private fun paintSegmentGroup(group: LinearLayout, selected: Int) {
        for (i in 0 until group.childCount) {
            val b = group.getChildAt(i) as? TextView ?: continue
            val on = i == selected
            b.setTextColor(if (on) teal else muted)
            b.background = if (on) roundBg(Color.WHITE, line, 10f, 1f) else null
        }
    }

    private fun styledSeek(min: Int, max: Int, value: Int, onChange: (Int) -> Unit): SeekBar {
        val sb = SeekBar(context)
        sb.max = max - min
        sb.progress = (value - min).coerceIn(0, max - min)
        sb.progressTintList = ColorStateList.valueOf(teal)
        sb.thumbTintList = ColorStateList.valueOf(teal)
        sb.progressBackgroundTintList = ColorStateList.valueOf(track)
        sb.splitTrack = false
        sb.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(seekBar: SeekBar?, progress: Int, fromUser: Boolean) {
                onChange(min + progress)
            }
            override fun onStartTrackingTouch(seekBar: SeekBar?) {}
            override fun onStopTrackingTouch(seekBar: SeekBar?) {}
        })
        return sb
    }

    private fun seekRow(label: String, seek: SeekBar, value: TextView): LinearLayout {
        val row = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            minimumHeight = dpInt(40f)
        }
        row.addView(rowLabel(label), LinearLayout.LayoutParams(dpInt(58f), ViewGroup.LayoutParams.WRAP_CONTENT))
        row.addView(seek, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(value, LinearLayout.LayoutParams(dpInt(46f), ViewGroup.LayoutParams.WRAP_CONTENT))
        return row
    }

    private fun styledSwitch(checked: Boolean, onChange: (Boolean) -> Unit): Switch {
        // Plain platform Switch (no AppCompat theme inflation in a Service context).
        val sw = Switch(context)
        sw.isChecked = checked
        sw.thumbTintList = ColorStateList(arrayOf(intArrayOf(android.R.attr.state_checked), intArrayOf()), intArrayOf(teal, Color.parseColor("#FFFFFF")))
        sw.trackTintList = ColorStateList(arrayOf(intArrayOf(android.R.attr.state_checked), intArrayOf()), intArrayOf(Color.parseColor("#8FD9D3"), Color.parseColor("#DDE4E1")))
        sw.setOnCheckedChangeListener { _, isChecked -> onChange(isChecked) }
        return sw
    }

    private fun switchRow(title: String, hint: String, sw: Switch): LinearLayout {
        val row = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            minimumHeight = dpInt(40f)
            setPadding(0, dpInt(2f), 0, dpInt(2f))
        }
        val texts = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
        texts.addView(TextView(context).apply {
            text = title
            setTextColor(ink)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 13.5f)
        })
        texts.addView(TextView(context).apply {
            text = hint
            setTextColor(muted)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 10f)
            setPadding(0, dpInt(1f), 0, 0)
        })
        row.addView(texts, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(sw, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        // keep the reference reachable for default reset
        when (title) {
            "锁定位置" -> lockSwitch = sw
            "点击穿透" -> passSwitch = sw
            "震动提醒" -> vibrateSwitch = sw
        }
        return row
    }

    private fun applyDefaults() {
        suppress = true
        cur = OverlaySettings()
        shapeGroup.tag = cur.shape
        sizeGroup.tag = cur.size
        refreshSegments()
        opacitySeek.progress = cur.opacity - 40
        opacityVal.text = "${cur.opacity}%"
        thresholdSeek.progress = cur.threshold - 60
        thresholdVal.text = "${cur.threshold}%"
        thresholdHint.text = "达到 ${cur.threshold}% 进入红色报警，回落到 ${cur.threshold - 10}% 解除 · 80% 以上高危"
        lockSwitch.isChecked = cur.locked
        passSwitch.isChecked = cur.clickThrough
        vibrateSwitch.isChecked = cur.vibrate
        suppress = false
    }
}
