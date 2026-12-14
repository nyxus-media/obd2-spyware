package com.mazdafuel.advisor.core

import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class Elm327ProtocolTest {

    @Test
    fun `decodes standard Mode 01 PIDs, ATRV, Mazda Mode 22 6261B1, and handles NO DATA gracefully`() {
        // 012F -> 41 2F 80 -> 128*100/255 = 50.196%
        assertEquals(50.20, Elm327Protocol.decodeFuelPct("41 2F 80\r\n>") ?: -1.0, 0.05)

        // Mazda Mode 22 2261B1 -> 62 61 B1 <pct> -> direct 0..100% integer encoding
        assertEquals(51.0, Elm327Protocol.decodeMazdaMode22FuelPct("62 61 B1 33\r\n>") ?: -1.0, 0.01)
        assertEquals(57.0, Elm327Protocol.decodeMazdaMode22FuelPct("62 61 B1 39\r\n>") ?: -1.0, 0.01)
        assertEquals(0.0, Elm327Protocol.decodeMazdaMode22FuelPct("62 61 B1 00\r\n>") ?: -1.0, 0.01)
        assertEquals(100.0, Elm327Protocol.decodeMazdaMode22FuelPct("62 61 B1 64\r\n>") ?: -1.0, 0.01)
        assertNull(Elm327Protocol.decodeMazdaMode22FuelPct("62 61 B1 FF\r\n>"))

        // 0110 MAF -> 41 10 01 F4 -> (256+244)/100 = 5.00 g/s
        assertEquals(5.00, Elm327Protocol.decodeMafGps("41 10 01 F4>") ?: -1.0, 0.001)

        // 0144 Lambda -> 41 44 80 00 -> 32768/32768 = 1.000
        assertEquals(1.000, Elm327Protocol.decodeLambda("41 44 80 00>") ?: -1.0, 0.001)

        // 0106 / 0107 STFT / LTFT -> 41 06 80 (0%), 41 07 84 ((132-128)*100/128 = 3.125%)
        assertEquals(0.0, Elm327Protocol.decodeFuelTrimPct("41 06 80>", 0x06) ?: -999.0, 0.01)
        assertEquals(3.125, Elm327Protocol.decodeFuelTrimPct("41 07 84>", 0x07) ?: -999.0, 0.01)

        // 015E Fuel Rate -> 41 5E 00 28 -> 40/20 = 2.0 L/h
        assertEquals(2.0, Elm327Protocol.decodeFuelRateLph("41 5E 00 28>") ?: -1.0, 0.01)

        // 010C RPM -> 41 0C 1B 58 -> (27*256+88)/4 = 1750 rpm
        assertEquals(1750.0, Elm327Protocol.decodeRpm("41 0C 1B 58>") ?: -1.0, 0.1)

        // 0104 Engine Load -> 41 04 51 -> 81/2.55 = 31.76%
        assertEquals(31.76, Elm327Protocol.decodePercent255("41 04 51>", 0x04) ?: -1.0, 0.2)

        // 0105 Coolant Temp -> 41 05 80 -> 128 - 40 = 88 C
        assertEquals(88.0, Elm327Protocol.decodeTempC("41 05 80>", 0x05) ?: -999.0, 0.1)

        // 010F IAT / 0146 Ambient -> 41 0F 40 (24 C), 41 46 37 (15 C)
        assertEquals(24.0, Elm327Protocol.decodeTempC("41 0F 40>", 0x0F) ?: -999.0, 0.1)
        assertEquals(15.0, Elm327Protocol.decodeTempC("41 46 37>", 0x46) ?: -999.0, 0.1)

        // 0111 Throttle -> 41 11 33 -> 51*100/255 = 20.0%
        assertEquals(20.0, Elm327Protocol.decodePercent100("41 11 33>", 0x11) ?: -1.0, 0.1)

        // 011F Run time -> 41 1F 01 A4 -> 420 s
        assertEquals(420, Elm327Protocol.decodeUint16("41 1F 01 A4>", 0x1F))

        // 0131 Dist since clear -> 41 31 04 E2 -> 1250 km
        assertEquals(1250, Elm327Protocol.decodeUint16("41 31 04 E2>", 0x31))

        // 01A6 Odometer -> 41 A6 00 02 CF D5 -> 184277 / 10 = 18427.7 km
        assertEquals(18427.7, Elm327Protocol.decodeOdometerKm("41 A6 00 02 CF D5>") ?: -1.0, 0.05)

        // 010D Speed -> 41 0D 50 (80 km/h) -> 49.71 mph
        assertEquals(49.71, Elm327Protocol.decodeSpeedMph("41 0D 50>") ?: -1.0, 0.05)

        // 0142 Voltage -> 41 42 37 78 -> 14200 mV = 14.2 V; ATRV -> "14.2V"
        assertEquals(14.2, Elm327Protocol.decodeControlModuleV("41 42 37 78>") ?: -1.0, 0.01)
        assertEquals(14.2, Elm327Protocol.decodeAtrv("14.2V\r\n>") ?: -1.0, 0.01)

        // Error / unsupported responses return null
        assertNull(Elm327Protocol.decodeFuelRateLph("SEARCHING...\r\nNO DATA\r\n>"))
        assertNull(Elm327Protocol.decodeOdometerKm("UNABLE TO CONNECT\r\n>"))

        // Text responses & PID 0100 lock detection
        assertEquals("ELM327 v2.3", Elm327Protocol.decodeTextResponse("ELM327 v2.3\r\n>"))
        assertNull(Elm327Protocol.decodeTextResponse("?\r\n>"))
        assertNull(Elm327Protocol.decodeTextResponse("   \r\n>"))
        assertTrue(Elm327Protocol.isValidPid00Response("SEARCHING...\r\n41 00 BE 3E B8 13\r\n>"))
        assertFalse(Elm327Protocol.isValidPid00Response("NO DATA\r\n>"))
    }

    @Test
    fun `ElmStreamSession reads responses even when InputStream available always returns 0`() {
        val inbound = LinkedBlockingQueue<Int>()
        val zeroAvailStream = object : InputStream() {
            override fun available(): Int = 0
            override fun read(): Int = inbound.take()
            override fun read(b: ByteArray, off: Int, len: Int): Int {
                val first = inbound.take()
                b[off] = first.toByte()
                return 1
            }
        }
        val outbound = ByteArrayOutputStream()
        val session = ElmStreamSession(zeroAvailStream, outbound)
        session.use {
            val responder = Thread {
                Thread.sleep(25L)
                "41 5E 00 28\r\n>".toByteArray(Charsets.US_ASCII).forEach { inbound.offer(it.toInt() and 0xFF) }
                Thread.sleep(25L)
                "14.2V\r\n>".toByteArray(Charsets.US_ASCII).forEach { inbound.offer(it.toInt() and 0xFF) }
            }
            responder.start()

            val r1 = it.sendCommand("015E", timeoutMs = 1000L)
            assertEquals(2.0, Elm327Protocol.decodeFuelRateLph(r1) ?: -1.0, 0.01)

            val r2 = it.sendCommand("ATRV", timeoutMs = 1000L)
            assertEquals(14.2, Elm327Protocol.decodeAtrv(r2) ?: -1.0, 0.01)

            // Timeout returns cleanly without hanging
            val rTimeout = it.sendCommand("0100", timeoutMs = 60L)
            assertEquals("", rTimeout)
            responder.join(TimeUnit.SECONDS.toMillis(2))
        }
    }
}
