package com.voicetrace.android

import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * Kotlin port of the desktop v1.53 LiveScoreStabilizer (speech/unknown branch):
 * recency-weighted 3-window stabilizer (0.70/0.20/0.10), 70% alarm / 60% release
 * hysteresis, 2-of-3 high-window confirmation, peak hold while confirmed, and
 * 2 inactive windows reset. Android has no Demucs vocal separation, but the same
 * model calibration, fusion weights and display stabilizer keep readings aligned.
 */
class LiveScoreStabilizer(
    private val windowCount: Int = 3,
    val alarmOnPct: Double = 70.0,
    val alarmOffPct: Double = 60.0,
    private val minAlarmWindows: Int = 2,
    private val recentWindows: Int = 3,
    private val inactiveResetWindows: Int = 2,
) {
    data class Result(
        val active: Boolean,
        val hold: Boolean,
        val pAi: Double,
        val pWindow: Double?,
        val alarm: Boolean,
        val pending: Boolean,
        val windows: Int,
        val inactiveStreak: Int,
    )

    private val scores = ArrayDeque<Double>()
    private var alarm = false
    private var lastScore: Double? = null
    private var activeUpdates = 0
    private var inactiveStreak = 0
    private var highConfirmed = false

    fun reset() {
        scores.clear()
        alarm = false
        lastScore = null
        activeUpdates = 0
        inactiveStreak = 0
        highConfirmed = false
    }

    private fun recencyWeights(n: Int): DoubleArray = when (n) {
        1 -> doubleArrayOf(1.0)
        2 -> doubleArrayOf(0.70 / 0.90, 0.20 / 0.90)
        else -> doubleArrayOf(0.70, 0.20, 0.10)
    }

    private fun stableValue(): Double {
        val vals = scores.toList() // old -> new
        val w = recencyWeights(vals.size)
        var sum = 0.0
        for (i in vals.indices) {
            // w[0] is the newest value
            sum += vals[vals.size - 1 - i] * w[i]
        }
        return sum
    }

    private fun recentHighCount(n: Int = minAlarmWindows): Int {
        val arr = scores.toList()
        return arr.takeLast(n).count { it >= alarmOnPct }
    }

    fun update(pWindow: Double?, active: Boolean): Result {
        if (!active || pWindow == null) {
            inactiveStreak++
            val prev = lastScore
            if (prev == null) {
                return Result(false, false, 0.0, null, false, false, 0, inactiveStreak)
            }
            if (inactiveStreak >= inactiveResetWindows) {
                reset()
                return Result(false, false, 0.0, null, false, false, 0, inactiveStreak)
            }
            return Result(false, true, round2(prev), null, alarm, false, scores.size, inactiveStreak)
        }

        inactiveStreak = 0
        val p = pWindow.coerceIn(0.0, 100.0)
        val prev = lastScore
        scores.addLast(p)
        while (scores.size > windowCount) scores.removeFirst()
        activeUpdates++
        val stable = stableValue()
        var pending = false
        val display: Double
        if (!highConfirmed) {
            if (p < alarmOnPct) {
                alarm = false
                display = if (prev != null && prev < alarmOnPct) min(stable, prev) else stable
            } else {
                val candidateOk = recentHighCount(recentWindows) >= minAlarmWindows
                if (candidateOk && stable >= alarmOnPct) {
                    highConfirmed = true
                    alarm = true
                    display = stable
                } else {
                    pending = true
                    alarm = false
                    display = prev ?: 0.0
                }
            }
        } else {
            if (p < alarmOffPct || stable < alarmOffPct) {
                alarm = false
                highConfirmed = false
            } else {
                alarm = true
            }
            display = if (highConfirmed && prev != null) max(stable, prev) else stable
        }
        lastScore = display
        return Result(
            active = true,
            hold = false,
            pAi = round2(display),
            pWindow = round2(p),
            alarm = alarm,
            pending = pending,
            windows = scores.size,
            inactiveStreak = 0,
        )
    }

    private fun round2(v: Double): Double = (v * 100.0).roundToInt() / 100.0

    companion object {
        fun level(pct: Double): String = when {
            pct >= 80.0 -> "高度可疑"
            pct >= 70.0 -> "可疑偏高"
            pct >= 50.0 -> "需要留意"
            pct >= 30.0 -> "可疑度偏低"
            else -> "暂未见异常"
        }
    }
}
