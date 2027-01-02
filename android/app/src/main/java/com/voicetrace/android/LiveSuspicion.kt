package com.voicetrace.android

import kotlin.math.abs
import kotlin.math.exp
import kotlin.math.ln
import kotlin.math.log2
import kotlin.math.pow
import kotlin.math.sqrt

/** Kotlin port of core/live_suspicion.py — speed-first acoustic suspicion index (0-100). */
object LiveSuspicion {
    const val LIVE_SR = 16000
    const val WINDOW = 12000     // 0.75 s
    const val HOP = 4000         // 0.25 s
    const val FIRST = 8000       // 0.50 s
    const val ACTIVE_RMS = 0.0035

    private const val HF_MIX_LOW = 0.028
    private const val FLATNESS_HIGH = 0.048
    private const val FLATNESS_LOW = 0.012
    private const val PERIODICITY_LOW = 0.55
    private const val PERIODICITY_HIGH = 0.90
    private const val JITTER_HIGH = 0.035
    private const val JITTER_LOW = 0.012
    private const val VOICED_AC_MIN = 0.35
    private const val VOICED_FRAMES_MIN = 4

    data class Result(
        val index: Double,
        val active: Boolean,
        val voiced: Boolean,
        val rms: Double,
        val rmsDb: Double,
        val hfDamping: Double = 0.0,
        val spectralPurity: Double = 0.0,
        val periodicity: Double = 0.0,
        val prosodyRegularity: Double = 0.0,
        val hfMix: Double = 0.0,
        val flatness: Double = 0.0,
        val acPeak: Double = 0.0,
        val jitter: Double? = null,
        val voicedFrames: Int = 0,
    )

    private fun clip(v: Double, lo: Double, hi: Double) = maxOf(lo, minOf(hi, v))

    private fun frameJitter(x: FloatArray): Pair<Double?, Int> {
        val fl = 400
        val hop = 160
        val f0s = ArrayList<Double>()
        if (x.size < fl + hop) return null to 0
        var i = 0
        while (i + fl <= x.size) {
            val r = Dsp.rms(x, i, i + fl)
            if (r >= 0.008) {
                val f = x.copyOfRange(i, i + fl)
                val (peak, f0) = Dsp.autocorrPeak(f)
                if (peak >= VOICED_AC_MIN && f0 >= 65.0 && f0 <= 500.0) f0s.add(f0)
            }
            i += hop
        }
        if (f0s.size < VOICED_FRAMES_MIN) return null to f0s.size
        val diffs = DoubleArray(f0s.size - 1) { abs(log2(f0s[it + 1]) - log2(f0s[it])) }
        if (diffs.isEmpty()) return null to f0s.size
        return Dsp.median(diffs) to f0s.size
    }

    fun analyze(input: FloatArray, sr: Int = LIVE_SR): Result {
        if (input.isEmpty()) return Result(0.0, false, false, 0.0, -120.0)
        val x = if (sr != LIVE_SR) Dsp.resampleLinear(input, sr) else input
        if (x.size < (0.10 * LIVE_SR).toInt()) return Result(0.0, false, false, 0.0, -120.0)
        val rms = Dsp.rms(x)
        val rmsDb = Dsp.db(rms)
        if (rms < ACTIVE_RMS) return Result(0.0, false, false, rms, rmsDb)

        val n = x.size
        val w = Dsp.hann(n)
        val nfft = Dsp.nextPow2(n)
        val re = DoubleArray(nfft)
        val im = DoubleArray(nfft)
        for (i in 0 until n) re[i] = x[i] * w[i]
        Dsp.fft(re, im)
        val half = nfft / 2 + 1
        val spec = DoubleArray(half) { i ->
            (re[i] * re[i] + im[i] * im[i] + 1e-12)
        }
        var total = 0.0
        for (v in spec) total += v
        var e4 = 0.0
        var e6 = 0.0
        var sumBand = 0.0
        var logBand = 0.0
        var cntBand = 0
        for (k in 0 until half) {
            val f = k.toDouble() * LIVE_SR / nfft
            if (f >= 4000.0 && f < 6000.0) e4 += spec[k]
            if (f >= 6000.0 && f <= 8000.0) e6 += spec[k]
            if (f >= 100.0 && f <= 6000.0) {
                sumBand += spec[k]
                logBand += ln(spec[k])
                cntBand++
            }
        }
        val hfMix = (0.55 * e4 + 0.45 * e6) / total
        val flatness = if (cntBand > 0) exp(logBand / cntBand) / (sumBand / cntBand + 1e-12) else 0.0
        val (acPeak, _) = Dsp.autocorrPeak(x)
        val (jitter, voicedFrames) = frameJitter(x)

        val cHf = clip((HF_MIX_LOW - hfMix) / HF_MIX_LOW, 0.0, 1.0) * 100.0
        val cPurity = clip((FLATNESS_HIGH - flatness) / (FLATNESS_HIGH - FLATNESS_LOW), 0.0, 1.0) * 100.0
        val cPeriod = clip((acPeak - PERIODICITY_LOW) / (PERIODICITY_HIGH - PERIODICITY_LOW), 0.0, 1.0) * 100.0
        val cJitter = if (jitter != null) clip((JITTER_HIGH - jitter) / (JITTER_HIGH - JITTER_LOW), 0.0, 1.0) * 100.0 else 0.0
        val voiced = acPeak >= VOICED_AC_MIN

        val weights = LinkedHashMap<String, Double>()
        weights["hf_damping"] = 0.44
        weights["spectral_purity"] = 0.26
        weights["periodicity"] = 0.20
        weights["prosody_regularity"] = 0.10
        if (jitter == null) weights.remove("prosody_regularity")
        if (!voiced) {
            weights.remove("periodicity")
            weights.remove("prosody_regularity")
        }
        val wsum = weights.values.sum().takeIf { it > 0.0 } ?: 1.0
        val comps = mapOf(
            "hf_damping" to cHf,
            "spectral_purity" to cPurity,
            "periodicity" to cPeriod,
            "prosody_regularity" to cJitter,
        )
        var index = 0.0
        for ((k, wt) in weights) index += (comps[k] ?: 0.0) * wt / wsum
        index = clip(index, 0.0, 100.0)
        return Result(
            index = Math.round(index * 10.0) / 10.0,
            active = true,
            voiced = voiced,
            rms = rms,
            rmsDb = Math.round(rmsDb * 10.0) / 10.0,
            hfDamping = Math.round(cHf * 10.0) / 10.0,
            spectralPurity = Math.round(cPurity * 10.0) / 10.0,
            periodicity = Math.round(cPeriod * 10.0) / 10.0,
            prosodyRegularity = Math.round(cJitter * 10.0) / 10.0,
            hfMix = hfMix,
            flatness = flatness,
            acPeak = acPeak,
            jitter = jitter,
            voicedFrames = voicedFrames,
        )
    }

    fun level(index: Double): String = when {
        index >= 80.0 -> "高度可疑"
        index >= 70.0 -> "可疑偏高"
        index >= 50.0 -> "需要留意"
        index >= 30.0 -> "可疑度偏低"
        else -> "暂未见异常"
    }
}
