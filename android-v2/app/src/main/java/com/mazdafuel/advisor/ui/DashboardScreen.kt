package com.mazdafuel.advisor.ui

import android.content.Intent
import android.net.Uri
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.mazdafuel.advisor.core.DashboardFuelEfficiencyDto
import com.mazdafuel.advisor.core.DashboardRefuelHistoryDto
import com.mazdafuel.advisor.core.DashboardResponse
import com.mazdafuel.advisor.core.DashboardSpeedBandDto
import com.mazdafuel.advisor.core.DashboardTripDto
import com.mazdafuel.advisor.core.DashboardUberWeekDto
import com.mazdafuel.advisor.core.DashboardUiStateHelper
import com.mazdafuel.advisor.core.SpeedBandViewMode
import kotlinx.coroutines.launch

private enum class DashboardSubTab(val label: String) {
    FUEL("Fuel"),
    UBER_EATS("Uber Eats"),
    TRIPS("Trips"),
    FILL_UPS("Fill-Ups"),
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DashboardScreen(
    state: MainUiState,
    onRefresh: () -> Unit,
    onSyncSheets: () -> Unit,
) {
    val ctx = LocalContext.current
    val dashboard = state.dashboard
    var selectedSubTabIdx by rememberSaveable { mutableIntStateOf(0) }
    val selectedSubTab = DashboardSubTab.entries.getOrElse(selectedSubTabIdx) { DashboardSubTab.FUEL }
    val warnings = remember(dashboard) { DashboardUiStateHelper.collectWarnings(dashboard) }
    var expandedSections by remember(dashboard?.generatedAtUtc) {
        mutableStateOf(DashboardUiStateHelper.defaultExpandedSections(warnings))
    }

    PullToRefreshBox(
        isRefreshing = state.isLoading,
        onRefresh = onRefresh,
        modifier = Modifier.fillMaxSize(),
    ) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            // Header + compact actions
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    "Dashboard",
                    style = MaterialTheme.typography.titleLarge,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                Row(
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    IconButton(onClick = onRefresh, enabled = !state.isLoading) {
                        if (state.isLoading) {
                            CircularProgressIndicator(
                                modifier = Modifier.size(18.dp),
                                strokeWidth = 2.dp,
                            )
                        } else {
                            Icon(
                                imageVector = Icons.Default.Refresh,
                                contentDescription = "Refresh Dashboard",
                            )
                        }
                    }
                    OutlinedButton(
                        onClick = onSyncSheets,
                        enabled = !state.isSyncingSheet,
                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                    ) {
                        Text(
                            if (state.isSyncingSheet) "Syncing..." else "Sync",
                            maxLines = 1,
                            softWrap = false,
                        )
                    }
                    if (!dashboard?.spreadsheetUrl.isNullOrBlank()) {
                        OutlinedButton(
                            onClick = {
                                ctx.startActivity(
                                    Intent(Intent.ACTION_VIEW, Uri.parse(dashboard!!.spreadsheetUrl)),
                                )
                            },
                            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                        ) {
                            Text("Sheets", maxLines = 1, softWrap = false)
                        }
                    }
                }
            }

            if (dashboard == null) {
                Card(modifier = Modifier.fillMaxWidth()) {
                    Text(
                        "Pull down or tap Refresh after connecting to your PC server to load your Dashboard.",
                        modifier = Modifier.padding(16.dp),
                        style = MaterialTheme.typography.bodyMedium,
                    )
                }
                return@Column
            }

        // Dedicated Warnings Accordion (above everything else)
        WarningsAccordionSection(
            warnings = warnings,
            expanded = DashboardUiStateHelper.KEY_WARNINGS in expandedSections,
            onToggle = {
                expandedSections = DashboardUiStateHelper.toggleSection(
                    expandedSections,
                    DashboardUiStateHelper.KEY_WARNINGS,
                )
            },
        )

