package com.mazdafuel.advisor.platform

import android.annotation.SuppressLint
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothSocket
import android.content.Context
import com.mazdafuel.advisor.core.Elm327Protocol
import com.mazdafuel.advisor.core.ElmStreamSession
import com.mazdafuel.advisor.core.ObdPollScheduler
import com.mazdafuel.advisor.core.PidProbeResult
import java.util.UUID
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

data class PairedObdDevice(
    val name: String,
    val address: String,
)

typealias LiveObdPoll = com.mazdafuel.advisor.core.LiveObdPoll

/** Direct Bluetooth Classic SPP ELM327/STN driver for the Vgate vLinker FD. */
class VlinkerFdBluetoothAdapter(private val context: Context) {
    private val btManager = context.getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager
    private val btAdapter: BluetoothAdapter? = btManager?.adapter

    private var socket: BluetoothSocket? = null
    private var session: ElmStreamSession? = null
    private val pollScheduler = ObdPollScheduler()

    val isConnected: Boolean
        get() = socket?.isConnected == true

    @SuppressLint("MissingPermission")
    fun listPairedDevices(): List<PairedObdDevice> {
        val adapter = btAdapter ?: return emptyList()
        return runCatching {
            adapter.bondedDevices
                ?.map { PairedObdDevice(name = it.name ?: "Unknown", address = it.address) }
                ?.sortedByDescending { it.name.contains("vlinker", ignoreCase = true) }
                ?: emptyList()
        }.getOrDefault(emptyList())
    }

    @SuppressLint("MissingPermission")
    suspend fun connectAndInit(deviceAddress: String): Result<Unit> = withContext(Dispatchers.IO) {
        runCatching {
            disconnect()
            val adapter = btAdapter ?: error("Bluetooth unavailable")
            val device: BluetoothDevice = if (deviceAddress.isNotBlank()) {
                adapter.getRemoteDevice(deviceAddress)
            } else {
                adapter.bondedDevices?.firstOrNull {
                    (it.name ?: "").contains("vlinker", ignoreCase = true)
                } ?: error("No paired vLinker FD found")
            }
            runCatching { adapter.cancelDiscovery() }
            val sock = device.createRfcommSocketToServiceRecord(SPP_UUID)
            sock.connect()
            socket = sock
            val elmSession = ElmStreamSession(sock.inputStream, sock.outputStream)
            session = elmSession

            // Wake STN/ELM chip, reset cleanly, and lock ISO 15765-4 CAN (ATSP6) with ATSP0 fallback.
            elmSession.sendCommand("", timeoutMs = 400L)
            elmSession.drain(120L)
            elmSession.sendCommand("ATZ", timeoutMs = 3500L)
            elmSession.drain(200L)
            for (cmd in listOf("ATE0", "ATL0", "ATS0", "ATH0")) {
                elmSession.sendCommand(cmd, timeoutMs = 1500L)
            }
            elmSession.sendCommand("ATSP6", timeoutMs = 1500L)
            val r0100 = elmSession.sendCommand("0100", timeoutMs = 3000L)
            if (!Elm327Protocol.isValidPid00Response(r0100)) {
                elmSession.sendCommand("ATSP0", timeoutMs = 1500L)
                elmSession.sendCommand("0100", timeoutMs = 5000L)
            }
        }
    }

    fun disconnect() {
        runCatching { session?.close() }
        runCatching { socket?.close() }
        session = null
        socket = null
        pollScheduler.reset()
    }

    private fun sendCommand(cmd: String, timeoutMs: Long = 1500L): String {
        val elmSession = session ?: error("OBD socket not connected")
        return elmSession.sendCommand(cmd, timeoutMs = timeoutMs)
    }

    suspend fun pollSnapshot(): Result<LiveObdPoll> = withContext(Dispatchers.IO) {
        runCatching {
            pollScheduler.poll { cmd -> sendCommand(cmd) }
        }
    }

