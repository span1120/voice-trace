package com.voicetrace.android

import android.content.Context

/** 悬浮窗外观与交互设置（保存在本机 SharedPreferences）。 */
data class OverlaySettings(
    val shape: Int = SHAPE_CAPSULE,
    val size: Int = SIZE_M,
    val opacity: Int = 85,
    val threshold: Int = 70,
    val locked: Boolean = false,
    val clickThrough: Boolean = false,
    val vibrate: Boolean = true,
) {
    companion object {
        const val SHAPE_CAPSULE = 0
        const val SHAPE_CIRCLE = 1
        const val SIZE_S = 0
        const val SIZE_M = 1
        const val SIZE_L = 2

        private const val PREFS = "vt_overlay_prefs"
        private const val K_SHAPE = "shape"
        private const val K_SIZE = "size"
        private const val K_OPACITY = "opacity"
        private const val K_THRESHOLD = "threshold"
        private const val K_LOCKED = "locked"
        private const val K_CLICK_THROUGH = "click_through"
        private const val K_VIBRATE = "vibrate"

        fun load(ctx: Context): OverlaySettings {
            val p = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            return OverlaySettings(
                shape = p.getInt(K_SHAPE, SHAPE_CAPSULE).coerceIn(0, 1),
                size = p.getInt(K_SIZE, SIZE_M).coerceIn(0, 2),
                opacity = p.getInt(K_OPACITY, 85).coerceIn(40, 100),
                threshold = p.getInt(K_THRESHOLD, 70).coerceIn(60, 85),
                locked = p.getBoolean(K_LOCKED, false),
                clickThrough = p.getBoolean(K_CLICK_THROUGH, false),
                vibrate = p.getBoolean(K_VIBRATE, true),
            )
        }

        fun save(ctx: Context, s: OverlaySettings) {
            ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
                .putInt(K_SHAPE, s.shape.coerceIn(0, 1))
                .putInt(K_SIZE, s.size.coerceIn(0, 2))
                .putInt(K_OPACITY, s.opacity.coerceIn(40, 100))
                .putInt(K_THRESHOLD, s.threshold.coerceIn(60, 85))
                .putBoolean(K_LOCKED, s.locked)
                .putBoolean(K_CLICK_THROUGH, s.clickThrough)
                .putBoolean(K_VIBRATE, s.vibrate)
                .apply()
        }
    }
}
