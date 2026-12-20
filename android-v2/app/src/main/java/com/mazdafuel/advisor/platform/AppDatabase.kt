package com.mazdafuel.advisor.platform

import android.content.Context
import androidx.room.Dao
import androidx.room.Database
import androidx.room.Entity
import androidx.room.Insert
import androidx.room.PrimaryKey
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase
import com.mazdafuel.advisor.core.CompanionSampleDto
import com.mazdafuel.advisor.core.NotificationEventDto
import com.mazdafuel.advisor.core.OfferCaptureDto
import com.mazdafuel.advisor.core.PendingSyncStore
import com.mazdafuel.advisor.core.RefuelEntryRequestDto
import com.mazdafuel.advisor.core.TelemetryReadingDto
import com.mazdafuel.advisor.core.TripCategory
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.combine
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json

@Entity(tableName = "pending_samples")
data class PendingSampleEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    val timestamp: String,
    val baroHpa: Double?,
    val baroRelAltM: Double?,
    val activityType: String?,
    val activityConfidence: Int?,
    val accelHarshBrakeCount: Int,
    val accelHarshAccelCount: Int,
    val accelRms: Double?,
    val tripCategory: String,
    val shiftModeActive: Boolean,
    val lat: Double?,
    val lon: Double?,
    val speedMph: Double?,
)

@Entity(tableName = "pending_notifications")
data class PendingNotificationEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    val timestamp: String,
    val packageName: String,
    val eventKind: String,
    val title: String?,
    val summary: String?,
)

@Entity(tableName = "pending_telemetry")
data class PendingTelemetryEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    val timestamp: String,
    val fuelPct: Double,
    val lat: Double,
    val lon: Double,
    val bearing: Double?,
    val speedMph: Double,
    val source: String?,
    val rawPid: String?,
    val mafGps: Double?,
    val commandedLambda: Double?,
    val stftPct: Double?,
    val ltftPct: Double?,
    val fuelRateLph: Double?,
    val rpm: Double?,
    val engineLoadPct: Double?,
    val coolantTempC: Double?,
    val intakeAirTempC: Double?,
    val ambientTempC: Double?,
    val throttlePct: Double?,
    val runTimeSec: Int?,
    val distSinceClearKm: Double?,
    val odometerKm: Double?,
    val controlModuleV: Double?,
    val gpsAltitudeM: Double?,
    val gpsAccuracyM: Double?,
)

@Entity(tableName = "pending_refuels")
data class PendingRefuelEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    val timestamp: String?,
    val gallons: Double,
    val pricePerGal: Double,
    val tripMiles: Double?,
    val odometer: Double?,
    val displayedMpg: Double?,
    val cardUsed: String?,
    val station: String?,
    val isFullTank: Boolean,
)

@Entity(tableName = "pending_offer_captures")
data class PendingOfferCaptureEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    val timestamp: String,
    val source: String,
    val packageName: String,
    val displayId: Int,
    val rawTextNodesJson: String,
    val rawNodeIdsJson: String,
    val extrasJson: String?,
    val parsedPayoutUsd: Double?,
    val parsedOfferMiles: Double?,
    val parsedEstMinutes: Int?,
    val parsedDropoffHint: String?,
    val deviceLat: Double?,
    val deviceLon: Double?,
)

@Dao
interface PendingSampleDao {
    @Insert
    suspend fun insert(entity: PendingSampleEntity): Long

    @Query("SELECT * FROM pending_samples ORDER BY id ASC LIMIT :limit")
    suspend fun listOldest(limit: Int): List<PendingSampleEntity>

    @Query("DELETE FROM pending_samples WHERE id IN (:ids)")
    suspend fun deleteByIds(ids: List<Long>)

    @Query("SELECT COUNT(*) FROM pending_samples")
    suspend fun count(): Int

    @Query("SELECT COUNT(*) FROM pending_samples")
    fun observeCount(): Flow<Int>
}

@Dao
interface PendingNotificationDao {
    @Insert
    suspend fun insert(entity: PendingNotificationEntity): Long

    @Query("SELECT * FROM pending_notifications ORDER BY id ASC LIMIT :limit")
    suspend fun listOldest(limit: Int): List<PendingNotificationEntity>

