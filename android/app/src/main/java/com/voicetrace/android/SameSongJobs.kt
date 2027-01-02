package com.voicetrace.android

import android.os.SystemClock
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.exp
import kotlin.math.ln
import kotlin.math.log2
import kotlin.math.max
import kotlin.math.pow
import kotlin.math.roundToInt
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * On-device same-song comparison (side evidence only):
 * vocal-band isolation -> chroma sequence -> DTW alignment -> chroma/pitch/envelope/centroid consistency (0-100).
 * Mirrors the desktop "side evidence, never standalone verdict" positioning with a lighter DSP vocal separator.
 */
object SameSongJobs {
    private data class Job(val id: String, @Volatile var statusJson: String)

    private val jobs = ConcurrentHashMap<String, Job>()
    private val exec = Executors.newSingleThreadExecutor { r -> Thread(r, "vt-samesong") }

    fun start(fileA: File, nameA: String, fileB: File, nameB: String): String {
        val id = UUID.randomUUID().toString().take(12)
        jobs[id] = Job(id, JSONObject().put("id", id).put("state", "queued").put("progress", 0)
            .put("stage", "排队中").put("name_a", nameA).put("name_b", nameB).toString())
        exec.execute { runJob(id, fileA, nameA, fileB, nameB) }
        return id
    }

    fun status(id: String): JSONObject? = jobs[id]?.let { try { JSONObject(it.statusJson) } catch (_: Exception) { null } }

    private fun update(id: String, obj: JSONObject) { jobs[id]?.statusJson = obj.toString() }

    private fun runJob(id: String, fileA: File, nameA: String, fileB: File, nameB: String) {
        val t0 = SystemClock.uptimeMillis()
        try {
            update(id, JSONObject().put("id", id).put("state", "running").put("progress", 5).put("stage", "解码版本 A…")
                .put("name_a", nameA).put("name_b", nameB))
            val a = AudioDecoder.decodeToMono16k(fileA.absolutePath, 120.0)
            update(id, JSONObject().put("id", id).put("state", "running").put("progress", 22).put("stage", "解码版本 B…")
                .put("name_a", nameA).put("name_b", nameB))
            val b = AudioDecoder.decodeToMono16k(fileB.absolutePath, 120.0)
            if (a.size < Dsp.SR * 2 || b.size < Dsp.SR * 2) throw IllegalArgumentException("两段音频都需至少 2 秒")
            update(id, JSONObject().put("id", id).put("state", "running").put("progress", 34).put("stage", "分离声乐频段…")
                .put("name_a", nameA).put("name_b", nameB))
            val va = Dsp.resampleLinear(isolateVocalBand(a), Dsp.SR, Dsp.SR)
            val vb = Dsp.resampleLinear(isolateVocalBand(b), Dsp.SR, Dsp.SR)
            update(id, JSONObject().put("id", id).put("state", "running").put("progress", 50).put("stage", "提取音高与色度序列…")
                .put("name_a", nameA).put("name_b", nameB))
            val fa = extractFeatures(va)
            val fb = extractFeatures(vb)
            update(id, JSONObject().put("id", id).put("state", "running").put("progress", 68).put("stage", "对齐旋律（DTW）…")
                .put("name_a", nameA).put("name_b", nameB))
            val align = dtwAlign(fa.chroma, fb.chroma)
            update(id, JSONObject().put("id", id).put("state", "running").put("progress", 86).put("stage", "计算复现一致度…")
                .put("name_a", nameA).put("name_b", nameB))
            val result = compare(id, fa, fb, align, a.size.toDouble() / Dsp.SR, b.size.toDouble() / Dsp.SR, nameA, nameB)
            result.put("latency_ms", SystemClock.uptimeMillis() - t0)
            result.put("edition", "android-offline-${AppUpdater.VERSION_NAME}")
            result.put("algorithm", "DSP vocal-band isolation + STFT chroma DTW + autocorr pitch + RMS envelope")
            result.put("disclaimer", "同曲一致度仅作旁证，不单独定性。移动端采用 DSP 声乐频段分离（非桌面 Demucs 神经人声分离），音色/混响/设备/修音差异都会影响数值；请结合原文件与听审综合判断。")
            update(id, result)
        } catch (e: Throwable) {
            Log.e("SameSongJobs", "failed", e)
            update(id, JSONObject().put("id", id).put("state", "error").put("progress", 100).put("stage", "失败")
                .put("name_a", nameA).put("name_b", nameB).put("detail", e.message ?: "同曲鉴定失败"))
        } finally {
            try { if (fileA.parentFile?.absolutePath == AppPaths.uploadsDir.absolutePath) fileA.delete() } catch (_: Exception) {}
            try { if (fileB.parentFile?.absolutePath == AppPaths.uploadsDir.absolutePath) fileB.delete() } catch (_: Exception) {}
        }
    }