        // Variant A Segmented Sub-Tabs (fit-to-content width)
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            DashboardSubTab.entries.forEachIndexed { idx, tab ->
                FilterChip(
                    selected = selectedSubTabIdx == idx,
                    onClick = { selectedSubTabIdx = idx },
                    label = {
                        Text(
                            tab.label,
                            maxLines = 1,
                            softWrap = false,
                        )
                    },
                )
            }
        }

        when (selectedSubTab) {
            DashboardSubTab.FUEL -> FuelTabContent(
                fuel = dashboard.fuelEfficiency,
                expandedSections = expandedSections,
                onToggleSection = { key ->
                    expandedSections = DashboardUiStateHelper.toggleSection(expandedSections, key)
                },
            )
            DashboardSubTab.UBER_EATS -> UberEatsTabContent(
                weeks = dashboard.uberEatsWeeks,
                expandedSections = expandedSections,
                onToggleSection = { key ->
                    expandedSections = DashboardUiStateHelper.toggleSection(expandedSections, key)
                },
            )
            DashboardSubTab.TRIPS -> TripsTabContent(
                trips = dashboard.recentTrips,
                expandedSections = expandedSections,
                onToggleSection = { key ->
                    expandedSections = DashboardUiStateHelper.toggleSection(expandedSections, key)
                },
            )
            DashboardSubTab.FILL_UPS -> FillUpsTabContent(
                history = dashboard.refuelHistory,
                expandedSections = expandedSections,
                onToggleSection = { key ->
                    expandedSections = DashboardUiStateHelper.toggleSection(expandedSections, key)
                },
            )
        }

        Spacer(Modifier.height(12.dp))
        }
    }
}

@Composable
private fun WarningsAccordionSection(
    warnings: List<String>,
    expanded: Boolean,
    onToggle: () -> Unit,
) {
    val hasWarnings = warnings.isNotEmpty()
    val containerColor = if (hasWarnings) {
        MaterialTheme.colorScheme.errorContainer
    } else {
        MaterialTheme.colorScheme.secondaryContainer
    }
    DashboardAccordionCard(
        title = "Warnings",
        summary = if (hasWarnings) "${warnings.size} active" else "All clear",
        expanded = expanded,
        onToggle = onToggle,
        containerColor = containerColor,
    ) {
        if (!hasWarnings) {
            Text(
                "All clear — no vehicle health anomalies or unlogged fill-ups.",
                style = MaterialTheme.typography.bodySmall,
            )
        } else {
            warnings.forEach { msg ->
                Text(
                    "• $msg",
                    style = MaterialTheme.typography.bodySmall,
                    fontWeight = FontWeight.Medium,
                    color = MaterialTheme.colorScheme.onErrorContainer,
                )
            }
        }
    }
}

@Composable
private fun FuelTabContent(
    fuel: DashboardFuelEfficiencyDto,
    expandedSections: Set<String>,
    onToggleSection: (String) -> Unit,
) {
    val t = fuel.totals
    DashboardAccordionCard(
        title = "30-Day Fuel & Efficiency",
        summary = "${t.mpg?.let { "%.1f".format(it) } ?: "--"} MPG · ${"%.0f".format(t.miles)} mi",
        expanded = DashboardUiStateHelper.KEY_FUEL_SUMMARY in expandedSections,
        onToggle = { onToggleSection(DashboardUiStateHelper.KEY_FUEL_SUMMARY) },
    ) {
        MetricPairRow("Overall MPG", t.mpg?.let { "%.1f".format(it) } ?: "--", "Rolling Tank MPG", "%.1f".format(fuel.rollingTankMpg))
        MetricPairRow("Distance", "%.1f mi".format(t.miles), "Fuel Burned", "%.2f gal".format(t.gallons))
        MetricPairRow("Idle Fuel", "%.2f gal".format(t.idleGallons), "Cold-Start Fuel", "%.2f gal".format(t.coldStartGallons))
        MetricPairRow(
            "Restarts",
            "${t.restartCount}",
            "MAF Calibration",
            "${"%.4f".format(fuel.calibration.calibrationFactor)} (${if (fuel.calibration.isCalibrated) "Cal" else "Raw"})",
        )
    }

    DashboardAccordionCard(
        title = "Speed Bands (${fuel.days}d)",
        summary = "${"%.0f".format(t.miles)} mi",
        expanded = DashboardUiStateHelper.KEY_SPEED_BANDS in expandedSections,
        onToggle = { onToggleSection(DashboardUiStateHelper.KEY_SPEED_BANDS) },
    ) {
        SpeedBandCarousel(bands = fuel.bySpeedBand)
    }

    DashboardAccordionCard(
        title = "By Trip Category",
        summary = "${fuel.byCategory.size} categories",
        expanded = DashboardUiStateHelper.KEY_CATEGORIES in expandedSections,
        onToggle = { onToggleSection(DashboardUiStateHelper.KEY_CATEGORIES) },
    ) {
        if (fuel.byCategory.isEmpty()) {
            Text("No categorized trips in the last ${fuel.days} days.", style = MaterialTheme.typography.bodySmall)
        } else {
            fuel.byCategory.forEach { cat ->
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Text("${cat.label} (${cat.trips})", style = MaterialTheme.typography.bodySmall, fontWeight = FontWeight.Medium)
                    Text(
                        "${"%.1f".format(cat.miles)} mi · ${cat.mpg?.let { "%.1f MPG".format(it) } ?: "--"}",
                        style = MaterialTheme.typography.bodySmall,
                    )
                }
            }
        }
    }
}

