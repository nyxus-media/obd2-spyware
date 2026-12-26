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
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExposedDropdownMenuBox
import androidx.compose.material3.ExposedDropdownMenuDefaults
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.MenuAnchorType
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
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.mazdafuel.advisor.core.RefuelComparisonDto
import com.mazdafuel.advisor.core.RefuelDraft

@OptIn(ExperimentalLayoutApi::class, ExperimentalMaterial3Api::class)
@Composable
fun RefuelScreen(
    state: MainUiState,
    onUpdateDraft: ((RefuelDraft) -> RefuelDraft) -> Unit,
    onSubmitRefuel: () -> Unit,
    onRefreshSummary: () -> Unit,
) {
    val draft = state.refuelDraft
    var stationMenuExpanded by remember { mutableStateOf(false) }

    val summary = state.refuelSummary
    val openTank = summary?.openTank
    val totalPreview = remember(draft.pricePerGal, draft.gallons) {
        val p = draft.pricePerGal.toDoubleOrNull()
        val g = draft.gallons.toDoubleOrNull()
        if (p != null && g != null && p > 0 && g > 0) p * g else null
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        // Open-Tank OBD2 Tracker Card
        Card(modifier = Modifier.fillMaxWidth()) {
            Column(
                modifier = Modifier.padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        "Current Tank (OBD2)",
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.Bold,
                    )
                    OutlinedButton(onClick = onRefreshSummary) {
                        Text("Refresh")
                    }
                }
                if (summary == null) {
                    Text(
                        "Connect to Tailscale server to load OBD2 tank progress.",
                        style = MaterialTheme.typography.bodySmall,
                    )
                } else {
                    val sourceLabel = when (openTank?.distanceSource) {
                        "obd_odometer" -> "ECU Odo"
                        "gps_haversine" -> "GPS est."
                        else -> "--"
                    }
                    Text(
                        "OBD2 Miles ($sourceLabel): ${"%.1f".format(openTank?.obdMiles ?: 0.0)} mi | " +
                            "MAF Burn: ${"%.2f".format(openTank?.obdCalMafGallons ?: 0.0)} gal | " +
                            "Est. MPG: ${openTank?.obdMpg?.let { "%.1f".format(it) } ?: "--"}",
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    Text(
                        "Last Odometer: ${summary.lastOdometer?.let { "%.1f mi".format(it) } ?: "--"} | " +
                            "OBD2 Samples: ${openTank?.obdSampleCount ?: 0}",
                        style = MaterialTheme.typography.bodySmall,
                    )
                    if (!openTank?.warning.isNullOrBlank()) {
                        Text(
                            openTank!!.warning!!,
                            color = MaterialTheme.colorScheme.error,
                            style = MaterialTheme.typography.bodySmall,
                            fontWeight = FontWeight.Medium,
                        )
                    }
                }
            }
        }

        // Gas Fill-Up Entry Form
        Card(modifier = Modifier.fillMaxWidth()) {
            Column(
                modifier = Modifier.padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Text(
                    "Log Gas Fill-Up",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold,
                )

                Text("Card Used", style = MaterialTheme.typography.labelMedium)
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    RefuelDraft.PRESET_CARDS.forEach { card ->
                        FilterChip(
                            selected = draft.selectedCardChip == card,
                            onClick = { onUpdateDraft { it.copy(selectedCardChip = card) } },
                            label = { Text(card) },
                        )
                    }
                }
                if (draft.selectedCardChip == RefuelDraft.OTHER_OPTION) {
                    OutlinedTextField(
                        value = draft.customCard,
                        onValueChange = { value -> onUpdateDraft { it.copy(customCard = value) } },
                        label = { Text("Custom Card Name") },
                        modifier = Modifier.fillMaxWidth(),
                        singleLine = true,
                    )
                }

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    OutlinedTextField(
                        value = draft.tripMiles,
                        onValueChange = { value -> onUpdateDraft { it.copy(tripMiles = value) } },
                        label = { Text("Trip Miles (Odometer?)") },
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                        modifier = Modifier.weight(1f),
                        singleLine = true,
                    )
                    if (openTank != null && openTank.obdMiles > 0.0) {
                        OutlinedButton(
                            onClick = {
                                val formatted = "%.1f".format(openTank.obdMiles)
                                onUpdateDraft { it.copy(tripMiles = formatted) }
                            },
                        ) {
                            Text("Use OBD2")
                        }
                    }
                }

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    OutlinedTextField(
                        value = draft.displayedMpg,
                        onValueChange = { value -> onUpdateDraft { it.copy(displayedMpg = value) } },
                        label = { Text("Dash MPG") },
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                        modifier = Modifier.weight(1f),
                        singleLine = true,
                    )
                    OutlinedTextField(
                        value = draft.pricePerGal,
                        onValueChange = { value -> onUpdateDraft { it.copy(pricePerGal = value) } },
                        label = { Text("Gas $/gal") },
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                        modifier = Modifier.weight(1f),
                        singleLine = true,
                    )
                }

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    OutlinedTextField(
                        value = draft.gallons,
                        onValueChange = { value -> onUpdateDraft { it.copy(gallons = value) } },
                        label = { Text("Gallons") },
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                        modifier = Modifier.weight(1f),
                        singleLine = true,
                    )
                    ExposedDropdownMenuBox(
                        expanded = stationMenuExpanded,
                        onExpandedChange = { stationMenuExpanded = !stationMenuExpanded },
                        modifier = Modifier.weight(1f),
                    ) {
                        OutlinedTextField(
                            value = draft.selectedStation,
                            onValueChange = {},
                            readOnly = true,
                            label = { Text("Station") },
                            trailingIcon = {
                                ExposedDropdownMenuDefaults.TrailingIcon(expanded = stationMenuExpanded)
                            },
                            modifier = Modifier
                                .menuAnchor(MenuAnchorType.PrimaryNotEditable)
                                .fillMaxWidth(),
                            singleLine = true,
                        )
                        ExposedDropdownMenu(
                            expanded = stationMenuExpanded,
                            onDismissRequest = { stationMenuExpanded = false },
                        ) {
                            RefuelDraft.PRESET_STATIONS.forEach { option ->
                                DropdownMenuItem(
                                    text = { Text(option) },
                                    onClick = {
                                        stationMenuExpanded = false
                                        onUpdateDraft { it.copy(selectedStation = option) }
                                    },
                                )
                            }
                        }
                    }
                }

                if (draft.selectedStation == RefuelDraft.OTHER_OPTION) {
                    OutlinedTextField(
                        value = draft.customStation,
                        onValueChange = { value -> onUpdateDraft { it.copy(customStation = value) } },
                        label = { Text("Custom Station Name") },
                        modifier = Modifier.fillMaxWidth(),
                        singleLine = true,
                    )
                }

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text("Full Tank (shutoff)", style = MaterialTheme.typography.bodyMedium)
                        Text(
                            if (draft.isFullTank) "Closes MAF calibration window"
                            else "Partial refuel (carries forward)",
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                    Switch(
                        checked = draft.isFullTank,
                        onCheckedChange = { checked -> onUpdateDraft { it.copy(isFullTank = checked) } },
                    )
                }

                if (totalPreview != null) {
                    Text(
                        "Estimated Total: $${"%.2f".format(totalPreview)}",
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.Medium,
                    )
                }

                if (state.refuelValidationError != null) {
                    Text(
                        state.refuelValidationError,
                        color = MaterialTheme.colorScheme.error,
                        style = MaterialTheme.typography.bodySmall,
                    )
                }

                Button(
                    onClick = onSubmitRefuel,
                    enabled = !state.isSubmittingRefuel,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(if (state.isSubmittingRefuel) "Saving..." else "Log Fill-Up")
                }
            }
        }

        // Latest Submitted Comparison
        state.lastSubmittedRefuel?.comparison?.let { latest ->
            ComparisonCard(title = "Latest Fill-Up: Manual vs. OBD2", comp = latest)
        }

        // Recent Historical Tank Comparisons
        val recent = summary?.recentComparisons.orEmpty()
        if (recent.isNotEmpty()) {
            Text(
                "Recent Tanks: Manual vs. OBD2",
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.Bold,
            )
            recent.take(5).forEach { comp ->
                ComparisonCard(
                    title = "${comp.refuelTimestamp.take(10)} • ${comp.station.ifBlank { "Refuel" }}",
                    comp = comp,
                )
            }
        }

        Spacer(Modifier.height(16.dp))
    }
}

