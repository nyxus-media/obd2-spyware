package com.mazdafuel.advisor.platform

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.mazdafuel.advisor.core.SyncRepository

class SyncWorker(
    appContext: Context,
    params: WorkerParameters,
) : CoroutineWorker(appContext, params) {

    override suspend fun doWork(): Result {
        val settings = AppSettingsStore(applicationContext)
        val store = RoomPendingSyncStore(AppDatabase.getInstance(applicationContext))
        val transport = OkHttpApiTransport(settings)
        val repo = SyncRepository(store, transport)
        val onWifi = isOnWifi(applicationContext)
        val flush = repo.flushPending(
            isOnWifi = onWifi,
            wifiOnlyEnabled = settings.wifiOnlyBatchSync,
        )
        return if (flush.hadError || flush.deferredForWifi) Result.retry() else Result.success()
    }

    companion object {
        fun enqueueNow(context: Context) {
            val req = OneTimeWorkRequestBuilder<SyncWorker>().build()
            WorkManager.getInstance(context.applicationContext)
                .enqueueUniqueWork("mazda_fuel_sync", ExistingWorkPolicy.REPLACE, req)
        }

        fun enqueueWhenConnected(context: Context, wifiOnly: Boolean) {
            val constraints = Constraints.Builder()
                .setRequiredNetworkType(
                    if (wifiOnly) NetworkType.UNMETERED else NetworkType.CONNECTED
                )
                .build()
            val req = OneTimeWorkRequestBuilder<SyncWorker>()
                .setConstraints(constraints)
                .build()
            WorkManager.getInstance(context.applicationContext)
                .enqueueUniqueWork("mazda_fuel_auto_sync", ExistingWorkPolicy.KEEP, req)
        }

        fun isOnWifi(context: Context): Boolean {
            val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
            val network = cm.activeNetwork ?: return false
            val caps = cm.getNetworkCapabilities(network) ?: return false
            return caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
        }
    }
}
