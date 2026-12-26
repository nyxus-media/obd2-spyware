package com.mazdafuel.advisor.ui

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.provider.Settings
import android.widget.Toast
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.mazdafuel.advisor.platform.AndroidAutoBannerNotifier
import com.mazdafuel.advisor.platform.PairedObdDevice

@Composable
fun HealthSettingsScreen(
    state: MainUiState,
    onSaveConfig: (String, String, Boolean) -> Unit,
    onPickTimelineJson: () -> Unit,
    onRefreshObdDevices: () -> Unit = {},
    onToggleObdDeviceList: () -> Unit = {},
    onSelectObdDevice: (PairedObdDevice) -> Unit = {},
    onProbePids: () -> Unit = {},
    onToggleMirrorNtfy: (Boolean) -> Unit = {},
    onToggleMirrorNtfyOnlyInCar: (Boolean) -> Unit = {},
    onToggleOfferScreenWatcher: () -> Unit = {},
    onSendTestAaBanner: () -> Unit = {},
) {
    val ctx = LocalContext.current
    var url by remember(state.serverBaseUrl) { mutableStateOf(state.serverBaseUrl) }
    var key by remember(state.apiKey) { mutableStateOf(state.apiKey) }
    var wifiOnly by remember(state.wifiOnlyBatchSync) { mutableStateOf(state.wifiOnlyBatchSync) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        // Vehicle Health Anomalies
        Card(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("Vehicle Health", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                val hl = state.health
                if (hl == null) {
                    Text("Connect to server to view LTFT, 12V, and warmup diagnostics.")
                } else if (hl.activeAnomalies.isEmpty()) {
                    Text("All clear — no persistent LTFT, 12V, overheat, or warmup anomalies.")
                } else {
                    hl.activeAnomalies.forEach { a ->
                        Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.errorContainer)) {
                            Column(modifier = Modifier.padding(10.dp)) {
                                Text(a.title, fontWeight = FontWeight.Bold)
                                Text(a.message, style = MaterialTheme.typography.bodySmall)
                            }
                        }
                    }
                }
                hl?.let {
                    Text(
                        "Tracked samples — LTFT: ${it.ltftSeries.size} | 12V Cycles: ${it.voltageSeries.size} | Cold Starts: ${it.warmupSeries.size}",
                        style = MaterialTheme.typography.bodySmall,
                    )
                }
            }
        }

        // OBD-II Adapter (vLinker FD Direct Bluetooth SPP)
        Card(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                    Text("OBD-II Adapter (vLinker FD)", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                    OutlinedButton(onClick = onRefreshObdDevices) { Text("Scan Paired") }
                }
                Text(
                    if (state.obdDeviceName.isNotBlank()) "Selected: ${state.obdDeviceName} (${state.obdDeviceAddress})"
                    else "No paired vLinker FD selected yet. Pair in Android Bluetooth settings (PIN 1234).",
                    style = MaterialTheme.typography.bodySmall,
                )
                OutlinedButton(
                    onClick = onToggleObdDeviceList,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text("Paired Devices (${state.pairedObdDevices.size})")
                        Icon(
                            imageVector = if (state.obdDeviceListExpanded) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                            contentDescription = if (state.obdDeviceListExpanded) "Collapse devices" else "Expand devices",
                        )
                    }
                }
                AnimatedVisibility(visible = state.obdDeviceListExpanded) {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (state.pairedObdDevices.isEmpty()) {
                            Text(
                                "No paired Bluetooth devices found. Tap Scan Paired after pairing.",
                                style = MaterialTheme.typography.bodySmall,
                            )
                        } else {
                            state.pairedObdDevices.forEach { dev ->
                                OutlinedButton(
                                    onClick = { onSelectObdDevice(dev) },
                                    modifier = Modifier.fillMaxWidth(),
                                ) {
                                    val mark = if (dev.address == state.obdDeviceAddress) "[Active] " else ""
                                    Text("$mark${dev.name} (${dev.address})")
                                }
                            }
                        }
                    }
                }
                Button(
                    onClick = onProbePids,
                    enabled = !state.isProbingPids,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(if (state.isProbingPids) "Probing Mazda3 PIDs..." else "Probe Mazda3 PIDs")
                }
                if (state.pidProbeResults.isNotEmpty()) {
                    val lines = state.pidProbeResults.map { p ->
                        val status = if (p.supported) {
                            "OK: ${p.decodedValue}"
                        } else {
                            val rawHint = if (p.rawResponse.isBlank()) "TIMEOUT" else p.rawResponse
                            "FAIL ($rawHint)"
                        }
                        "${p.pid} (${p.label}) -> $status"
                    }
                    lines.forEach { line ->
                        Text(line, style = MaterialTheme.typography.bodySmall)
                    }
                    OutlinedButton(
                        onClick = {
                            val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                            cm.setPrimaryClip(ClipData.newPlainText("Mazda3 PID Probe", lines.joinToString("\n")))
                            Toast.makeText(ctx, "Copied PID probe results", Toast.LENGTH_SHORT).show()
                        },
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text("Copy Probe Results")
                    }
                }
            }
        }

        // Timeline.json & Notification Access
        Card(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Imports & Permissions", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                Button(onClick = onPickTimelineJson, modifier = Modifier.fillMaxWidth()) {
                    Text("Import Timeline.json")
                }
                OutlinedButton(
                    onClick = { ctx.startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)) },
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text("Enable Notification Access (Uber & ntfy)")
                }
            }
        }

        // Offer Advisor & Android Auto
        Card(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Offer Advisor & Android Auto", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                Text(
                    "Staging Hub: Central Park (38.3016, -77.5096) • 1.5 mi free radius • $0.75/mi floor • $1.15/mi target",
                    style = MaterialTheme.typography.bodySmall,
                )
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("Mirror ntfy to Android Auto")
                    Switch(
                        checked = state.mirrorNtfyToAndroidAuto,
                        onCheckedChange = onToggleMirrorNtfy,
                    )
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("Only when Android Auto connected")
                    Switch(
                        checked = state.mirrorNtfyOnlyInCar,
                        enabled = state.mirrorNtfyToAndroidAuto,
                        onCheckedChange = onToggleMirrorNtfyOnlyInCar,
                    )
                }
                Button(
                    onClick = onToggleOfferScreenWatcher,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(
                        if (state.offerScreenWatcherActive) {
                            "Stop Offer Screen Watcher"
                        } else {
                            "Start Offer Screen Watcher (OCR)"
                        },
                    )
                }
                Text(
                    "Reads live offer cards on-device via ML Kit OCR and posts Central Park $/mi Android Auto banners.",
                    style = MaterialTheme.typography.bodySmall,
                )
                val channelHealth = state.bannerChannelHealth
                if (channelHealth != null && channelHealth.hasIssue) {
                    Card(
                        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.errorContainer),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Column(
                            modifier = Modifier.padding(12.dp),
                            verticalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            if (!channelHealth.notificationsEnabled) {
                                Text(
                                    "App notifications are turned off. Android Auto banners cannot appear until notifications are enabled.",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onErrorContainer,
                                )
                                Button(
                                    onClick = {
                                        ctx.startActivity(AndroidAutoBannerNotifier.channelSettingsIntent(ctx, null))
                                    },
                                    modifier = Modifier.fillMaxWidth(),
                                ) {
                                    Text("Open App Notification Settings")
                                }
                            } else {
                                Text(
                                    "Pop on screen is off for: ${channelHealth.degradedChannels.joinToString { it.label }}. Android Auto suppresses heads-up banners unless Pop on screen is enabled.",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onErrorContainer,
                                )
                                channelHealth.degradedChannels.forEach { ch ->
                                    Button(
                                        onClick = {
                                            ctx.startActivity(
                                                AndroidAutoBannerNotifier.channelSettingsIntent(ctx, ch.channelId),
                                            )
                                        },
                                        modifier = Modifier.fillMaxWidth(),
                                    ) {
                                        Text("Fix ${ch.label} Settings")
                                    }
                                }
                            }
                        }
                    }
                }
                OutlinedButton(
                    onClick = onSendTestAaBanner,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text("Test Android Auto Banner")
                }
                Text(
                    "Sideloaded APK note: in Android Auto Developer settings, enable Unknown sources and Show first line of conversations.",
                    style = MaterialTheme.typography.bodySmall,
                )
            }
        }

        // Tailscale Server Settings
        Card(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Tailscale Server Settings", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                OutlinedTextField(
                    value = url,
                    onValueChange = { url = it },
                    label = { Text("Server URL (e.g. http://100.x.y.z:8742)") },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                )
                OutlinedTextField(
                    value = key,
                    onValueChange = { key = it },
                    label = { Text("TELEMETRY_API_KEY") },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                )
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("Wi-Fi only for batch sync")
                    Switch(checked = wifiOnly, onCheckedChange = { wifiOnly = it })
                }
                Button(
                    onClick = { onSaveConfig(url, key, wifiOnly) },
                    enabled = !state.isLoading,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(if (state.isLoading) "Connecting..." else "Save & Reconnect")
                }
            }
        }
    }
}
