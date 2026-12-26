package com.mazdafuel.advisor

import android.Manifest
import android.app.Activity
import android.content.Context
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Dashboard
import androidx.compose.material.icons.filled.DirectionsCar
import androidx.compose.material.icons.filled.HealthAndSafety
import androidx.compose.material.icons.filled.LocalGasStation
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.viewmodel.compose.viewModel
import com.mazdafuel.advisor.ui.DashboardScreen
import com.mazdafuel.advisor.ui.HealthSettingsScreen
import com.mazdafuel.advisor.ui.MainViewModel
import com.mazdafuel.advisor.ui.OverviewScreen
import com.mazdafuel.advisor.ui.RefuelScreen

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            MaterialTheme {
                MazdaFuelAdvisorApp()
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun MazdaFuelAdvisorApp(vm: MainViewModel = viewModel()) {
    val ctx = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val state by vm.ui.collectAsState()
    var selectedTab by rememberSaveable { mutableIntStateOf(0) }

    DisposableEffect(lifecycleOwner, vm) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) {
                vm.refreshBannerChannelHealth()
                vm.refreshSettingsFromStore()
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
    }

    LaunchedEffect(vm) {
        vm.toasts.collect { msg ->
            Toast.makeText(ctx, msg, Toast.LENGTH_SHORT).show()
        }
    }

    val permLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { }

    val timelinePicker = rememberLauncherForActivityResult(
        ActivityResultContracts.OpenDocument()
    ) { uri ->
        if (uri != null) vm.uploadTimelineUri(uri)
    }

    val screenWatcherLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { res ->
        val data = res.data
        if (res.resultCode == Activity.RESULT_OK && data != null) {
            vm.startOfferScreenWatcher(res.resultCode, data)
        } else {
            Toast.makeText(ctx, "Screen capture permission cancelled", Toast.LENGTH_SHORT).show()
        }
    }

    LaunchedEffect(Unit) {
        val perms = buildList {
            add(Manifest.permission.ACCESS_FINE_LOCATION)
            add(Manifest.permission.ACCESS_COARSE_LOCATION)
            add(Manifest.permission.ACTIVITY_RECOGNITION)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                add(Manifest.permission.BLUETOOTH_CONNECT)
                add(Manifest.permission.BLUETOOTH_SCAN)
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                add(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
        permLauncher.launch(perms.toTypedArray())
    }

    Scaffold(
        topBar = {
            TopAppBar(title = { Text("obd2 spyware") })
        },
        bottomBar = {
            NavigationBar {
                NavigationBarItem(
                    selected = selectedTab == 0,
                    onClick = { selectedTab = 0 },
                    icon = { Icon(Icons.Default.DirectionsCar, contentDescription = null) },
                    label = { Text("Collect") },
                )
                NavigationBarItem(
                    selected = selectedTab == 1,
                    onClick = {
                        selectedTab = 1
                        vm.loadRefuelSummary()
                    },
                    icon = { Icon(Icons.Default.LocalGasStation, contentDescription = null) },
                    label = { Text("Fill-Up") },
                )
                NavigationBarItem(
                    selected = selectedTab == 2,
                    onClick = {
                        selectedTab = 2
                        vm.loadDashboard()
                    },
                    icon = { Icon(Icons.Default.Dashboard, contentDescription = null) },
                    label = { Text("Dashboard") },
                )
                NavigationBarItem(
                    selected = selectedTab == 3,
                    onClick = { selectedTab = 3 },
                    icon = { Icon(Icons.Default.HealthAndSafety, contentDescription = null) },
                    label = { Text("OBD & Setup") },
                )
            }
        },
    ) { innerPadding ->
        Box(modifier = Modifier.padding(innerPadding)) {
            when (selectedTab) {
                0 -> OverviewScreen(
                    state = state,
                    onToggleShiftMode = vm::setShiftMode,
                    onSelectCategory = vm::setTripCategory,
                    onToggleRecording = vm::toggleRecording,
                    onSyncNow = vm::syncNow,
                    onRefresh = vm::refreshAll,
                    onSyncSheets = vm::syncObdSheets,
                )
                1 -> RefuelScreen(
                    state = state,
                    onUpdateDraft = vm::updateRefuelDraft,
                    onSubmitRefuel = vm::submitRefuel,
                    onRefreshSummary = vm::loadRefuelSummary,
                )
                2 -> DashboardScreen(
                    state = state,
                    onRefresh = { vm.loadDashboard() },
                    onSyncSheets = vm::syncObdSheets,
                )
                3 -> HealthSettingsScreen(
                    state = state,
                    onSaveConfig = vm::updateServerConfig,
                    onPickTimelineJson = { timelinePicker.launch(arrayOf("application/json", "*/*")) },
                    onRefreshObdDevices = { vm.refreshPairedObdDevices(expandList = true) },
                    onToggleObdDeviceList = vm::toggleObdDeviceListExpanded,
                    onSelectObdDevice = vm::selectObdDevice,
                    onProbePids = vm::probeMazda3Pids,
                    onToggleMirrorNtfy = vm::setMirrorNtfyToAndroidAuto,
                    onToggleMirrorNtfyOnlyInCar = vm::setMirrorNtfyOnlyInCar,
                    onToggleOfferScreenWatcher = {
                        if (state.offerScreenWatcherActive) {
                            vm.stopOfferScreenWatcher()
                        } else {
                            val mpm = ctx.getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
                            screenWatcherLauncher.launch(mpm.createScreenCaptureIntent())
                        }
                    },
                    onSendTestAaBanner = vm::sendTestAndroidAutoBanner,
                )
            }
        }
    }
}
