package com.voicetrace.android

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import android.util.Log
import java.io.File
import java.nio.FloatBuffer
import kotlin.math.exp
import kotlin.math.ln

/** On-device INT8 models exported from VoiceTrace's PyTorch dual flagships + SOFIA. */
object ModelEngine {
    const val WIN = 64600
    const val AASIST4_THRESHOLD = -0.8046875
    const val AASIST4_T = 1.05
    const val SPECTRA_THRESHOLD = -1.0625009
    const val SPECTRA_T = 1.10

    data class WindowScore(
        val aasist4Logit: Double? = null,
        val spectraLogit: Double? = null,
        val aasist4P: Double? = null,     // P(AI) calibrated
        val spectraP: Double? = null,
        val sofiaP: Double? = null,
        val fusedP: Double? = null,
    )

    data class ModelFileInfo(val key: String, val label: String, val file: String, val installed: Boolean, val bytes: Long)

    @Volatile var provisioning: Boolean = false
    @Volatile var provisioningMessage: String = ""

    private val env: OrtEnvironment by lazy { OrtEnvironment.getEnvironment() }
    private var aasist4: OrtSession? = null
    private var spectra: OrtSession? = null
    private var sofia: OrtSession? = null

    @Synchronized
    fun ensureLoaded(modelsDir: File = AppPaths.modelsDir) {
        if (aasist4 == null) aasist4 = tryLoad(File(modelsDir, "aasist4_int8.onnx"), modelsDir)
        if (spectra == null) spectra = tryLoad(File(modelsDir, "spectra_int8.onnx"), modelsDir)
        if (sofia == null) sofia = tryLoad(File(modelsDir, "sofia_int8.onnx"), modelsDir)
    }

    @Synchronized
    fun reload(modelsDir: File = AppPaths.modelsDir) {
        try { aasist4?.close() } catch (_: Exception) {}
        try { spectra?.close() } catch (_: Exception) {}
        try { sofia?.close() } catch (_: Exception) {}
        aasist4 = null; spectra = null; sofia = null
        ensureLoaded(modelsDir)
    }

    private fun tryLoad(file: File, dir: File): OrtSession? {
        if (!file.exists()) return null
        return try {
            val opts = OrtSession.SessionOptions()
            opts.setIntraOpNumThreads(Runtime.getRuntime().availableProcessors().coerceIn(2, 4))
            opts.setOptimizationLevel(OrtSession.SessionOptions.OptLevel.ALL_OPT)
            env.createSession(file.absolutePath, opts)
        } catch (e: Throwable) {
            Log.e("ModelEngine", "load ${file.name} failed: ${e.message}")
            null
        }
    }

    fun status(modelsDir: File = AppPaths.modelsDir): List<ModelFileInfo> = listOf(
        ModelFileInfo("aasist4", "AASIST4 · W2V-BERT 2.0 旗舰", "aasist4_int8.onnx",
            File(modelsDir, "aasist4_int8.onnx").exists(), File(modelsDir, "aasist4_int8.onnx").length()),
        ModelFileInfo("spectra", "Spectra-AASIST3 · XLS-R 复核", "spectra_int8.onnx",
            File(modelsDir, "spectra_int8.onnx").exists(), File(modelsDir, "spectra_int8.onnx").length()),
        ModelFileInfo("sofia", "SOFIA-RawNet2 · 歌声专项", "sofia_int8.onnx",
            File(modelsDir, "sofia_int8.onnx").exists(), File(modelsDir, "sofia_int8.onnx").length()),
    )

    fun hasFlagship(): Boolean {
        ensureLoaded()
        return aasist4 != null || spectra != null
    }

    /** True when at least one flagship ONNX file exists on disk; does not load models. */
    fun flagshipFilesPresent(modelsDir: File = AppPaths.modelsDir): Boolean =
        File(modelsDir, "aasist4_int8.onnx").length() > 1_000_000L ||
            File(modelsDir, "spectra_int8.onnx").length() > 1_000_000L

