package com.voicetrace.android

import android.util.Base64
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.OutputStream
import java.net.Socket
import java.security.MessageDigest
import java.util.concurrent.LinkedBlockingDeque
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Minimal RFC6455 WebSocket session for localhost UI <-> native capture.
 *
 * The capture thread must never block on WebView socket writes: if the WebView is busy,
 * backgrounded or throttled, a synchronous write would fill the socket buffer, stall audio
 * capture, cause AudioRecord overruns (late recognition) and eventually ANR/crash. All
 * outbound frames go through a small bounded queue drained by a dedicated daemon writer;
 * when the UI lags, old binary PCM frames are dropped so the newest audio wins and control
 * / score messages are never lost.
 */
class WsSession(
    private val socket: Socket,
    private val input: BufferedInputStream,
    private val output: OutputStream,
) {
    private data class Frame(val opcode: Int, val payload: ByteArray)

    @Volatile var closed = false
        private set
    private val queue = LinkedBlockingDeque<Frame>(64)
    private val writerStarted = AtomicBoolean(false)
    @Volatile private var writer: Thread? = null

    fun handshake(key: String) {
        val guid = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        val sha1 = MessageDigest.getInstance("SHA-1").digest((key + guid).toByteArray(Charsets.US_ASCII))
        val accept = Base64.encodeToString(sha1, Base64.NO_WRAP)
        val resp = "HTTP/1.1 101 Switching Protocols\r\n" +
            "Upgrade: websocket\r\n" +
            "Connection: Upgrade\r\n" +
            "Sec-WebSocket-Accept: $accept\r\n\r\n"
        output.write(resp.toByteArray(Charsets.US_ASCII))
        output.flush()
        startWriter()
    }

    private fun startWriter() {
        if (!writerStarted.compareAndSet(false, true)) return
        val t = Thread({ writeLoop() }, "vt-ws-writer")
        t.isDaemon = true
        writer = t
        t.start()
    }

    fun sendText(text: String) = enqueue(0x1, text.toByteArray(Charsets.UTF_8))

    fun sendJson(obj: JSONObject) = sendText(obj.toString())

    fun sendBinary(data: ByteArray) = enqueue(0x2, data)

    fun sendPong(payload: ByteArray) = enqueue(0xA, payload)

    private fun enqueue(opcode: Int, payload: ByteArray) {
        if (closed) return
        val f = Frame(opcode, payload)
        if (opcode == 0x2) {
            if (!queue.offerLast(f)) {
                dropOldestBinary()
                queue.offerLast(f)
            }
            return
        }
        var guard = 0
        while (!queue.offerLast(f) && guard < 12) {
            if (!dropOldestBinary()) queue.pollFirst()
            guard++
        }
    }

    private fun dropOldestBinary(): Boolean {
        val it = queue.iterator()
        while (it.hasNext()) {
            val x = it.next()
            if (x.opcode == 0x2) {
                it.remove()
                return true
            }
        }
        return false
    }

    private fun writeLoop() {
        try {
            while (!closed) {
                val f = try { queue.take() } catch (_: InterruptedException) { break }
                if (closed) break
                writeFrameBlocking(f.opcode, f.payload)
                // Drain a batch of queued frames but keep control/score ordering intact.
                while (!closed) {
                    val next = queue.pollFirst() ?: break
                    writeFrameBlocking(next.opcode, next.payload)
                }
            }
        } catch (_: Exception) {
            closed = true
        } finally {
            try { socket.close() } catch (_: Exception) {}
        }
    }

    private fun writeFrameBlocking(opcode: Int, payload: ByteArray) {
        output.write(0x80 or opcode)
        when {
            payload.size < 126 -> output.write(payload.size)
            payload.size <= 0xFFFF -> {
                output.write(126)
                output.write((payload.size shr 8) and 0xFF)
                output.write(payload.size and 0xFF)
            }
            else -> {
                output.write(127)
                var len = payload.size.toLong()
                val bytes = ByteArray(8)
                for (i in 7 downTo 0) { bytes[i] = (len and 0xFF).toByte(); len = len shr 8 }
                output.write(bytes)
            }
        }
        output.write(payload)
        output.flush()
    }

    fun close() {
        if (closed) return
        closed = true
        queue.clear()
        try { socket.close() } catch (_: Exception) {}
        try { writer?.interrupt() } catch (_: Exception) {}
    }

    /** Read frames until close; invokes onText for text frames. */
    fun readLoop(onText: (String) -> Unit) {
        try {
            while (!closed) {
                val b0 = input.read()
                if (b0 < 0) break
                val b1 = input.read()
                if (b1 < 0) break
                val opcode = b0 and 0x0F
                val masked = (b1 and 0x80) != 0
                var len = (b1 and 0x7F).toLong()
                if (len == 126L) {
                    val a = input.read(); val b = input.read()
                    if (a < 0 || b < 0) break
                    len = ((a shl 8) or b).toLong()
                } else if (len == 127L) {
                    len = 0
                    for (i in 0 until 8) {
                        val v = input.read(); if (v < 0) return
                        len = (len shl 8) or v.toLong()
                    }
                }
                if (len > 4 * 1024 * 1024) break
                val mask = if (masked) ByteArray(4).also { m -> for (i in 0 until 4) { val v = input.read(); if (v < 0) return; m[i] = v.toByte() } } else null
                val payload = ByteArray(len.toInt())
                var off = 0
                while (off < payload.size) {
                    val r = input.read(payload, off, payload.size - off)
                    if (r < 0) break
                    off += r
                }
                if (off < payload.size) break
                if (mask != null) for (i in payload.indices) payload[i] = (payload[i].toInt() xor mask[i % 4].toInt()).toByte()
                when (opcode) {
                    0x1 -> onText(String(payload, Charsets.UTF_8))
                    0x8 -> { closed = true; break }
                    0x9 -> sendPong(payload)
                    0xA -> { /* pong */ }
                    else -> { /* ignore binary from client */ }
                }
            }
        } catch (_: Exception) {
        } finally {
            closed = true
            queue.clear()
            try { socket.close() } catch (_: Exception) {}
            try { writer?.interrupt() } catch (_: Exception) {}
        }
    }
}