    @Query("DELETE FROM pending_notifications WHERE id IN (:ids)")
    suspend fun deleteByIds(ids: List<Long>)

    @Query("SELECT COUNT(*) FROM pending_notifications")
    suspend fun count(): Int

    @Query("SELECT COUNT(*) FROM pending_notifications")
    fun observeCount(): Flow<Int>
}

@Dao
interface PendingTelemetryDao {
    @Insert
    suspend fun insert(entity: PendingTelemetryEntity): Long

    @Query("SELECT * FROM pending_telemetry ORDER BY id ASC LIMIT :limit")
    suspend fun listOldest(limit: Int): List<PendingTelemetryEntity>

    @Query("DELETE FROM pending_telemetry WHERE id IN (:ids)")
    suspend fun deleteByIds(ids: List<Long>)

    @Query("SELECT COUNT(*) FROM pending_telemetry")
    suspend fun count(): Int

    @Query("SELECT COUNT(*) FROM pending_telemetry")
    fun observeCount(): Flow<Int>
}

@Dao
interface PendingRefuelDao {
    @Insert
    suspend fun insert(entity: PendingRefuelEntity): Long

    @Query("SELECT * FROM pending_refuels ORDER BY id ASC LIMIT :limit")
    suspend fun listOldest(limit: Int): List<PendingRefuelEntity>

    @Query("DELETE FROM pending_refuels WHERE id IN (:ids)")
    suspend fun deleteByIds(ids: List<Long>)

    @Query("SELECT COUNT(*) FROM pending_refuels")
    suspend fun count(): Int

    @Query("SELECT COUNT(*) FROM pending_refuels")
    fun observeCount(): Flow<Int>
}

@Dao
interface PendingOfferCaptureDao {
    @Insert
    suspend fun insert(entity: PendingOfferCaptureEntity): Long

    @Query("SELECT * FROM pending_offer_captures ORDER BY id ASC LIMIT :limit")
    suspend fun listOldest(limit: Int): List<PendingOfferCaptureEntity>

    @Query("DELETE FROM pending_offer_captures WHERE id IN (:ids)")
    suspend fun deleteByIds(ids: List<Long>)

    @Query("SELECT COUNT(*) FROM pending_offer_captures")
    suspend fun count(): Int

    @Query("SELECT COUNT(*) FROM pending_offer_captures")
    fun observeCount(): Flow<Int>
}

@Database(
    entities = [
        PendingSampleEntity::class,
        PendingNotificationEntity::class,
        PendingTelemetryEntity::class,
        PendingRefuelEntity::class,
        PendingOfferCaptureEntity::class,
    ],
    version = 4,
    exportSchema = false,
)
abstract class AppDatabase : RoomDatabase() {
    abstract fun sampleDao(): PendingSampleDao
    abstract fun notificationDao(): PendingNotificationDao
    abstract fun telemetryDao(): PendingTelemetryDao
    abstract fun refuelDao(): PendingRefuelDao
    abstract fun offerCaptureDao(): PendingOfferCaptureDao

    companion object {
        @Volatile
        private var INSTANCE: AppDatabase? = null

        fun getInstance(context: Context): AppDatabase =
            INSTANCE ?: synchronized(this) {
                INSTANCE ?: Room.databaseBuilder(
                    context.applicationContext,
                    AppDatabase::class.java,
                    "obd2_spyware.db",
                ).fallbackToDestructiveMigration().build().also { INSTANCE = it }
            }
    }
}

class RoomPendingSyncStore(private val db: AppDatabase) : PendingSyncStore {
    private val json = Json { ignoreUnknownKeys = true }

    suspend fun enqueueSample(sample: CompanionSampleDto) {
        db.sampleDao().insert(
            PendingSampleEntity(
                timestamp = sample.timestamp,
                baroHpa = sample.baroHpa,
                baroRelAltM = sample.baroRelAltM,
                activityType = sample.activityType,
                activityConfidence = sample.activityConfidence,
                accelHarshBrakeCount = sample.accelHarshBrakeCount,
                accelHarshAccelCount = sample.accelHarshAccelCount,
                accelRms = sample.accelRms,
                tripCategory = sample.tripCategory.name,
                shiftModeActive = sample.shiftModeActive,
                lat = sample.lat,
                lon = sample.lon,
                speedMph = sample.speedMph,
            )
        )
    }

