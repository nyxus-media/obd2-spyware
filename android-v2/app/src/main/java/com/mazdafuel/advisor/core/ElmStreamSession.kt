package com.mazdafuel.advisor.core

import java.io.Closeable
import java.io.InputStream
import java.io.OutputStream
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/**
 * Dedicated blocking-read ELM327/STN stream session.
 * Never calls InputStream.available() (which returns 0 on Android BluetoothInputStream).
 */
class ElmStreamSession(
    private val input: InputStream,
    private val output: OutputStream,
) : Closeable {
    private val queue = LinkedBlockingQueue<Int>()
    @Volatile
    private var closed = false

    private val readerThread = thread(start = true, isDaemon = true, name = "elm327-reader") {
        val buf = ByteArray(256)
        try {
            while (!closed) {
                val n = input.read(buf)
                if (n < 0) break
                for (i in 0 until n) {
                    queue.offer(buf[i].toInt() and 0xFF)
                }
            }
        } catch (_: Throwable) {
            // Stream closed or socket disconnected.
        } finally {
            closed = true
        }
    }

    fun drain(quietMs: Long = 120L) {
        while (!closed) {
            if (queue.poll(quietMs, TimeUnit.MILLISECONDS) == null) {
                break
            }
        }
    }

    fun sendCommand(cmd: String, timeoutMs: Long = 1500L): String {
        if (closed) error("OBD stream closed")
        queue.clear()
        output.write("$cmd\r".toByteArray(Charsets.US_ASCII))
        output.flush()

        val sb = StringBuilder()
        val deadlineNs = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(timeoutMs.coerceAtLeast(1L))
        while (!closed) {
            val remainingMs = TimeUnit.NANOSECONDS.toMillis(deadlineNs - System.nanoTime())
            if (remainingMs <= 0L) break
            val b = queue.poll(remainingMs, TimeUnit.MILLISECONDS) ?: break
            val ch = b.toChar()
            sb.append(ch)
            if (ch == '>') break
        }
        return sb.toString()
    }

    override fun close() {
        closed = true
        readerThread.interrupt()
        runCatching { input.close() }
        runCatching { output.close() }
    }
}
