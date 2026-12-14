package com.mazdafuel.advisor.ui

import android.graphics.Color
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import com.mazdafuel.advisor.core.TripCategory
import com.mazdafuel.advisor.core.TripDetailResponse
import org.osmdroid.config.Configuration
import org.osmdroid.tileprovider.tilesource.TileSourceFactory
import org.osmdroid.util.GeoPoint
import org.osmdroid.views.MapView
import org.osmdroid.views.overlay.Polyline

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun TripsScreen(
    state: MainUiState,
    onSelectFilter: (TripCategory?) -> Unit,
    onOpenTrip: (String) -> Unit,
    onCloseDetail: () -> Unit,
) {
    val detail = state.selectedTripDetail
    if (detail != null) {
        TripDetailView(detail = detail, onBack = onCloseDetail)
        return
    }

    Column(modifier = Modifier.fillMaxSize().padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            FilterChip(
                selected = state.selectedCategoryFilter == null,
                onClick = { onSelectFilter(null) },
                label = { Text("All") },
            )
            TripCategory.entries.forEach { cat ->
                FilterChip(
                    selected = state.selectedCategoryFilter == cat,
                    onClick = { onSelectFilter(cat) },
                    label = { Text(cat.label) },
                )
            }
        }

        val tripList = state.trips?.trips.orEmpty()
        if (tripList.isEmpty()) {
            Text("No trips recorded yet.", style = MaterialTheme.typography.bodyMedium)
        } else {
            LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                items(tripList) { t ->
                    Card(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clickable { onOpenTrip(t.startUtc) },
                    ) {
                        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                                Text(
                                    t.placeLabel ?: t.tripCategory.label,
                                    style = MaterialTheme.typography.titleSmall,
                                    fontWeight = FontWeight.Bold,
                                )
                                Text(
                                    "${"%.1f".format(t.distanceMiles)} mi | ${t.mpg?.let { "%.1f MPG".format(it) } ?: "--"}",
                                    style = MaterialTheme.typography.bodyMedium,
                                )
                            }
                            Text(
                                "${t.startUtc.take(16).replace("T", " ")} | Restarts: ${t.restartCount} | " +
                                    "Climb: ${"%.0f".format(t.climbMeters)} m",
                                style = MaterialTheme.typography.bodySmall,
                            )
                            Text(
                                "Fuel: ${"%.3f".format(t.fuelGallons)} gal " +
                                    "(Moving ${"%.3f".format(t.movingGallons)} | Idle ${"%.3f".format(t.idleGallons)} | Cold ${"%.3f".format(t.coldStartGallons)})",
                                style = MaterialTheme.typography.bodySmall,
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun TripDetailView(detail: TripDetailResponse, onBack: () -> Unit) {
    val trip = detail.trip
    Column(modifier = Modifier.fillMaxSize().padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Button(onClick = onBack) { Text("Back to Trips") }
        Text(trip.placeLabel ?: trip.tripCategory.label, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
        Text(
            "${"%.2f".format(trip.distanceMiles)} mi | ${"%.3f".format(trip.fuelGallons)} gal | " +
                "${trip.mpg?.let { "%.1f MPG".format(it) } ?: "--"}"
        )
        Text(
            "Moving: ${"%.3f".format(trip.movingGallons)} gal | Idle: ${"%.3f".format(trip.idleGallons)} gal | " +
                "Cold start: ${"%.3f".format(trip.coldStartGallons)} gal | Climb: ${"%.1f".format(trip.climbMeters)} m",
            style = MaterialTheme.typography.bodySmall,
        )

        if (detail.routePoints.isNotEmpty()) {
            AndroidView(
                modifier = Modifier.fillMaxWidth().height(320.dp),
                factory = { ctx ->
                    Configuration.getInstance().userAgentValue = "MazdaFuelAdvisor/0.1"
                    MapView(ctx).apply {
                        setTileSource(TileSourceFactory.MAPNIK)
                        setMultiTouchControls(true)
                        val pts = detail.routePoints.map { GeoPoint(it.lat, it.lon) }
                        val line = Polyline().apply {
                            setPoints(pts)
                            outlinePaint.color = Color.BLUE
                            outlinePaint.strokeWidth = 8f
                        }
                        overlays.add(line)
                        controller.setZoom(14.0)
                        controller.setCenter(pts.first())
                    }
                },
            )
        }
    }
}