    /** Frequency-domain vocal band isolate 150–4000 Hz (soft edges), zero-phase. */
    private fun isolateVocalBand(x: FloatArray): FloatArray {
        val n = x.size
        val nfft = Dsp.nextPow2(n)
        val re = DoubleArray(nfft)
        val im = DoubleArray(nfft)
        for (i in 0 until n) re[i] = x[i].toDouble()
        Dsp.fft(re, im)
        val half = nfft / 2 + 1
        for (k in 0 until half) {
            val f = k.toDouble() * Dsp.SR / nfft
            val gain = when {
                f < 80.0 || f > 6500.0 -> 0.0
                f < 150.0 -> (f - 80.0) / 70.0
                f > 4000.0 -> (6500.0 - f) / 2500.0
                else -> 1.0
            }.coerceIn(0.0, 1.0)
            re[k] *= gain; im[k] *= gain
            if (k in 1 until nfft - k) {
                re[nfft - k] = re[k]; im[nfft - k] = -im[k]
            }
        }
        Dsp.fft(re, im, inverse = true)
        // normalize energy to compensate band removal
        var peak = 1e-6f
        val out = FloatArray(n)
        for (i in 0 until n) { out[i] = re[i].toFloat(); if (abs(out[i]) > peak) peak = abs(out[i]) }
        if (peak > 1.0f) for (i in 0 until n) out[i] /= peak
        return out
    }

    private data class Features(
        val chroma: Array<DoubleArray>,       // [frames][12] L2-normalized
        val pitchHz: DoubleArray,             // 0 if unvoiced
        val centroid: DoubleArray,
        val envelope: DoubleArray,            // 20ms RMS frames
        val frameTimes: DoubleArray,          // seconds of chroma frames
    )

    private fun extractFeatures(x: FloatArray): Features {
        val chromaList = ArrayList<DoubleArray>()
        val pitchList = ArrayList<Double>()
        val centList = ArrayList<Double>()
        val times = ArrayList<Double>()
        val n = x.size
        val frame = 4096
        val hop = 2048
        val win = Dsp.hann(frame, periodic = true)
        if (n < frame) {
            val y = FloatArray(frame) { x[it % n] }
            return extractFeaturesShort(y, n)
        }
        var pos = 0
        while (pos + frame <= n) {
            val re = DoubleArray(frame)
            val im = DoubleArray(frame)
            for (i in 0 until frame) re[i] = x[pos + i] * win[i]
            Dsp.fft(re, im)
            val chroma = DoubleArray(12)
            var centNum = 0.0
            var centDen = 0.0
            for (k in 1..frame / 2) {
                val f = k.toDouble() * Dsp.SR / frame
                if (f < 80.0 || f > 5000.0) continue
                val p = re[k] * re[k] + im[k] * im[k]
                centNum += f * p
                centDen += p
                if (f in 80.0..2000.0) {
                    val midi = 69.0 + 12.0 * log2(f / 440.0)
                    val pc = ((midi.roundToInt() % 12) + 12) % 12
                    chroma[pc] += sqrt(p)
                }
            }
            normalize(chroma)
            chromaList.add(chroma)
            centList.add(if (centDen > 1e-12) centNum / centDen else 0.0)
            times.add((pos + frame / 2.0) / Dsp.SR)
            // pitch around frame center with 40ms window
            val pc = pos + frame / 2
            val half = 640
            val pStart = (pc - half).coerceAtLeast(0)
            val pEnd = (pc + half).coerceAtMost(n)
            val seg = x.copyOfRange(pStart, pEnd)
            val rms = Dsp.rms(seg)
            if (rms > 0.008) {
                val (peak, f0) = Dsp.autocorrPeak(seg)
                pitchList.add(if (peak >= 0.30 && f0 in 75.0..900.0) f0 else 0.0)
            } else pitchList.add(0.0)
            pos += hop
        }
        val env = envelope(x, 320, 160)
        return Features(chromaList.toTypedArray(), pitchList.toDoubleArray(), centList.toDoubleArray(), env, times.toDoubleArray())
    }

    private fun extractFeaturesShort(y: FloatArray, originalN: Int): Features {
        val chroma = arrayOf(DoubleArray(12) { 1.0 / sqrt(12.0) })
        val env = envelope(FloatArray(originalN) { y[it] }, 320, 160)
        return Features(chroma, doubleArrayOf(0.0), doubleArrayOf(0.0), env, doubleArrayOf(originalN / 2.0 / Dsp.SR))
    }

