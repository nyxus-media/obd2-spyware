package com.mazdafuel.advisor.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.mazdafuel.advisor.core.TripCategory

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun OverviewScreen(
    state: MainUiState,
    onToggleShiftMode: (Boolean) -> Unit,
    onSelectCategory: (TripCategory) -> Unit,
    onToggleRecording: () -> Unit,
    onSyncNow: () -> Unit,
    onRefresh: () -> Unit,
    onSyncSheets: () -> Unit = {},
) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        // Capture & Shift Mode Card
        Card(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column {
                        Text("Shift Mode (Uber Eats)", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                        Text(
                            if (state.shiftModeActive) "Keeps all restaurant waits in one Shift"
                            else "Personal Trip mode (3-min pause split)",
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                    Switch(checked = state.shiftModeActive, onCheckedChange = onToggleShiftMode)
                }

                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    TripCategory.entries.forEach { cat ->
                        FilterChip(
                            selected = state.tripCategory == cat,
                            onClick = { onSelectCategory(cat) },
                            label = { Text(cat.label) },
                        )
                    }
                }

                Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(
                        onClick = onToggleRecording,
                        modifier = Modifier.weight(1f),
                        colors = if (state.recordingActive) {
                            ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error)
                        } else {
                            ButtonDefaults.buttonColors()
                        },
                    ) {
                        Text(if (state.recordingActive) "Stop Capture" else "Start 5s Capture")
                    }
                    OutlinedButton(onClick = onSyncNow) {
                        Text("Sync (${state.pendingQueueCount})")
                    }
                }
            }
        }

        // Live Vehicle Snapshot
        Card(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text("Live Vehicle (2024 Mazda3)", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedButton(onClick = onSyncSheets, enabled = !state.isSyncingSheet) {
                            Text(if (state.isSyncingSheet) "Syncing..." else "Push Sheet")
                        }
                        OutlinedButton(onClick = onRefresh) { Text("Refresh") }
                    }
                }
                val ov = state.overview
                val obd = state.obdSnapshot
                if (ov == null) {
                    Text("Connect to Tailscale server to load live vehicle state.", style = MaterialTheme.typography.bodyMedium)
                } else {
                    Text("Alert Level: ${ov.alertLevel} | Active Anomalies: ${ov.activeAnomalyCount}")
                    Text(
                        "Fuel: ${ov.smoothedFuelPct?.let { "%.1f%%".format(it) } ?: "--"} | " +
                            "Range: ${ov.estimatedRangeMiles?.let { "%.0f mi".format(it) } ?: "--"}"
                    )
                    Text(
                        "Coolant: ${obd?.coolantTempC?.let { "%.0f °C".format(it) } ?: "--"} | " +
                            "12V: ${obd?.voltageV?.let { "%.2f V".format(it) } ?: "--"} | " +
                            "RPM: ${obd?.rpm?.let { "%.0f".format(it) } ?: "--"}"
                    )
                    Text(
                        "Rolling Tank MPG: ${"%.1f".format(ov.rollingTankMpg)} | " +
                            "MAF Cal Factor: ${"%.3f".format(ov.calibration.calibrationFactor)} " +
                            if (ov.calibration.isCalibrated) "(calibrated)" else "(pending 2 full tanks)"
                    )
                }
            }
        }

        // 7-Day Summary
        state.overview?.summary7d?.let { s7 ->
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text("Last 7 Days", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                    Text("Trips: ${s7.trips} | Distance: ${"%.1f".format(s7.miles)} mi")
                    Text(
                        "Fuel Burned: ${"%.2f".format(s7.fuelGallons)} gal | " +
                            "MPG: ${s7.mpg?.let { "%.1f".format(it) } ?: "--"}"
                    )
                }
            }
        }

        Spacer(Modifier.height(16.dp))
    }
}
