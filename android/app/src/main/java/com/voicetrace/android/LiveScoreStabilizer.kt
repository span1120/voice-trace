package com.voicetrace.android

import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * Latency-tuned port of the desktop v1.53 LiveScoreStabilizer (speech/unknown branch).
 *
 * Android's live loop cannot shorten the 4.04 s flagship window, so we keep the stabilizer
 * responsive: a 2-window recency blend (0.72 newest / 0.28 previous), confirmation on two
 * consecutive high windows (never a longer confirmation queue), and immediate release once
 * the newest window or blend falls under the release line. There is no peak-hold: the meter
 * follows the recency blend so a true->fake or fake->true transition visibly drops/rises as
 * soon as fresh audio enters the window. Alarm 70% / release 60% hysteresis stays aligned
 * with desktop and the overlay.
 */
class LiveScoreStabilizer(
    private val windowCount: Int = 2,
    val alarmOnPct: Double = 70.0,
    val alarmOffPct: Double = 60.0,
    private val minAlarmWindows: Int = 2,
    private val recentWindows: Int = 2,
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
        2 -> doubleArrayOf(0.72 / 1.0, 0.28 / 1.0)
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

        if (highConfirmed) {
            if (p < alarmOffPct || stable < alarmOffPct) {
                alarm = false
                highConfirmed = false
            } else {
                alarm = true
            }
        } else {
            if (p >= alarmOnPct) {
                val candidateOk = recentHighCount(recentWindows) >= minAlarmWindows
                if (candidateOk && stable >= alarmOnPct) {
                    highConfirmed = true
                    alarm = true
                } else {
                    pending = true
                    alarm = false
                }
            } else {
                alarm = false
            }
        }

        val display = when {
            // 单窗已冲高但还需连续 2 窗确认：把读数顶到报警线下方（69.9），
            // 让用户立刻看到“数值在涨”，同时不越过 70 触发报警。
            pending -> min(max(prev ?: 0.0, stable), alarmOnPct - 0.1).coerceAtLeast(0.0)
            alarm -> stable
            // While not alarm-confirmed never paint a value above the alarm line: a single
            // high window mixed with a low window must not look like an alarm on the meter.
            else -> min(stable, alarmOnPct - 0.1).coerceAtLeast(0.0)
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
