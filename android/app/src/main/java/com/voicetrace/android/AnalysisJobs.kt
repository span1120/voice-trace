package com.voicetrace.android

import android.os.SystemClock
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import kotlin.math.exp
import kotlin.math.ln
import kotlin.math.max
import kotlin.math.roundToInt

/** On-device file analysis: INT8 dual flagship + SOFIA on sampled windows + DSP evidence. */
object AnalysisJobs {
    private const val MAX_WINDOWS = 24
    private const val HOP = 16000
    private const val WIN = ModelEngine.WIN

    private data class Job(val id: String, @Volatile var statusJson: String, val file: File)

    private val jobs = ConcurrentHashMap<String, Job>()
    private val exec = Executors.newSingleThreadExecutor { r -> Thread(r, "vt-analysis") }

    fun start(
        file: File,
        displayName: String,
        maxWindows: Int = MAX_WINDOWS,
        includeSofia: Boolean = true,
        onDone: ((JSONObject) -> Unit)? = null,
    ): String {
        val id = UUID.randomUUID().toString().take(12)
        val initial = JSONObject()
            .put("id", id).put("state", "queued").put("progress", 0).put("stage", "排队中")
            .put("name", displayName).toString()
        jobs[id] = Job(id, initial, file)
        val mw = maxWindows.coerceIn(1, MAX_WINDOWS)
        exec.execute { runJob(id, file, displayName, mw, includeSofia, onDone) }
        return id
    }

    fun status(id: String): JSONObject? = jobs[id]?.let {
        try { JSONObject(it.statusJson) } catch (_: Exception) { null }
    }

    private fun update(id: String, obj: JSONObject) {
        jobs[id]?.statusJson = obj.toString()
    }

