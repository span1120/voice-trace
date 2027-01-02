package com.voicetrace.android

import android.content.Context

/** 悬浮窗外观与交互设置（保存在本机 SharedPreferences）。 */
data class OverlaySettings(
    // v1.55 起默认形态改为圆形（旧版本保存过胶囊形状的，在 load() 里做一次性迁移）
    val shape: Int = SHAPE_CIRCLE,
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
        private const val K_SCHEMA = "prefs_schema"
        private const val SCHEMA_V2 = 2

        fun load(ctx: Context): OverlaySettings {
            val p = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            val schema = p.getInt(K_SCHEMA, 1)
            var shape = p.getInt(K_SHAPE, SHAPE_CIRCLE).coerceIn(0, 1)
            if (schema < SCHEMA_V2) {
                // 老版本把「胶囊」写成默认值并落盘；升级到 v1.55 时一次性改回圆形默认，
                // 之后用户再手动切换形状仍会被记住。
                shape = SHAPE_CIRCLE
                p.edit().putInt(K_SHAPE, shape).putInt(K_SCHEMA, SCHEMA_V2).apply()
            }
            return OverlaySettings(
                shape = shape,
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
                .putInt(K_SCHEMA, SCHEMA_V2)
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