    suspend fun probeMazda3Pids(deviceAddress: String): Result<List<PidProbeResult>> =
        withContext(Dispatchers.IO) {
            runCatching {
                if (!isConnected) {
                    connectAndInit(deviceAddress).getOrThrow()
                }
                val results = mutableListOf<PidProbeResult>()

                fun addProbe(pid: String, label: String, raw: String, decoded: String?) {
                    results.add(
                        PidProbeResult(
                            pid = pid,
                            label = label,
                            supported = decoded != null,
                            decodedValue = decoded,
                            rawResponse = raw.replace("\r", " ").replace("\n", " ").trim().take(48),
                        )
                    )
                }

                val rAti = sendCommand("ATI", timeoutMs = 2000L)
                addProbe("ATI", "Adapter ID", rAti, Elm327Protocol.decodeTextResponse(rAti))

                val rAtdp = sendCommand("ATDP", timeoutMs = 2000L)
                addProbe("ATDP", "Active Protocol", rAtdp, Elm327Protocol.decodeTextResponse(rAtdp))

                val ratrv = sendCommand("ATRV", timeoutMs = 2000L)
                addProbe("ATRV", "Adapter Voltage", ratrv, Elm327Protocol.decodeAtrv(ratrv)?.let { "%.2f V".format(it) })

                val r2f = sendCommand("012F", timeoutMs = 2000L)
                addProbe("0x2F", "Fuel Level (SAE)", r2f, Elm327Protocol.decodeFuelPct(r2f)?.let { "%.1f%%".format(it) })

                sendCommand("ATSH720", timeoutMs = 2000L)
                val r22 = sendCommand("2261B1", timeoutMs = 2000L)
                sendCommand("ATSH7DF", timeoutMs = 2000L)
                addProbe("0x2261B1", "Fuel Level (Mazda 720)", r22, Elm327Protocol.decodeMazdaMode22FuelPct(r22)?.let { "%.1f%%".format(it) })

                val r10 = sendCommand("0110", timeoutMs = 2000L)
                addProbe("0x10", "MAF Air Flow", r10, Elm327Protocol.decodeMafGps(r10)?.let { "%.2f g/s".format(it) })

                val r44 = sendCommand("0144", timeoutMs = 2000L)
                addProbe("0x44", "Commanded Lambda", r44, Elm327Protocol.decodeLambda(r44)?.let { "%.3f".format(it) })

                val r5e = sendCommand("015E", timeoutMs = 2000L)
                addProbe("0x5E", "Engine Fuel Rate", r5e, Elm327Protocol.decodeFuelRateLph(r5e)?.let { "%.2f L/h".format(it) })

                val r0c = sendCommand("010C", timeoutMs = 2000L)
                addProbe("0x0C", "Engine RPM", r0c, Elm327Protocol.decodeRpm(r0c)?.let { "%.0f rpm".format(it) })

                val r0d = sendCommand("010D", timeoutMs = 2000L)
                addProbe("0x0D", "Vehicle Speed", r0d, Elm327Protocol.decodeSpeedMph(r0d)?.let { "%.1f mph".format(it) })

                val r05 = sendCommand("0105", timeoutMs = 2000L)
                addProbe("0x05", "Coolant Temp", r05, Elm327Protocol.decodeTempC(r05, 0x05)?.let { "%.0f °C".format(it) })

                val r06 = sendCommand("0106", timeoutMs = 2000L)
                addProbe("0x06", "STFT Bank 1", r06, Elm327Protocol.decodeFuelTrimPct(r06, 0x06)?.let { "%.2f%%".format(it) })

                val r07 = sendCommand("0107", timeoutMs = 2000L)
                addProbe("0x07", "LTFT Bank 1", r07, Elm327Protocol.decodeFuelTrimPct(r07, 0x07)?.let { "%.2f%%".format(it) })

                val r1f = sendCommand("011F", timeoutMs = 2000L)
                addProbe("0x1F", "Run Time Since Start", r1f, Elm327Protocol.decodeUint16(r1f, 0x1F)?.let { "$it s" })

                val ra6 = sendCommand("01A6", timeoutMs = 2000L)
                addProbe("0xA6", "Odometer", ra6, Elm327Protocol.decodeOdometerKm(ra6)?.let { "%.1f km".format(it) })

                val r42 = sendCommand("0142", timeoutMs = 2000L)
                addProbe("0x42", "Control Module V", r42, Elm327Protocol.decodeControlModuleV(r42)?.let { "%.2f V".format(it) })

                results
            }
        }

    companion object {
        private val SPP_UUID: UUID = UUID.fromString("00001101-0000-1000-8000-00805F9B34FB")
    }
}