    private fun runJob(
        id: String,
        file: File,
        displayName: String,
        maxWindows: Int,
        includeSofia: Boolean,
        onDone: ((JSONObject) -> Unit)?,
    ) {
        val t0 = SystemClock.uptimeMillis()
        try {
            update(id, JSONObject().put("id", id).put("state", "running").put("progress", 5).put("stage", "解码音频…").put("name", displayName))
            val audio = AudioDecoder.decodeToMono16k(file.absolutePath, 180.0)
            if (audio.size < Dsp.SR / 2) throw IllegalArgumentException("有效音频不足 0.5 秒，无法鉴定")
            val dur = audio.size.toDouble() / Dsp.SR
            update(id, JSONObject().put("id", id).put("state", "running").put("progress", 12).put("stage", "生成分析窗口…").put("name", displayName))

            val starts = makeStarts(audio.size, maxWindows)
            val windows = sliceWindows(audio, starts)

            ModelEngine.ensureLoaded()
            val hasModel = ModelEngine.hasAnyModel()
            val hasFlagship = ModelEngine.hasFlagship()

            val aLogits = ArrayList<Double>()
            val sLogits = ArrayList<Double>()
            val sofP = ArrayList<Double>()
            val fusedP = ArrayList<Double>()
            val winArr = JSONArray()
            var aSumLogit = 0.0; var aCount = 0
            var sSumLogit = 0.0; var sCount = 0
            var sofLogitSum = 0.0; var sofCount = 0

            for ((i, w) in windows.withIndex()) {
                val pct = 12 + (i * 74 / max(1, windows.size))
                if (hasModel) {
                    update(id, JSONObject().put("id", id).put("state", "running").put("progress", pct)
                        .put("stage", "双旗舰复核窗口 ${i + 1}/${windows.size}…").put("name", displayName))
                } else {
                    update(id, JSONObject().put("id", id).put("state", "running").put("progress", pct)
                        .put("stage", "声学取证窗口 ${i + 1}/${windows.size}…").put("name", displayName))
                }
                val w0 = SystemClock.uptimeMillis()
                val sc = if (hasModel) ModelEngine.scoreWindow(w, includeSofia) else ModelEngine.WindowScore()
                val wObj = JSONObject()
                    .put("index", i).put("t_s", Math.round(starts[i].toDouble() / Dsp.SR * 100.0) / 100.0)
                    .put("latency_ms", SystemClock.uptimeMillis() - w0)
                sc.aasist4Logit?.let { aLogits.add(it); aSumLogit += it; aCount++; wObj.put("aasist4_logit", round3(it)) }
                sc.spectraLogit?.let { sLogits.add(it); sSumLogit += it; sCount++; wObj.put("spectra_logit", round3(it)) }
                sc.aasist4P?.let { wObj.put("aasist4_pct", round1(it * 100.0)) }
                sc.spectraP?.let { wObj.put("spectra_pct", round1(it * 100.0)) }
                sc.sofiaP?.let { sofP.add(it); val lg = ln(it.coerceIn(1e-4, 1.0 - 1e-4) / (1.0 - it.coerceIn(1e-4, 1.0 - 1e-4))); sofLogitSum += lg; sofCount++; wObj.put("sofia_pct", round1(it * 100.0)) }
                sc.fusedP?.let {
                    fusedP.add(it)
                    wObj.put("fused_pct", round1(it * 100.0))
                    val f = it.coerceIn(1e-4, 1.0 - 1e-4)
                    wObj.put("fused_logit", round3(ln(f / (1.0 - f))))
                }
                winArr.put(wObj)
            }

            update(id, JSONObject().put("id", id).put("state", "running").put("progress", 88).put("stage", "声学旁证与动态特征…").put("name", displayName))
            val dsp = analyzeDsp(audio)

            // aggregate model scores using identical calibration thresholds/temperatures
            val models = JSONObject()
            var aPct: Double? = null
            var sPct: Double? = null
            if (aCount > 0) {
                val lg = aSumLogit / aCount
                val p = ModelEngine.calibratePfake(lg, ModelEngine.AASIST4_THRESHOLD, ModelEngine.AASIST4_T)
                aPct = p * 100.0
                models.put("aasist4", JSONObject().put("available", true).put("p_fake_pct", round1(aPct))
                    .put("score_mean", round3(lg)).put("n_windows", aCount))
            } else models.put("aasist4", JSONObject().put("available", false))
            if (sCount > 0) {
                val lg = sSumLogit / sCount
                val p = ModelEngine.calibratePfake(lg, ModelEngine.SPECTRA_THRESHOLD, ModelEngine.SPECTRA_T)
                sPct = p * 100.0
                models.put("spectra", JSONObject().put("available", true).put("p_fake_pct", round1(sPct))
                    .put("score_mean", round3(lg)).put("n_windows", sCount))
            } else models.put("spectra", JSONObject().put("available", false))
            var sofiaPct: Double? = null
            if (sofCount > 0) {
                val lg = sofLogitSum / sofCount
                val p = ModelEngine.sigmoid(lg)
                sofiaPct = p * 100.0
                models.put("sofia", JSONObject().put("available", true).put("p_fake_pct", round1(sofiaPct))
                    .put("score_mean", round3(lg)).put("n_windows", sofCount))
            } else models.put("sofia", JSONObject().put("available", false))

            // overall probability: mean logit over dual-flagship windows (same as desktop _view_summary)
            var overallPct: Double
            var mode: String
            if (fusedP.isNotEmpty()) {
                val lgs = fusedP.map { val p = it.coerceIn(1e-4, 1.0 - 1e-4); ln(p / (1.0 - p)) }
                val meanLg = lgs.average()
                overallPct = ModelEngine.sigmoid(meanLg) * 100.0
                mode = if (hasFlagship) "dual_flagship_int8" else "flagship_partial_int8"
            } else if (sofiaPct != null) {
                overallPct = sofiaPct
                mode = "sofia_only"
            } else {
                overallPct = dsp.indexAvg
                mode = "dsp_only"
            }
            overallPct = (overallPct * 10.0).roundToInt() / 10.0
            val verdict = when {
                mode == "dsp_only" -> "仅声学初筛（未安装双旗舰模型）"
                overallPct >= 80 -> "高度可疑 · AI 倾向显著"
                overallPct >= 70 -> "可疑偏高 · 建议结合原文件复核"
                overallPct >= 40 -> "存在疑点 · 建议补充证据"
                else -> "暂未见明显 AI 倾向"
            }

            val evidence = JSONArray()
            evidence.put(JSONObject().put("id", "flagships").put("title", "双旗舰声学模型")
                .put("value", if (hasFlagship) "${round1(overallPct)}%" else "未安装")
                .put("tone", toneOf(overallPct, hasFlagship))
                .put("detail", if (hasFlagship) "AASIST4（W2V-BERT 2.0）与 Spectra-AASIST3（XLS-R）INT8 端侧校准融合。阈值/温度与桌面版一致：${ModelEngine.AASIST4_THRESHOLD}/${ModelEngine.AASIST4_T}、${ModelEngine.SPECTRA_THRESHOLD}/${ModelEngine.SPECTRA_T}。" else "内置模型尚未就绪（首次启动会自动部署，或安装包模型被清理）；请到「模型」页查看部署状态。"))
            if (aPct != null) evidence.put(JSONObject().put("id", "aasist4").put("title", "AASIST4 · 主判别器")
                .put("value", "${round1(aPct)}%").put("tone", toneOf(aPct, true))
                .put("detail", "W2V-BERT 2.0 层加权编码 + ConvNeXt/HS-GAL 图注意力；均值 logit ${round3(aSumLogit / max(1, aCount))}。"))
            if (sPct != null) evidence.put(JSONObject().put("id", "spectra").put("title", "Spectra-AASIST3 · 独立骨干复核")
                .put("value", "${round1(sPct)}%").put("tone", toneOf(sPct, true))
                .put("detail", "XLS-R 300M 骨干 + KAN-AASIST；均值 logit ${round3(sSumLogit / max(1, sCount))}，独立于 AASIST4 校验。"))
            if (sofiaPct != null) evidence.put(JSONObject().put("id", "sofia").put("title", "SOFIA-RawNet2 · 歌声专项")
                .put("value", "${round1(sofiaPct)}%").put("tone", toneOf(sofiaPct, true))
                .put("detail", "SincNet + ResNet + GRU 原始波形歌声合成检测，作为旁证，不替代双旗舰主判定。"))
            evidence.put(JSONObject().put("id", "hf_damping").put("title", "高频阻尼（弱线索）")
                .put("value", "${round1(dsp.hfDamping)}").put("tone", if (dsp.hfDamping >= 55) "warn" else "ok")
                .put("detail", "4–8 kHz 能量偏低程度 0–100；神经声码器/低通后处理常见弱线索，但真实麦克风、房间与压缩也会造成。"))
            evidence.put(JSONObject().put("id", "spectral_purity").put("title", "频谱纯化")
                .put("value", "${round1(dsp.spectralPurity)}").put("tone", if (dsp.spectralPurity >= 55) "warn" else "ok")
                .put("detail", "100–6000 Hz 频谱平坦度过低（过纯、缺少自然噪声）的评分 0–100。"))
            evidence.put(JSONObject().put("id", "periodicity").put("title", "周期过稳")
                .put("value", "${round1(dsp.periodicity)}").put("tone", if (dsp.periodicity >= 55) "warn" else "ok")
                .put("detail", "基频自相关峰过高（声带过于规整）的评分 0–100；清辅音/气声段不参与。"))
            evidence.put(JSONObject().put("id", "prosody").put("title", "微韵律过稳")
                .put("value", "${round1(dsp.prosody)}").put("tone", if (dsp.prosody >= 55) "warn" else "ok")
                .put("detail", "短帧 F0 抖动过小（缺少真人微颤）的评分 0–100。"))
            evidence.put(JSONObject().put("id", "dynamics").put("title", "动态与静音结构")
                .put("value", "${(dsp.activeRatio * 100.0).roundToInt()}% 活跃").put("tone", "info")
                .put("detail", "有效声音窗口占比 ${(dsp.activeRatio * 100).roundToInt()}%，动态范围约 ${round1(dsp.dynamicDb)} dB，静音/换气间隔占比 ${(dsp.silenceRatio * 100).roundToInt()}%。"))
            evidence.put(JSONObject().put("id", "dsp_index").put("title", "声学初筛综合指数")
                .put("value", "${round1(dsp.indexAvg)} / 100").put("tone", if (dsp.indexAvg >= 60) "warn" else "ok")
                .put("detail", "快速可疑度分量在有效窗口上的均值，仅作辅助线索，不是校准 AI 概率。"))

            val result = JSONObject()
                .put("id", id).put("state", "done").put("progress", 100).put("stage", "完成").put("name", displayName)
                .put("p_ai", overallPct).put("verdict", verdict).put("mode", mode)
                .put("duration_s", round1(dur)).put("window_count", windows.size).put("max_windows", maxWindows)
                .put("models", models).put("sofia_available", sofCount > 0)
                .put("dsp", JSONObject()
                    .put("index_avg", round1(dsp.indexAvg)).put("hf_damping", round1(dsp.hfDamping))
                    .put("spectral_purity", round1(dsp.spectralPurity)).put("periodicity", round1(dsp.periodicity))
                    .put("prosody", round1(dsp.prosody)).put("active_ratio", round1(dsp.activeRatio * 100.0))
                    .put("silence_ratio", round1(dsp.silenceRatio * 100.0)).put("dynamic_db", round1(dsp.dynamicDb)))
                .put("evidence", evidence)
                .put("windows", winArr)
                .put("edition", "android-offline-${AppUpdater.VERSION_NAME}")
                .put("latency_ms", SystemClock.uptimeMillis() - t0)
                .put("disclaimer", "结果由本机离线模型与声学旁证生成，仅作技术参考，不构成对个人或作品的定性结论。移动端抽取最多 $maxWindows 个 4 秒窗口；视频画面/口型维度与同曲逐窗拼合不在本文件报告范围内。")
            update(id, result)
            notifyDone(onDone, result)
        } catch (e: Throwable) {
            Log.e("AnalysisJobs", "job failed", e)
            val err = JSONObject().put("id", id).put("state", "error").put("progress", 100)
                .put("stage", "失败").put("name", displayName)
                .put("detail", e.message ?: "分析失败：${e.javaClass.simpleName}")
            update(id, err)
            notifyDone(onDone, err)
        } finally {
            try { if (file.parentFile?.absolutePath == AppPaths.uploadsDir.absolutePath) file.delete() } catch (_: Exception) {}
        }
    }

