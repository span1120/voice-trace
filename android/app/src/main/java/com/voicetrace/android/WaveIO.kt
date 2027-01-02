package com.voicetrace.android

import java.io.File

object WaveIO {
    data class WavData(val samples: FloatArray, val sampleRate: Int, val channels: Int)

    /** Write mono 16-bit PCM WAV (used by the 15 s interval test recording). */
    fun writeWav16(file: File, samples: FloatArray, sampleRate: Int = 16000) {
        val n = samples.size
        val dataBytes = n * 2
        val out = ByteArray(44 + dataBytes)
        fun putStr(off: Int, s: String) { for (i in s.indices) out[off + i] = s[i].code.toByte() }
        fun put32le(off: Int, v: Int) {
            out[off] = (v and 0xFF).toByte(); out[off + 1] = ((v shr 8) and 0xFF).toByte()
            out[off + 2] = ((v shr 16) and 0xFF).toByte(); out[off + 3] = ((v shr 24) and 0xFF).toByte()
        }
        fun put16le(off: Int, v: Int) { out[off] = (v and 0xFF).toByte(); out[off + 1] = ((v shr 8) and 0xFF).toByte() }
        putStr(0, "RIFF"); put32le(4, 36 + dataBytes); putStr(8, "WAVE")
        putStr(12, "fmt "); put32le(16, 16); put16le(20, 1); put16le(22, 1)
        put32le(24, sampleRate); put32le(28, sampleRate * 2); put16le(32, 2); put16le(34, 16)
        putStr(36, "data"); put32le(40, dataBytes)
        var p = 44
        for (s in samples) {
            val c = s.coerceIn(-1f, 1f)
            val v = if (c < 0f) (c * 32768f).toInt().coerceIn(-32768, 32767)
            else (c * 32767f).toInt().coerceIn(0, 32767)
            out[p] = (v and 0xFF).toByte(); out[p + 1] = ((v shr 8) and 0xFF).toByte()
            p += 2
        }
        file.parentFile?.mkdirs()
        val tmp = File(file.parentFile, file.name + ".part")
        tmp.writeBytes(out)
        if (!tmp.renameTo(file)) { tmp.copyTo(file, overwrite = true); tmp.delete() }
    }

    fun readWav(file: File): WavData {
        val b = file.readBytes()
        require(b.size >= 44 && String(b, 0, 4, Charsets.US_ASCII) == "RIFF" && String(b, 8, 4, Charsets.US_ASCII) == "WAVE") { "不是有效的 WAV 文件" }
        var p = 12
        var fmtTag = 1
        var channels = 1
        var sr = 16000
        var bits = 16
        var dataOff = -1
        var dataLen = 0
        while (p + 8 <= b.size) {
            val id = String(b, p, 4, Charsets.US_ASCII)
            val sz = le32(b, p + 4)
            if (id == "fmt " && p + 8 + 16 <= b.size) {
                fmtTag = le16(b, p + 8)
                channels = le16(b, p + 10).coerceAtLeast(1)
                sr = le32(b, p + 12).coerceAtLeast(8000)
                bits = le16(b, p + 22)
            } else if (id == "data") {
                dataOff = p + 8
                dataLen = sz.coerceAtMost(b.size - dataOff).coerceAtLeast(0)
                break
            }
            p += 8 + sz + (sz and 1)
        }
        require(dataOff >= 0) { "WAV 缺少数据块" }
        val bytesPerSample = (bits + 7) / 8
        val frameBytes = bytesPerSample * channels
        if (frameBytes <= 0) return WavData(FloatArray(0), sr, channels)
        val frames = dataLen / frameBytes
        val out = FloatArray(frames)
        var off = dataOff
        for (i in 0 until frames) {
            var sum = 0f
            for (c in 0 until channels) {
                sum += when {
                    fmtTag == 3 && bits == 32 -> Float.fromBits(le32(b, off))
                    bits == 16 -> le16Signed(b, off) / 32768f
                    bits == 24 -> {
                        val v = (b[off].toInt() and 0xFF) or ((b[off + 1].toInt() and 0xFF) shl 8) or (b[off + 2].toInt() shl 16)
                        v / 8388608f
                    }
                    bits == 32 -> le32(b, off) / 2147483648f
                    bits == 8 -> ((b[off].toInt() and 0xFF) - 128) / 128f
                    else -> 0f
                }
                off += bytesPerSample
            }
            out[i] = sum / channels
        }
        return WavData(out, sr, channels)
    }

    private fun le16(b: ByteArray, p: Int): Int = (b[p].toInt() and 0xFF) or ((b[p + 1].toInt() and 0xFF) shl 8)
    private fun le16Signed(b: ByteArray, p: Int): Int {
        val v = le16(b, p)
        return if (v >= 32768) v - 65536 else v
    }
    private fun le32(b: ByteArray, p: Int): Int =
        (b[p].toInt() and 0xFF) or ((b[p + 1].toInt() and 0xFF) shl 8) or
            ((b[p + 2].toInt() and 0xFF) shl 16) or ((b[p + 3].toInt() and 0xFF) shl 24)
}
