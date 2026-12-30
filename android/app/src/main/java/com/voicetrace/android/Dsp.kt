package com.voicetrace.android

import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.ln
import kotlin.math.pow
import kotlin.math.sin
import kotlin.math.sqrt

object Dsp {
    const val SR = 16000

    fun nextPow2(n: Int): Int {
        var v = 1
        while (v < n) v = v shl 1
        return v
    }

    fun hann(n: Int, periodic: Boolean = false): DoubleArray {
        val out = DoubleArray(n)
        val denom = if (periodic) n.toDouble() else (n - 1).toDouble().coerceAtLeast(1.0)
        for (i in 0 until n) out[i] = 0.5 - 0.5 * cos(2.0 * PI * i / denom)
        return out
    }

    /** In-place iterative radix-2 FFT. */
    fun fft(re: DoubleArray, im: DoubleArray, inverse: Boolean = false) {
        val n = re.size
        var j = 0
        for (i in 1 until n) {
            var bit = n shr 1
            while (j and bit != 0) {
                j = j xor bit
                bit = bit shr 1
            }
            j = j xor bit
            if (i < j) {
                val tr = re[i]; re[i] = re[j]; re[j] = tr
                val ti = im[i]; im[i] = im[j]; im[j] = ti
            }
        }
        var len = 2
        while (len <= n) {
            val ang = 2.0 * PI / len * (if (inverse) 1.0 else -1.0)
            val wlenRe = cos(ang)
            val wlenIm = sin(ang)
            var i = 0
            while (i < n) {
                var wRe = 1.0
                var wIm = 0.0
                for (k in 0 until len / 2) {
                    val uRe = re[i + k]
                    val uIm = im[i + k]
                    val vRe = re[i + k + len / 2] * wRe - im[i + k + len / 2] * wIm
                    val vIm = re[i + k + len / 2] * wIm + im[i + k + len / 2] * wRe
                    re[i + k] = uRe + vRe
                    im[i + k] = uIm + vIm
                    re[i + k + len / 2] = uRe - vRe
                    im[i + k + len / 2] = uIm - vIm
                    val nwRe = wRe * wlenRe - wIm * wlenIm
                    wIm = wRe * wlenIm + wIm * wlenRe
                    wRe = nwRe
                }
                i += len
            }
            len = len shl 1
        }
        if (inverse) {
            for (i in 0 until n) {
                re[i] /= n
                im[i] /= n
            }
        }
    }

    fun powerSpectrum(x: FloatArray, zeroPad: Boolean = true): Pair<DoubleArray, Int> {
        val n = x.size
        val nfft = if (zeroPad) nextPow2(n) else n
        val re = DoubleArray(nfft)
        val im = DoubleArray(nfft)
        for (i in 0 until n) re[i] = x[i].toDouble()
        fft(re, im)
        val half = nfft / 2 + 1
        val p = DoubleArray(half)
        for (k in 0 until half) p[k] = re[k] * re[k] + im[k] * im[k]
        return p to nfft
    }

    fun resampleLinear(x: FloatArray, fromSr: Int, toSr: Int = SR): FloatArray {
        if (fromSr == toSr || x.isEmpty()) return x
        val ratio = fromSr.toDouble() / toSr
        val outLen = maxOf(1, (x.size / ratio).toInt())
        val out = FloatArray(outLen)
        for (i in 0 until outLen) {
            val idx = i * ratio
            val i0 = idx.toInt().coerceIn(0, x.size - 1)
            val i1 = (i0 + 1).coerceAtMost(x.size - 1)
            val f = idx - i0
            out[i] = (x[i0] * (1.0 - f) + x[i1] * f).toFloat()
        }
        return out
    }

    /** Normalized autocorrelation peak in [0,1] and F0 Hz. Mirrors core/live_suspicion.py. */
    fun autocorrPeak(seg: FloatArray): Pair<Double, Double> {
        val n = seg.size
        if (n < 64) return 0.0 to 0.0
        var mean = 0.0
        for (v in seg) mean += v
        mean /= n
        val w = hann(n)
        val nfft = nextPow2(maxOf(2 * n, 256))
        val re = DoubleArray(nfft)
        val im = DoubleArray(nfft)
        for (i in 0 until n) re[i] = (seg[i] - mean) * w[i]
        fft(re, im)
        val acRe = DoubleArray(nfft)
        for (i in 0 until nfft) acRe[i] = re[i] * re[i] + im[i] * im[i]
        val acIm = DoubleArray(nfft)
        fft(acRe, acIm, inverse = true)
        val ac0 = acRe[0]
        if (ac0 <= 1e-12) return 0.0 to 0.0
        val lo = maxOf(1, (SR / 500.0).toInt())
        val hi = minOf(n - 1, (SR / 65.0).toInt())
        if (hi <= lo + 2) return 0.0 to 0.0
        var bestK = lo
        var best = acRe[lo] / ac0
        for (k in lo until hi) {
            val v = acRe[k] / ac0
            if (v > best) { best = v; bestK = k }
        }
        return best to (SR.toDouble() / bestK)
    }

    fun median(values: DoubleArray): Double {
        if (values.isEmpty()) return 0.0
        val a = values.clone().also { it.sort() }
        val m = a.size / 2
        return if (a.size % 2 == 1) a[m] else 0.5 * (a[m - 1] + a[m])
    }

    fun rms(x: FloatArray, from: Int = 0, to: Int = x.size): Double {
        if (to <= from) return 0.0
        var s = 0.0
        for (i in from until to) { val v = x[i].toDouble(); s += v * v }
        return sqrt(s / (to - from))
    }

    fun db(v: Double): Double = 20.0 * kotlin.math.log10(v + 1e-9)
}
