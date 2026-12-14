package com.mazdafuel.advisor.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ObdPollSchedulerTest {

    @Test
    fun `cranking voltage dip is not carried onto running tick and missing voltage returns null`() {
        val scheduler = ObdPollScheduler()

        // Tick 0 (cranking): 0142 = 10.469 V (0x28E5), RPM = NO DATA, MAF = NO DATA
        val tick0 = scheduler.poll { cmd ->
            when (cmd) {
                "0142" -> "41 42 28 E5>"
                else -> "NO DATA>"
            }
        }
        assertEquals(10.469, tick0.controlModuleV ?: -1.0, 0.001)
        assertNull(tick0.rpm)

        // Tick 1 (running): 0142 = 13.812 V (0x35F4), RPM = 700 (0x0AF0), MAF = 3.57 (0x0165)
        val tick1 = scheduler.poll { cmd ->
            when (cmd) {
                "010C" -> "41 0C 0A F0>"
                "0110" -> "41 10 01 65>"
                "0142" -> "41 42 35 F4>"
                else -> "NO DATA>"
            }
        }
        assertEquals(13.812, tick1.controlModuleV ?: -1.0, 0.001)
        assertEquals(700.0, tick1.rpm ?: -1.0, 0.1)

        // Tick 2: both 0142 and ATRV return NO DATA -> must emit null, NOT stale 13.812 V
        val tick2 = scheduler.poll { cmd ->
            when (cmd) {
                "010C" -> "41 0C 0A F0>"
                "0110" -> "41 10 01 65>"
                else -> "NO DATA>"
            }
        }
        assertNull(tick2.controlModuleV)
    }

    @Test
    fun `mazda3 post-shutdown frozen rpm is suppressed when maf drops out while parked`() {
        val scheduler = ObdPollScheduler()

        // Tick 0: Live running engine (MAF=3.00 g/s, RPM=750.5, speed=0, 0142=13.8V)
        val t0 = scheduler.poll { cmd ->
            when (cmd) {
                "0110" -> "41 10 01 2C>" // 3.00 g/s
                "010C" -> "41 0C 0B BA>" // 3002/4 = 750.5 rpm
                "010D" -> "41 0D 00>"
                "0111" -> "41 11 1F>"    // ~12.2%
                "0142" -> "41 42 35 E8>" // 13.800 V
                else -> "NO DATA>"
            }
        }
        assertEquals(750.5, t0.rpm ?: -1.0, 0.01)
        assertEquals(12.16, t0.throttlePct ?: -1.0, 0.1)

        // Tick 1 (first tick after shutdown): MAF=NO DATA, RPM=750.5, speed=0 -> first frozen sample
        val t1 = scheduler.poll { cmd ->
            when (cmd) {
                "0110" -> "NO DATA>"
                "010C" -> "41 0C 0B BA>"
                "010D" -> "41 0D 00>"
                "0111" -> "41 11 1F>"
                "0142" -> "41 42 31 7B>" // 12.667 V
                else -> "NO DATA>"
            }
        }
        assertEquals(12.667, t1.controlModuleV ?: -1.0, 0.001)

        // Tick 2 (consecutive identical frozen RPM while MAF=NO DATA & speed=0) -> suppressed!
        val t2 = scheduler.poll { cmd ->
            when (cmd) {
                "0110" -> "NO DATA>"
                "010C" -> "41 0C 0B BA>"
                "010D" -> "41 0D 00>"
                "0111" -> "41 11 1F>"
                "0142" -> "41 42 31 7B>"
                else -> "NO DATA>"
            }
        }
        assertNull(t2.rpm)
        assertNull(t2.throttlePct)
        assertEquals(12.667, t2.controlModuleV ?: -1.0, 0.001)
    }

    @Test
    fun `non-maf vehicle and moving vehicle do not suppress rpm`() {
        val scheduler = ObdPollScheduler()

        // Non-MAF vehicle (0110 always NO DATA) at idle -> never suppresses RPM
        val r0 = scheduler.poll { cmd ->
            when (cmd) {
                "010C" -> "41 0C 0B BA>"
                "010D" -> "41 0D 00>"
                else -> "NO DATA>"
            }
        }
        val r1 = scheduler.poll { cmd ->
            when (cmd) {
                "010C" -> "41 0C 0B BA>"
                "010D" -> "41 0D 00>"
                else -> "NO DATA>"
            }
        }
        assertEquals(750.5, r0.rpm ?: -1.0, 0.01)
        assertEquals(750.5, r1.rpm ?: -1.0, 0.01)

        // Moving vehicle (speed > 1.0 mph) even with transient MAF dropout -> never suppresses RPM
        val sched2 = ObdPollScheduler()
        sched2.poll { cmd ->
            when (cmd) {
                "0110" -> "41 10 01 2C>"
                "010C" -> "41 0C 0B BA>"
                "010D" -> "41 0D 10>" // 16 km/h ~ 9.9 mph
                else -> "NO DATA>"
            }
        }
        val moving = sched2.poll { cmd ->
            when (cmd) {
                "0110" -> "NO DATA>"
                "010C" -> "41 0C 0B BA>"
                "010D" -> "41 0D 10>"
                else -> "NO DATA>"
            }
        }
        assertEquals(750.5, moving.rpm ?: -1.0, 0.01)
    }

    @Test
    fun `reset clears cached slow pids and frozen rpm state across reconnects`() {
        val scheduler = ObdPollScheduler()
        val t0 = scheduler.poll { cmd ->
            when (cmd) {
                "2261B1" -> "62 61 B1 32>" // 50%
                "0110" -> "41 10 01 2C>"
                "010C" -> "41 0C 0B BA>"
                "010D" -> "41 0D 00>"
                else -> "NO DATA>"
            }
        }
        assertEquals(50.0, t0.fuelPct ?: -1.0, 0.01)

        scheduler.reset()

        val afterReset = scheduler.poll { cmd ->
            when (cmd) {
                "010C" -> "41 0C 0B BA>"
                "010D" -> "41 0D 00>"
                else -> "NO DATA>"
            }
        }
        assertNull(afterReset.fuelPct)
        assertEquals(750.5, afterReset.rpm ?: -1.0, 0.01)
    }
}