    private fun envelope(x: FloatArray, frame: Int, hop: Int): DoubleArray {
        if (x.size <= frame) return doubleArrayOf(Dsp.rms(x))
        val cnt = 1 + (x.size - frame) / hop
        return DoubleArray(cnt) { Dsp.rms(x, it * hop, it * hop + frame) }
    }

    private fun normalize(v: DoubleArray) {
        var s = 0.0
        for (a in v) s += a * a
        if (s <= 1e-12) { v[0] = 1.0; return }
        val inv = 1.0 / sqrt(s)
        for (i in v.indices) v[i] *= inv
    }

    private fun cosine(a: DoubleArray, b: DoubleArray): Double {
        var s = 0.0
        for (i in a.indices) s += a[i] * b[i]
        return s.coerceIn(0.0, 1.0)
    }

    private fun dtwAlign(a: Array<DoubleArray>, b: Array<DoubleArray>): IntArray {
        val n = a.size; val m = b.size
        val INF = 1e18
        val cost = DoubleArray((n + 1) * (m + 1)) { INF }
        val from = ByteArray((n + 1) * (m + 1)) // 0 diag,1 up,2 left
        cost[0] = 0.0
        for (i in 1..n) {
            for (j in 1..m) {
                val c = 1.0 - cosine(a[i - 1], b[j - 1])
                val d = cost[(i - 1) * (m + 1) + (j - 1)]
                val u = cost[(i - 1) * (m + 1) + j]
                val l = cost[i * (m + 1) + (j - 1)]
                var best = d; var f = 0
                if (u < best) { best = u; f = 1 }
                if (l < best) { best = l; f = 2 }
                cost[i * (m + 1) + j] = c + best
                from[i * (m + 1) + j] = f.toByte()
            }
        }
        val map = IntArray(n) { 0 }
        var i = n; var j = m
        while (i > 0 && j > 0) {
            map[i - 1] = j - 1
            when (from[i * (m + 1) + j].toInt()) {
                0 -> { i--; j-- }
                1 -> i--
                else -> j--
            }
        }
        return map
    }