    suspend fun enqueueNotification(event: NotificationEventDto) {
        db.notificationDao().insert(
            PendingNotificationEntity(
                timestamp = event.timestamp,
                packageName = event.packageName,
                eventKind = event.eventKind,
                title = event.title,
                summary = event.summary,
            )
        )
    }

    suspend fun enqueueTelemetry(r: TelemetryReadingDto) {
        db.telemetryDao().insert(
            PendingTelemetryEntity(
                timestamp = r.timestamp,
                fuelPct = r.fuelPct,
                lat = r.lat,
                lon = r.lon,
                bearing = r.bearing,
                speedMph = r.speedMph,
                source = r.source,
                rawPid = r.rawPid,
                mafGps = r.mafGps,
                commandedLambda = r.commandedLambda,
                stftPct = r.stftPct,
                ltftPct = r.ltftPct,
                fuelRateLph = r.fuelRateLph,
                rpm = r.rpm,
                engineLoadPct = r.engineLoadPct,
                coolantTempC = r.coolantTempC,
                intakeAirTempC = r.intakeAirTempC,
                ambientTempC = r.ambientTempC,
                throttlePct = r.throttlePct,
                runTimeSec = r.runTimeSec,
                distSinceClearKm = r.distSinceClearKm,
                odometerKm = r.odometerKm,
                controlModuleV = r.controlModuleV,
                gpsAltitudeM = r.gpsAltitudeM,
                gpsAccuracyM = r.gpsAccuracyM,
            )
        )
    }

    suspend fun enqueueRefuel(r: RefuelEntryRequestDto) {
        db.refuelDao().insert(
            PendingRefuelEntity(
                timestamp = r.timestamp,
                gallons = r.gallons,
                pricePerGal = r.pricePerGal,
                tripMiles = r.tripMiles,
                odometer = r.odometer,
                displayedMpg = r.displayedMpg,
                cardUsed = r.cardUsed,
                station = r.station,
                isFullTank = r.isFullTank,
            )
        )
    }

    suspend fun enqueueOfferCapture(cap: OfferCaptureDto) {
        db.offerCaptureDao().insert(
            PendingOfferCaptureEntity(
                timestamp = cap.timestamp,
                source = cap.source,
                packageName = cap.packageName,
                displayId = cap.displayId,
                rawTextNodesJson = json.encodeToString(cap.rawTextNodes),
                rawNodeIdsJson = json.encodeToString(cap.rawNodeIds),
                extrasJson = cap.extrasJson,
                parsedPayoutUsd = cap.parsedPayoutUsd,
                parsedOfferMiles = cap.parsedOfferMiles,
                parsedEstMinutes = cap.parsedEstMinutes,
                parsedDropoffHint = cap.parsedDropoffHint,
                deviceLat = cap.deviceLat,
                deviceLon = cap.deviceLon,
            )
        )
    }

    override suspend fun getPendingSamples(limit: Int): List<Pair<Long, CompanionSampleDto>> =
        db.sampleDao().listOldest(limit).map { row ->
            val cat = runCatching { TripCategory.valueOf(row.tripCategory) }
                .getOrDefault(TripCategory.PERSONAL_ERRAND)
            row.id to CompanionSampleDto(
                timestamp = row.timestamp,
                baroHpa = row.baroHpa,
                baroRelAltM = row.baroRelAltM,
                activityType = row.activityType,
                activityConfidence = row.activityConfidence,
                accelHarshBrakeCount = row.accelHarshBrakeCount,
                accelHarshAccelCount = row.accelHarshAccelCount,
                accelRms = row.accelRms,
                tripCategory = cat,
                shiftModeActive = row.shiftModeActive,
                lat = row.lat,
                lon = row.lon,
                speedMph = row.speedMph,
            )
        }

    override suspend fun getPendingNotifications(limit: Int): List<Pair<Long, NotificationEventDto>> =
        db.notificationDao().listOldest(limit).map { row ->
            row.id to NotificationEventDto(
                timestamp = row.timestamp,
                packageName = row.packageName,
                eventKind = row.eventKind,
                title = row.title,
                summary = row.summary,
            )
        }