    private fun notifyDone(onDone: ((JSONObject) -> Unit)?, result: JSONObject) {
        if (onDone == null) return
        try { onDone(JSONObject(result.toString())) } catch (e: Throwable) { Log.w("AnalysisJobs", "onDone failed: ${e.message}") }
    }

    private fun makeStarts(n: Int, maxWindows: Int): List<Int> {
        if (n <= WIN) return listOf(0)
        val all = ArrayList<Int>()
        var s = 0
        while (s <= n - WIN) { all.add(s); s += HOP }
        val last = n - WIN
        if (all.last() != last) all.add(last)
        if (all.size <= maxWindows) return all
        if (maxWindows == 1) return listOf(all[all.size / 2])
        val out = LinkedHashSet<Int>()
        for (i in 0 until maxWindows) {
            val idx = Math.round(i.toDouble() * (all.size - 1) / (maxWindows - 1)).toInt()
            out.add(all[idx])
        }
        return out.toList()
    }

    private fun sliceWindows(audio: FloatArray, starts: List<Int>): List<FloatArray> = starts.map { s ->
        val w = FloatArray(WIN)
        if (audio.size >= WIN) System.arraycopy(audio, s, w, 0, WIN)
        else {
            for (i in 0 until WIN) w[i] = audio[i % audio.size]
        }
        w
    }