    private fun compare(
        id: String, fa: Features, fb: Features, map: IntArray,
        durA: Double, durB: Double, nameA: String, nameB: String,
    ): JSONObject {
        val n = fa.chroma.size
        val chromaVals = DoubleArray(n)
        val pitchDeltas = ArrayList<Double>()
        val pitchAlignIdx = ArrayList<Int>()
        val centVals = DoubleArray(n)
        val pitchByAligned = Array(n) { -1 }
        for (i in 0 until n) {
            val j = map[i].coerceIn(0, fb.chroma.size - 1)
            chromaVals[i] = cosine(fa.chroma[i], fb.chroma[j])
            val ca = fa.centroid.getOrElse(i) { 0.0 }
            val cb = fb.centroid.getOrElse(j) { 0.0 }
            centVals[i] = if (ca > 40 && cb > 40) exp(-abs(log2(ca / cb)) * 1.4) else 0.5
            val pa = fa.pitchHz.getOrElse(i) { 0.0 }
            val pb = fb.pitchHz.getOrElse(j) { 0.0 }
            if (pa > 0 && pb > 0) {
                val cents = abs(1200.0 * log2(pa / pb))
                pitchDeltas.add(cents)
                pitchAlignIdx.add(i)
            }
        }
        val chromaAvg = chromaVals.average().coerceIn(0.0, 1.0)
        val centAvg = centVals.average().coerceIn(0.0, 1.0)
        val pitchMedian = if (pitchDeltas.isNotEmpty()) Dsp.median(pitchDeltas.toDoubleArray()) else -1.0
        val pitchSim = if (pitchMedian >= 0) exp(-pitchMedian / 350.0).coerceIn(0.0, 1.0) else null
        // envelope correlation (global, resampled to 160 points)
        val envCorr = pearsonResampled(fa.envelope, fb.envelope, 160).coerceIn(-1.0, 1.0)
        val envSim = ((envCorr + 1.0) / 2.0).coerceIn(0.0, 1.0)
        val voicedRatio = pitchDeltas.size.toDouble() / n
        val wChroma = 0.45; val wPitch = if (pitchSim != null && voicedRatio >= 0.10) 0.30 else 0.0
        val wEnv = 0.15; val wCent = if (voicedRatio >= 0.10) 0.10 else 0.10
        val wSum = wChroma + wPitch + wEnv + wCent
        var score = (chromaAvg * wChroma + (pitchSim ?: 0.0) * wPitch + envSim * wEnv + centAvg * wCent) / wSum * 100.0
        score = score.coerceIn(0.0, 100.0)

        // 5-second windows along A timeline
        val winArr = JSONArray()
        val winSec = 5.0
        var t = 0.0
        while (t < durA) {
            val t1 = minOf(t + winSec, durA)
            val idx = (0 until n).filter { fa.frameTimes.getOrElse(it) { 0.0 } in t..t1 }
            val wChroma = if (idx.isNotEmpty()) idx.map { chromaVals[it] }.average() else 0.0
            val pVals = idx.mapNotNull { i ->
                val j = map[i].coerceIn(0, fb.pitchHz.size - 1)
                val pa = fa.pitchHz.getOrElse(i) { 0.0 }; val pb = fb.pitchHz.getOrElse(j) { 0.0 }
                if (pa > 0 && pb > 0) abs(1200.0 * log2(pa / pb)) else null
            }
            val pMed = if (pVals.isNotEmpty()) Dsp.median(pVals.toDoubleArray()) else -1.0
            val wPitchSim = if (pMed >= 0) exp(-pMed / 350.0) else null
            val localScore = ((wChroma * 0.65 + (wPitchSim ?: wChroma) * 0.35) * 100.0).coerceIn(0.0, 100.0)
            winArr.put(JSONObject()
                .put("t_start", round1(t)).put("t_end", round1(t1))
                .put("consistency", round1(localScore))
                .put("chroma", round1(wChroma * 100.0))
                .put("pitch_delta_cents", if (pMed >= 0) round1(pMed) else JSONObject.NULL)
                .put("flag", localScore < 45.0))
            t += winSec
        }

        val verdict = when {
            score >= 80 -> "复现一致度很高 · 仅作旁证"
            score >= 65 -> "复现一致度较高 · 仅作旁证"
            score >= 45 -> "复现一致度中等 · 结合听审"
            else -> "复现一致度较低 · 更像不同演唱"
        }
        val pitchNote = if (pitchMedian >= 0) {
            if (pitchMedian <= 25) "对齐后音高中位差仅 ${round1(pitchMedian)} 音分，音高高度贴合，作为 AI 假唱同源旁证（不单独定性）。"
            else if (pitchMedian >= 80) "对齐后音高中位差 ${round1(pitchMedian)} 音分，音高差异较大，真唱可能性相对更大。"
            else "对齐后音高中位差 ${round1(pitchMedian)} 音分，处于中间区间。"
        } else "有效浊音帧不足，未计算音高差。"

        return JSONObject()
            .put("id", id).put("state", "done").put("progress", 100).put("stage", "完成")
            .put("name_a", nameA).put("name_b", nameB)
            .put("consistency", round1(score)).put("verdict", verdict)
            .put("duration_a_s", round1(durA)).put("duration_b_s", round1(durB))
            .put("metrics", JSONObject()
                .put("chroma_similarity_pct", round1(chromaAvg * 100.0))
                .put("pitch_similarity_pct", if (pitchSim != null) round1(pitchSim * 100.0) else JSONObject.NULL)
                .put("pitch_delta_median_cents", if (pitchMedian >= 0) round1(pitchMedian) else JSONObject.NULL)
                .put("envelope_correlation", round3(envCorr))
                .put("centroid_similarity_pct", round1(centAvg * 100.0))
                .put("voiced_ratio_pct", round1(voicedRatio * 100.0))
                .put("aligned_frames", n).put("frames_b", fb.chroma.size))
            .put("notes", JSONArray()
                .put("旋律/色度逐帧对齐（DTW）相似度 ${round1(chromaAvg * 100.0)}%；包络相关 ${round3(envCorr)}。")
                .put(pitchNote)
                .put("音色亮度（谱质心）相似度 ${round1(centAvg * 100.0)}%，仅作混响/设备差异的辅助观察。"))
            .put("windows", winArr)
    }

    private fun pearsonResampled(a: DoubleArray, b: DoubleArray, m: Int): Double {
        if (a.isEmpty() || b.isEmpty()) return 0.0
        fun resample(src: DoubleArray): DoubleArray {
            val out = DoubleArray(m)
            for (i in 0 until m) {
                val x = if (m == 1) 0.0 else i.toDouble() * (src.size - 1) / (m - 1)
                val i0 = x.toInt().coerceIn(0, src.size - 1)
                val i1 = (i0 + 1).coerceAtMost(src.size - 1)
                val f = x - i0
                out[i] = src[i0] * (1 - f) + src[i1] * f
            }
            return out
        }
        val x = resample(a); val y = resample(b)
        val mx = x.average(); val my = y.average()
        var num = 0.0; var dx = 0.0; var dy = 0.0
        for (i in 0 until m) {
            val vx = x[i] - mx; val vy = y[i] - my
            num += vx * vy; dx += vx * vx; dy += vy * vy
        }
        val den = sqrt(dx * dy)
        return if (den < 1e-9) 0.0 else num / den
    }

    private fun round1(v: Double) = Math.round(v * 10.0) / 10.0
    private fun round3(v: Double) = Math.round(v * 1000.0) / 1000.0
}