@Composable
private fun SpeedBandCarousel(bands: List<DashboardSpeedBandDto>) {
    if (bands.isEmpty()) {
        Text("No speed-band telemetry yet.", style = MaterialTheme.typography.bodySmall)
        return
    }
    val pagerState = rememberPagerState(pageCount = { 2 })
    val scope = rememberCoroutineScope()
    val currentMode = if (pagerState.currentPage == 0) SpeedBandViewMode.BARS else SpeedBandViewMode.SHARE

    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            FilterChip(
                selected = currentMode == SpeedBandViewMode.BARS,
                onClick = { scope.launch { pagerState.animateScrollToPage(0) } },
                label = { Text("Bars") },
            )
            FilterChip(
                selected = currentMode == SpeedBandViewMode.SHARE,
                onClick = { scope.launch { pagerState.animateScrollToPage(1) } },
                label = { Text("Share") },
            )
        }
        Row(horizontalArrangement = Arrangement.spacedBy(5.dp)) {
            repeat(2) { idx ->
                Box(
                    modifier = Modifier
                        .size(7.dp)
                        .clip(CircleShape)
                        .background(
                            if (pagerState.currentPage == idx) MaterialTheme.colorScheme.primary
                            else MaterialTheme.colorScheme.outlineVariant,
                        ),
                )
            }
        }
    }

    val pagerHeight = (bands.size * 38 + 20).dp
    HorizontalPager(
        state = pagerState,
        modifier = Modifier
            .fillMaxWidth()
            .height(pagerHeight),
        verticalAlignment = Alignment.Top,
    ) { page ->
        if (page == 0) {
            val maxMiles = bands.maxOfOrNull { it.miles }?.coerceAtLeast(1.0) ?: 1.0
            Column(
                modifier = Modifier.fillMaxSize(),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                bands.forEach { b ->
                    Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                        ) {
                            Text(b.label, style = MaterialTheme.typography.bodySmall)
                            Text(
                                "${b.mpg?.let { "%.1f MPG".format(it) } ?: "--"} · ${"%.0f".format(b.miles)} mi",
                                style = MaterialTheme.typography.bodySmall,
                                fontWeight = FontWeight.Medium,
                            )
                        }
                        LinearProgressIndicator(
                            progress = { (b.miles / maxMiles).toFloat().coerceIn(0f, 1f) },
                            modifier = Modifier
                                .fillMaxWidth()
                                .height(7.dp)
                                .clip(RoundedCornerShape(999.dp)),
                        )
                    }
                }
            }
        } else {
            val palette = listOf(
                Color(0xFF2563EB),
                Color(0xFF0EA5E9),
                Color(0xFF10B981),
                Color(0xFF8B5CF6),
            )
            val totalMiles = bands.sumOf { it.miles }.coerceAtLeast(1.0)
            Column(
                modifier = Modifier.fillMaxSize(),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(14.dp)
                        .clip(RoundedCornerShape(999.dp)),
                    horizontalArrangement = Arrangement.spacedBy(2.dp),
                ) {
                    bands.forEachIndexed { idx, b ->
                        val frac = (b.miles / totalMiles).toFloat().coerceAtLeast(0.02f)
                        Box(
                            modifier = Modifier
                                .weight(frac)
                                .height(14.dp)
                                .background(palette[idx % palette.size]),
                        )
                    }
                }
                bands.forEachIndexed { idx, b ->
                    val pct = (b.miles / totalMiles) * 100.0
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Row(
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Box(
                                modifier = Modifier
                                    .size(9.dp)
                                    .clip(RoundedCornerShape(2.dp))
                                    .background(palette[idx % palette.size]),
                            )
                            Text(b.label, style = MaterialTheme.typography.bodySmall)
                        }
                        Text(
                            "${"%.0f".format(pct)}% · ${b.mpg?.let { "%.1f MPG".format(it) } ?: "--"}",
                            style = MaterialTheme.typography.bodySmall,
                            fontWeight = FontWeight.Medium,
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun UberEatsTabContent(
    weeks: List<DashboardUberWeekDto>,
    expandedSections: Set<String>,
    onToggleSection: (String) -> Unit,
) {
    if (weeks.isEmpty()) {
        Card(modifier = Modifier.fillMaxWidth()) {
            Text(
                "No Uber Eats weekly statements imported yet.",
                modifier = Modifier.padding(16.dp),
                style = MaterialTheme.typography.bodyMedium,
            )
        }
        return
    }
    weeks.forEachIndexed { idx, w ->
        val key = "uber_${w.weekStartLocal}"
        val defaultOpen = idx == 0 && "uber_init_${w.weekStartLocal}" !in expandedSections
        val isExpanded = if (key in expandedSections) true else (idx == 0 && "${key}_closed" !in expandedSections)
        DashboardAccordionCard(
            title = "Week ${w.weekStartLocal} → ${w.weekEndLocal}",
            summary = "$${"%.2f".format(w.grossEarningsUsd)} · $${"%.2f".format(w.cashFlowNetPerHr)}/hr",
            expanded = isExpanded,
            onToggle = {
                if (idx == 0 && key !in expandedSections && "${key}_closed" !in expandedSections) {
                    onToggleSection("${key}_closed")
                } else {
                    onToggleSection(key)
                }
            },
        ) {
            MetricPairRow("Gross", "$${"%.2f".format(w.grossEarningsUsd)}", "Cash-Flow Net", "$${"%.2f".format(w.cashFlowNetUsd)} ($${"%.2f".format(w.cashFlowNetPerHr)}/hr)")
            MetricPairRow("Base / Tips", "$${"%.2f".format(w.baseFareUsd)} / $${"%.2f".format(w.tipUsd)}", "Deliveries / Shifts", "${w.deliveryCount} / ${w.shiftCount} (${"%.1f".format(w.activeHours)}h)")
            MetricPairRow(
                "Delivery / Bookend",
                "${w.deliveryMiles?.let { "%.1f".format(it) } ?: "--"} / ${w.bookendMiles?.let { "%.1f".format(it) } ?: "--"} mi",
                "Net Fuel / Tax Res",
                "${w.netFuelCostUsd?.let { "$%.2f".format(it) } ?: "--"} / ${w.estimatedTaxReserveUsd?.let { "$%.2f".format(it) } ?: "--"}",
            )
        }
    }
}

@Composable
private fun TripsTabContent(
    trips: List<DashboardTripDto>,
    expandedSections: Set<String>,
    onToggleSection: (String) -> Unit,
) {
    if (trips.isEmpty()) {
        Card(modifier = Modifier.fillMaxWidth()) {
            Text(
                "No trips recorded in the last 30 days.",
                modifier = Modifier.padding(16.dp),
                style = MaterialTheme.typography.bodyMedium,
            )
        }
        return
    }
    trips.forEach { tr ->
        val key = "trip_${tr.startUtc}"
        val label = tr.destination.ifBlank { tr.categoryLabel }
        val dateStr = tr.startUtc.take(10)
        DashboardAccordionCard(
            title = "$label · $dateStr",
            summary = "${"%.1f".format(tr.distanceMiles)} mi · ${tr.mpg?.let { "%.1f MPG".format(it) } ?: "--"}",
            expanded = key in expandedSections,
            onToggle = { onToggleSection(key) },
        ) {
            MetricPairRow("Category", tr.categoryLabel, "Duration", "${"%.0f".format(tr.durationMinutes)} min")
            MetricPairRow("Fuel Burned", "${"%.3f".format(tr.fuelGallons)} gal", "Idle", "${"%.3f".format(tr.idleGallons)} gal (${"%.1f".format(tr.idleMinutes)} min)")
            MetricPairRow("Restarts", "${tr.restartCount}", "Weather", tr.weatherTempC?.let { "%.1f °C".format(it) } ?: "--")
        }
    }
}

@Composable
private fun FillUpsTabContent(
    history: DashboardRefuelHistoryDto,
    expandedSections: Set<String>,
    onToggleSection: (String) -> Unit,
) {
    val ot = history.openTank
    val sourceLabel = when (ot.distanceSource) {
        "obd_odometer" -> "ECU Odo"
        "gps_haversine" -> "GPS"
        else -> "--"
    }
    DashboardAccordionCard(
        title = "Current Open Tank",
        summary = "${"%.1f".format(ot.obdMiles)} mi ($sourceLabel)",
        expanded = DashboardUiStateHelper.KEY_OPEN_TANK in expandedSections,
        onToggle = { onToggleSection(DashboardUiStateHelper.KEY_OPEN_TANK) },
    ) {
        MetricPairRow("MAF Burn", "${"%.2f".format(ot.obdCalMafGallons)} gal", "Est. MPG", ot.obdMpg?.let { "%.1f".format(it) } ?: "--")
        MetricPairRow("Samples", "${ot.obdSampleCount}", "Last Odo", history.lastOdometer?.let { "%.1f mi".format(it) } ?: "--")
    }

    history.recentRefuels.forEach { r ->
        val key = "refuel_${r.refuelTimestamp}"
        val dateStr = r.refuelTimestamp.take(10)
        DashboardAccordionCard(
            title = "$dateStr · ${r.station}",
            summary = "${r.manualTripMiles?.let { "%.1f".format(it) } ?: "--"} vs ${"%.1f".format(r.obdMiles)} mi",
            expanded = key in expandedSections,
            onToggle = { onToggleSection(key) },
        ) {
            MetricPairRow(
                "Manual",
                "${r.manualTripMiles?.let { "%.1f mi".format(it) } ?: "--"} · ${"%.3f".format(r.manualGallons)} gal",
                "Manual MPG",
                r.manualMpg?.let { "%.1f".format(it) } ?: "--",
            )
            MetricPairRow(
                "OBD2 (${r.coverageStatus})",
                "${"%.1f".format(r.obdMiles)} mi · ${"%.3f".format(r.obdCalMafGallons)} gal",
                "OBD2 MPG",
                r.obdMpg?.let { "%.1f".format(it) } ?: "--",
            )
            MetricPairRow(
                "Gal Error",
                r.gallonsErrorPct?.let { "%+.2f%%".format(it) } ?: "--",
                "Implied Cal",
                r.impliedCalibrationFactor?.let { "%.4f".format(it) } ?: "--",
            )
        }
    }
}

@Composable
private fun DashboardAccordionCard(
    title: String,
    summary: String,
    expanded: Boolean,
    onToggle: () -> Unit,
    containerColor: Color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f),
    content: @Composable ColumnScope.() -> Unit,
) {
    Card(
        modifier = Modifier.fillMaxWidth(),
        colors = CardDefaults.cardColors(containerColor = containerColor),
    ) {
        Column(modifier = Modifier.fillMaxWidth()) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clickable(onClick = onToggle)
                    .padding(horizontal = 14.dp, vertical = 12.dp),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    title,
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                Row(
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    if (summary.isNotBlank()) {
                        Text(
                            summary,
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.primary,
                            fontWeight = FontWeight.SemiBold,
                        )
                    }
                    Icon(
                        imageVector = if (expanded) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                        contentDescription = if (expanded) "Collapse $title" else "Expand $title",
                    )
                }
            }
            AnimatedVisibility(visible = expanded) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(start = 14.dp, end = 14.dp, bottom = 12.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                    content = content,
                )
            }
        }
    }
}

@Composable
private fun MetricPairRow(
    leftLabel: String,
    leftValue: String,
    rightLabel: String,
    rightValue: String,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(leftLabel, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            Text(leftValue, style = MaterialTheme.typography.bodySmall, fontWeight = FontWeight.SemiBold)
        }
        Column(modifier = Modifier.weight(1f)) {
            Text(rightLabel, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            Text(rightValue, style = MaterialTheme.typography.bodySmall, fontWeight = FontWeight.SemiBold)
        }
    }
}