    private data class DspSummary(
        val indexAvg: Double, val hfDamping: Double, val spectralPurity: Double,
        val periodicity: Double, val prosody: Double, val activeRatio: Double,
        val silenceRatio: Double, val dynamicDb: Double,
    )

    private fun analyzeDsp(audio: FloatArray): DspSummary {
        val segLen = LiveSuspicion.WINDOW
        val count = if (audio.size <= segLen) 1 else minOf(36, max(1, audio.size / (Dsp.SR)))
        val starts = if (count == 1) listOf(0) else (0 until count).map { ((audio.size - segLen).coerceAtLeast(0) * it / (count - 1)) }
        val active = ArrayList<LiveSuspicion.Result>()
        val levels = ArrayList<Double>()
        for (s in starts) {
            val seg = if (audio.size >= segLen) audio.copyOfRange(s, s + segLen) else audio.copyOf()
            val r = LiveSuspicion.analyze(seg)
            levels.add(20.0 * kotlin.math.log10(r.rms + 1e-9))
            if (r.active) active.add(r)
        }
        if (active.isEmpty()) return DspSummary(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0)
        fun avg(f: (LiveSuspicion.Result) -> Double) = active.map(f).average()
        val sorted = levels.sorted()
        val dyn = if (sorted.size >= 4) sorted[(sorted.size * 0.9).toInt().coerceAtMost(sorted.size - 1)] - sorted[(sorted.size * 0.1).toInt()] else 0.0
        return DspSummary(
            indexAvg = avg { it.index }, hfDamping = avg { it.hfDamping }, spectralPurity = avg { it.spectralPurity },
            periodicity = avg { it.periodicity }, prosody = avg { it.prosodyRegularity },
            activeRatio = active.size.toDouble() / starts.size,
            silenceRatio = 1.0 - active.size.toDouble() / starts.size,
            dynamicDb = dyn.coerceIn(0.0, 80.0),
        )
    }

    private fun toneOf(pct: Double, available: Boolean): String = when {
        !available -> "muted"
        pct >= 70 -> "warn"
        pct >= 50 -> "mid"
        else -> "ok"
    }

    private fun round1(v: Double) = Math.round(v * 10.0) / 10.0
    private fun round3(v: Double) = Math.round(v * 1000.0) / 1000.0
}