    /** True when any model file is present; safe to call from the capture thread. */
    fun anyModelFilePresent(modelsDir: File = AppPaths.modelsDir): Boolean =
        flagshipFilesPresent(modelsDir) || File(modelsDir, "sofia_int8.onnx").length() > 1_000_000L

    fun hasAnyModel(): Boolean {
        ensureLoaded()
        return aasist4 != null || spectra != null || sofia != null
    }

    fun sigmoid(x: Double): Double {
        val c = x.coerceIn(-40.0, 40.0)
        return 1.0 / (1.0 + exp(-c))
    }

    fun calibratePfake(logit: Double, threshold: Double, temp: Double): Double =
        sigmoid((threshold - logit) / temp)

    private fun runWave(session: OrtSession, wave: FloatArray, flagship: Boolean = true): Double {
        // Flagship wrappers output logits [1,2]; score_aasist4/score_spectra use logits[:, 1].
        // SOFIA wrapper outputs softmax P(AI) [1,1] directly.
        val input = OnnxTensor.createTensor(env, FloatBuffer.wrap(wave), longArrayOf(1, WIN.toLong()))
        input.use { tensor ->
            val res = session.run(mapOf(session.inputNames.first() to tensor))
            res.use { r ->
                val arr = outputFloats(r[0].value)
                return if (flagship) (if (arr.size > 1) arr[1] else arr[0]).toDouble() else arr[0].toDouble()
            }
        }
    }

    private fun outputFloats(value: Any): FloatArray {
        return when (value) {
            is Array<*> -> {
                val inner = value[0]
                if (inner is FloatArray) inner else floatArrayOf(0f)
            }
            is FloatArray -> value
            else -> floatArrayOf(0f)
        }
    }

    /** Score a 64600-sample raw 16 kHz window with installed models. */
    @Synchronized
    fun scoreWindow(wave: FloatArray, includeSofia: Boolean = true): WindowScore {
        ensureLoaded()
        if (wave.size != WIN) return WindowScore()
        var aLogit: Double? = null
        var sLogit: Double? = null
        var sofP: Double? = null
        try { aasist4?.let { aLogit = runWave(it, wave, flagship = true) } } catch (e: Throwable) { Log.e("ModelEngine", "aasist4: ${e.message}") }
        try { spectra?.let { sLogit = runWave(it, wave, flagship = true) } } catch (e: Throwable) { Log.e("ModelEngine", "spectra: ${e.message}") }
        // Live updates skip SOFIA when a flagship is available: SOFIA is a supporting
        // vocal-model signal and is not part of fusedP, so running it on every live
        // window only adds latency on phones. File analysis still runs all three.
        val hasFlagshipSession = aasist4 != null || spectra != null
        if (includeSofia || !hasFlagshipSession) {
            try { sofia?.let { sofP = runWave(it, wave, flagship = false).coerceIn(0.0, 1.0) } } catch (e: Throwable) { Log.e("ModelEngine", "sofia: ${e.message}") }
        }
        val aP = aLogit?.let { calibratePfake(it, AASIST4_THRESHOLD, AASIST4_T) }
        val sP = sLogit?.let { calibratePfake(it, SPECTRA_THRESHOLD, SPECTRA_T) }
        val fused = fuseProbabilities(aP, sP)
        return WindowScore(aLogit, sLogit, aP, sP, sofP, fused)
    }

    /** Fused P(AI) from AASIST4 + Spectra; renormalized when one is absent. Mirrors FUSION_WEIGHTS speech. */
    fun fuseProbabilities(aP: Double?, sP: Double?): Double? {
        var wsum = 0.0
        var acc = 0.0
        if (aP != null) {
            val p = aP.coerceIn(1e-4, 1.0 - 1e-4)
            acc += 0.72 * ln(p / (1.0 - p)); wsum += 0.72
        }
        if (sP != null) {
            val p = sP.coerceIn(1e-4, 1.0 - 1e-4)
            acc += 0.28 * ln(p / (1.0 - p)); wsum += 0.28
        }
        if (wsum <= 0.0) return null
        return sigmoid(acc / wsum)
    }
}
