package com.mazdafuel.advisor.ui

import android.content.Intent
import android.provider.Settings
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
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

@Composable
fun HealthSettingsScreen(
    state: MainUiState,
    onSaveConfig: (String, String, Boolean) -> Unit,
    onPickTimelineJson: () -> Unit,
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
                    Text("Enable Uber Driver Notification Access")
                }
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