    override suspend fun getPendingOfferCaptures(limit: Int): List<Pair<Long, OfferCaptureDto>> =
        db.offerCaptureDao().listOldest(limit).map { row ->
            val nodes = runCatching { json.decodeFromString<List<String>>(row.rawTextNodesJson) }
                .getOrDefault(emptyList())
            val ids = runCatching { json.decodeFromString<List<String>>(row.rawNodeIdsJson) }
                .getOrDefault(emptyList())
            row.id to OfferCaptureDto(
                timestamp = row.timestamp,
                source = row.source,
                packageName = row.packageName,
                displayId = row.displayId,
                rawTextNodes = nodes,
                rawNodeIds = ids,
                extrasJson = row.extrasJson,
                parsedPayoutUsd = row.parsedPayoutUsd,
                parsedOfferMiles = row.parsedOfferMiles,
                parsedEstMinutes = row.parsedEstMinutes,
                parsedDropoffHint = row.parsedDropoffHint,
                deviceLat = row.deviceLat,
                deviceLon = row.deviceLon,
            )
        }

    override suspend fun getPendingTelemetry(limit: Int): List<Pair<Long, TelemetryReadingDto>> =
        db.telemetryDao().listOldest(limit).map { row ->
            row.id to TelemetryReadingDto(
                timestamp = row.timestamp,
                fuelPct = row.fuelPct,
                lat = row.lat,
                lon = row.lon,
                bearing = row.bearing,
                speedMph = row.speedMph,
                source = row.source,
                rawPid = row.rawPid,
                mafGps = row.mafGps,
                commandedLambda = row.commandedLambda,
                stftPct = row.stftPct,
                ltftPct = row.ltftPct,
                fuelRateLph = row.fuelRateLph,
                rpm = row.rpm,
                engineLoadPct = row.engineLoadPct,
                coolantTempC = row.coolantTempC,
                intakeAirTempC = row.intakeAirTempC,
                ambientTempC = row.ambientTempC,
                throttlePct = row.throttlePct,
                runTimeSec = row.runTimeSec,
                distSinceClearKm = row.distSinceClearKm,
                odometerKm = row.odometerKm,
                controlModuleV = row.controlModuleV,
                gpsAltitudeM = row.gpsAltitudeM,
                gpsAccuracyM = row.gpsAccuracyM,
            )
        }

    override suspend fun getPendingRefuels(limit: Int): List<Pair<Long, RefuelEntryRequestDto>> =
        db.refuelDao().listOldest(limit).map { row ->
            row.id to RefuelEntryRequestDto(
                timestamp = row.timestamp,
                gallons = row.gallons,
                pricePerGal = row.pricePerGal,
                tripMiles = row.tripMiles,
                odometer = row.odometer,
                displayedMpg = row.displayedMpg,
                cardUsed = row.cardUsed,
                station = row.station,
                isFullTank = row.isFullTank,
            )
        }

    override suspend fun deleteSamplesByIds(ids: List<Long>) {
        if (ids.isNotEmpty()) db.sampleDao().deleteByIds(ids)
    }

    override suspend fun deleteNotificationsByIds(ids: List<Long>) {
        if (ids.isNotEmpty()) db.notificationDao().deleteByIds(ids)
    }

    override suspend fun deleteTelemetryByIds(ids: List<Long>) {
        if (ids.isNotEmpty()) db.telemetryDao().deleteByIds(ids)
    }

    override suspend fun deleteRefuelsByIds(ids: List<Long>) {
        if (ids.isNotEmpty()) db.refuelDao().deleteByIds(ids)
    }

    override suspend fun deleteOfferCapturesByIds(ids: List<Long>) {
        if (ids.isNotEmpty()) db.offerCaptureDao().deleteByIds(ids)
    }

    override suspend fun countPending(): Int =
        db.sampleDao().count() +
            db.notificationDao().count() +
            db.telemetryDao().count() +
            db.refuelDao().count() +
            db.offerCaptureDao().count()

    fun observePendingCount(): Flow<Int> =
        combine(
            db.sampleDao().observeCount(),
            db.notificationDao().observeCount(),
            db.telemetryDao().observeCount(),
            db.refuelDao().observeCount(),
            db.offerCaptureDao().observeCount(),
        ) { s, n, t, r, o -> s + n + t + r + o }
}
