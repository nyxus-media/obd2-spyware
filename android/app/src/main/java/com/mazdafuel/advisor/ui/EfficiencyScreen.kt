package com.mazdafuel.advisor.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Card
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp

@Composable
fun EfficiencyScreen(state: MainUiState) {
    val eff = state.efficiency
    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        if (eff == null) {
            Text("No efficiency data loaded yet.", style = MaterialTheme.typography.bodyMedium)
            return@Column
        }

        Card(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text("30-Day Fuel Decomposition", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                Text("Trips: ${eff.totals.trips} | Miles: ${"%.1f".format(eff.totals.miles)} | MPG: ${eff.totals.mpg?.let { "%.1f".format(it) } ?: "--"}")
                Text("Moving: ${"%.3f".format(eff.totals.movingGallons)} gal | Idle: ${"%.3f".format(eff.totals.idleGallons)} gal | Cold: ${"%.3f".format(eff.totals.coldStartGallons)} gal")
                Text("Total Climb: ${"%.0f".format(eff.totals.climbMeters)} m | Restarts: ${eff.totals.restartCount}")
            }
        }

        Card(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("MPG by Speed Band", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                eff.bySpeedBand.forEach { (band, metrics) ->
                    val mpgVal = metrics.mpg ?: 0.0
                    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                        Text(band)
                        Text("${"%.1f".format(metrics.miles)} mi | ${metrics.mpg?.let { "%.1f MPG".format(it) } ?: "--"}")
                    }
                    LinearProgressIndicator(
                        progress = { (mpgVal / 45.0).toFloat().coerceIn(0f, 1f) },
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
            }
        }

        Card(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("By Trip Category", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                eff.byCategory.forEach { (cat, m) ->
                    Text(
                        "$cat: ${m.trips} trips, ${"%.1f".format(m.miles)} mi, " +
                            "${m.mpg?.let { "%.1f MPG".format(it) } ?: "--"} (idle ${"%.2f".format(m.idleGallons)} gal)"
                    )
                }
            }
        }
    }
}