@Composable
private fun ComparisonCard(
    title: String,
    comp: RefuelComparisonDto,
) {
    val containerColor = when (comp.coverageStatus) {
        "Full OBD2" -> MaterialTheme.colorScheme.secondaryContainer
        "Partial OBD2" -> MaterialTheme.colorScheme.surfaceVariant
        else -> MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.6f)
    }
    Card(
        modifier = Modifier.fillMaxWidth(),
        colors = CardDefaults.cardColors(containerColor = containerColor),
    ) {
        Column(
            modifier = Modifier.padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                Text(comp.coverageStatus, style = MaterialTheme.typography.labelSmall)
            }
            Text(
                "Manual: ${comp.manualTripMiles?.let { "%.1f mi".format(it) } ?: "--"} | " +
                    "${"%.3f".format(comp.manualGallons)} gal | " +
                    "MPG ${comp.manualMpg?.let { "%.1f".format(it) } ?: "--"} | " +
                    "$${"%.2f".format(comp.manualCostUsd)}",
                style = MaterialTheme.typography.bodySmall,
            )
            Text(
                "OBD2: ${"%.1f".format(comp.obdMiles)} mi | " +
                    "${"%.3f".format(comp.obdCalMafGallons)} gal (MAF) | " +
                    "MPG ${comp.obdMpg?.let { "%.1f".format(it) } ?: "--"} | " +
                    "${comp.obdEstCostUsd?.let { "$%.2f".format(it) } ?: "--"}",
                style = MaterialTheme.typography.bodySmall,
            )
            val errStr = comp.gallonsErrorPct?.let { "%+.2f%% gal".format(it) } ?: "--"
            val mpgDeltaStr = comp.mpgDelta?.let { "%+.1f MPG".format(it) } ?: "--"
            val calStr = comp.impliedCalibrationFactor?.let { "%.4f".format(it) } ?: "--"
            Text(
                "Delta: $errStr | $mpgDeltaStr | Implied Cal: $calStr",
                style = MaterialTheme.typography.bodySmall,
                fontWeight = FontWeight.Medium,
            )
        }
    }
}
