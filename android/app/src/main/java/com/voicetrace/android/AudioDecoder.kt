package com.voicetrace.android

import android.media.AudioFormat
import android.media.MediaCodec
import android.media.MediaExtractor
import android.media.MediaFormat
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder

/** Decode any platform-supported audio/video file (or WAV) to 16 kHz mono float PCM on device. */
object AudioDecoder {
    fun decodeToMono16k(path: String, maxSeconds: Double = 180.0): FloatArray {
        val file = File(path)
        if (file.name.lowercase().endsWith(".wav")) {
            val w = WaveIO.readWav(file)
            val cut = if (maxSeconds > 0) w.samples.copyOfRange(0, minOf(w.samples.size, (maxSeconds * w.sampleRate).toInt())) else w.samples
            return Dsp.resampleLinear(cut, w.sampleRate, Dsp.SR)
        }
        return decodeWithMediaCodec(file, maxSeconds)
    }

    private fun decodeWithMediaCodec(file: File, maxSeconds: Double): FloatArray {
        val extractor = MediaExtractor()
        extractor.setDataSource(file.absolutePath)
        var trackIndex = -1
        var format: MediaFormat? = null
        for (i in 0 until extractor.trackCount) {
            val f = extractor.getTrackFormat(i)
            val mime = f.getString(MediaFormat.KEY_MIME) ?: continue
            if (mime.startsWith("audio/")) { trackIndex = i; format = f; break }
        }
        require(trackIndex >= 0 && format != null) { "文件中未找到可解码的音轨" }
        extractor.selectTrack(trackIndex)
        val mime = format!!.getString(MediaFormat.KEY_MIME)!!
        if (mime == "audio/raw") {
            extractor.release()
            // fallback: try WAV regardless of extension
            return Dsp.resampleLinear(WaveIO.readWav(file).samples, 16000, 16000)
        }
        val codec = MediaCodec.createDecoderByType(mime)
        codec.configure(format, null, null, 0)
        codec.start()
        val out = FloatList()
        val info = MediaCodec.BufferInfo()
        var inputDone = false
        var outputDone = false
        var sampleRate = format.getInteger(MediaFormat.KEY_SAMPLE_RATE).takeIf { it > 0 } ?: 44100
        var channels = format.getInteger(MediaFormat.KEY_CHANNEL_COUNT).takeIf { it > 0 } ?: 1
        var pcmEncoding = AudioFormat.ENCODING_PCM_16BIT
        var rawFrames = 0
        val maxRaw = (maxSeconds * 192000 * 2).toInt().coerceAtLeast(1)
        try {
            while (!outputDone) {
                if (!inputDone) {
                    val inIdx = codec.dequeueInputBuffer(10_000)
                    if (inIdx >= 0) {
                        val buf = codec.getInputBuffer(inIdx)!!
                        val size = extractor.readSampleData(buf, 0)
                        if (size < 0) {
                            codec.queueInputBuffer(inIdx, 0, 0, 0, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
                            inputDone = true
                        } else {
                            codec.queueInputBuffer(inIdx, 0, size, extractor.sampleTime, 0)
                            extractor.advance()
                        }
                    }
                }
                val outIdx = codec.dequeueOutputBuffer(info, 10_000)
                if (outIdx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                    val nf = codec.outputFormat
                    sampleRate = nf.getInteger(MediaFormat.KEY_SAMPLE_RATE).takeIf { it > 0 } ?: sampleRate
                    channels = nf.getInteger(MediaFormat.KEY_CHANNEL_COUNT).takeIf { it > 0 } ?: channels
                    if (nf.containsKey(MediaFormat.KEY_PCM_ENCODING)) pcmEncoding = nf.getInteger(MediaFormat.KEY_PCM_ENCODING)
                } else if (outIdx >= 0) {
                    val buf = codec.getOutputBuffer(outIdx)!!
                    val byteCount = (info.offset + info.size).coerceAtMost(buf.limit())
                    buf.position(info.offset)
                    buf.limit(byteCount)
                    when (pcmEncoding) {
                        AudioFormat.ENCODING_PCM_FLOAT -> {
                            val fb = buf.order(ByteOrder.LITTLE_ENDIAN).asFloatBuffer()
                            val count = fb.remaining()
                            val arr = FloatArray(count)
                            fb.get(arr)
                            appendDownmix(arr, 1, out)
                        }
                        else -> {
                            val sb = buf.order(ByteOrder.LITTLE_ENDIAN).asShortBuffer()
                            val count = sb.remaining()
                            val arr = FloatArray(count) { sb.get(it) / 32768f }
                            appendDownmix(arr, channels, out)
                        }
                    }
                    rawFrames += info.size
                    codec.releaseOutputBuffer(outIdx, false)
                    if ((info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM) != 0) outputDone = true
                    if (rawFrames > maxRaw) outputDone = true
                }
            }
        } finally {
            try { codec.stop() } catch (_: Exception) {}
            try { codec.release() } catch (_: Exception) {}
            try { extractor.release() } catch (_: Exception) {}
        }
        val raw = out.toArray()
        val cut = if (maxSeconds > 0) raw.copyOfRange(0, minOf(raw.size, (maxSeconds * sampleRate).toInt())) else raw
        return Dsp.resampleLinear(cut, sampleRate, Dsp.SR)
    }

    private fun appendDownmix(arr: FloatArray, channels: Int, out: FloatList) {
        if (channels <= 1) { out.addAll(arr); return }
        val frames = arr.size / channels
        for (i in 0 until frames) {
            var sum = 0f
            for (c in 0 until channels) sum += arr[i * channels + c]
            out.add(sum / channels)
        }
    }

    class FloatList {
        private var buf = FloatArray(16000 * 30)
        private var size = 0
        fun add(v: Float) {
            if (size >= buf.size) buf = buf.copyOf(buf.size * 2)
            buf[size++] = v
        }
        fun addAll(arr: FloatArray) {
            if (size + arr.size > buf.size) {
                var n = buf.size
                while (n < size + arr.size) n *= 2
                buf = buf.copyOf(n)
            }
            System.arraycopy(arr, 0, buf, size, arr.size)
            size += arr.size
        }
        fun toArray(): FloatArray = buf.copyOf(size)
    }
}
