package com.voicetrace.android

import java.io.File

object WaveIO {
    data class WavData(val samples: FloatArray, val sampleRate: Int, val channels: Int)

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
