package com.mazdafuel.advisor.ui

import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

@Composable
fun SheetWrapperScreen(
    state: MainUiState,
    onSelectTab: (String) -> Unit,
    onRefreshPreview: () -> Unit,
    onSyncSheets: () -> Unit,
) {
    val ctx = LocalContext.current
    val preview = state.sheetPreview

    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    preview?.spreadsheetTitle?.ifBlank { "Google Sheet" } ?: "Google Sheet",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    preview?.activeTab?.let { "Tab: $it" } ?: "Connect to Tailscale server to load sheet",
                    style = MaterialTheme.typography.bodySmall,
                )
            }
            if (!preview?.activeUrl.isNullOrBlank()) {
                Button(
                    onClick = {
                        ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(preview!!.activeUrl)))
                    },
                ) {
                    Text("Open in Sheets")
                }
            }
        }

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            OutlinedButton(
                onClick = onRefreshPreview,
                enabled = !state.isLoading,
                modifier = Modifier.weight(1f),
            ) {
                Text(if (state.isLoading) "Loading..." else "Refresh")
            }
            OutlinedButton(
                onClick = onSyncSheets,
                enabled = !state.isSyncingSheet,
                modifier = Modifier.weight(1f),
            ) {
                Text(if (state.isSyncingSheet) "Syncing..." else "Sync OBD to Sheet")
            }
        }

        val tabs = preview?.availableTabs.orEmpty()
        if (tabs.isNotEmpty()) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                tabs.forEach { tab ->
                    FilterChip(
                        selected = preview?.activeTab == tab.name,
                        onClick = { onSelectTab(tab.name) },
                        label = { Text(tab.name) },
                    )
                }
            }
        }

        when {
            preview == null -> {
                Card(modifier = Modifier.fillMaxWidth()) {
                    Text(
                        "Tap Refresh after connecting to your PC server to view your live Google Sheet tabs.",
                        modifier = Modifier.padding(16.dp),
                        style = MaterialTheme.typography.bodyMedium,
                    )
                }
            }
            !preview.configured -> {
                Card(modifier = Modifier.fillMaxWidth()) {
                    Text(
                        "Google Sheets is not configured in .env on your PC server.",
                        modifier = Modifier.padding(16.dp),
                        style = MaterialTheme.typography.bodyMedium,
                    )
                }
            }
            preview.rows.isEmpty() -> {
                Card(modifier = Modifier.fillMaxWidth()) {
                    Text(
                        "No rows in ${preview.activeTab.ifBlank { "this tab" }} yet. Tap Sync OBD to Sheet.",
                        modifier = Modifier.padding(16.dp),
                        style = MaterialTheme.typography.bodyMedium,
                    )
                }
            }
            else -> {
                val hScroll = rememberScrollState()
                val colCount = preview.rows.maxOfOrNull { it.size } ?: 0
                Card(modifier = Modifier.fillMaxSize()) {
                    LazyColumn(
                        modifier = Modifier
                            .fillMaxSize()
                            .horizontalScroll(hScroll)
                            .padding(8.dp),
                    ) {
                        itemsIndexed(preview.rows) { rowIdx, row ->
                            val isHeader = rowIdx == 0
                            val bg = when {
                                isHeader -> MaterialTheme.colorScheme.primaryContainer
                                rowIdx % 2 == 1 -> MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.4f)
                                else -> MaterialTheme.colorScheme.surface
                            }
                            Row(
                                modifier = Modifier
                                    .background(bg)
                                    .padding(vertical = 6.dp, horizontal = 4.dp),
                            ) {
                                for (c in 0 until colCount) {
                                    val cell = row.getOrNull(c).orEmpty()
                                    Box(
                                        modifier = Modifier
                                            .widthIn(min = 84.dp, max = 180.dp)
                                            .padding(horizontal = 6.dp),
                                    ) {
                                        Text(
                                            text = cell,
                                            style = MaterialTheme.typography.bodySmall,
                                            fontWeight = if (isHeader) FontWeight.Bold else FontWeight.Normal,
                                            maxLines = 2,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
