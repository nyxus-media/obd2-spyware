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
import com.mazdafuel.advisor.core.PendingSyncStore
import com.mazdafuel.advisor.core.TripCategory
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.combine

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

@Database(
    entities = [PendingSampleEntity::class, PendingNotificationEntity::class],
    version = 1,
    exportSchema = false,
)
abstract class AppDatabase : RoomDatabase() {
    abstract fun sampleDao(): PendingSampleDao
    abstract fun notificationDao(): PendingNotificationDao

    companion object {
        @Volatile
        private var INSTANCE: AppDatabase? = null

        fun getInstance(context: Context): AppDatabase =
            INSTANCE ?: synchronized(this) {
                INSTANCE ?: Room.databaseBuilder(
                    context.applicationContext,
                    AppDatabase::class.java,
                    "mazda_fuel_advisor.db",
                ).build().also { INSTANCE = it }
            }
    }
}

class RoomPendingSyncStore(private val db: AppDatabase) : PendingSyncStore {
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

    override suspend fun deleteSamplesByIds(ids: List<Long>) {
        if (ids.isNotEmpty()) db.sampleDao().deleteByIds(ids)
    }

    override suspend fun deleteNotificationsByIds(ids: List<Long>) {
        if (ids.isNotEmpty()) db.notificationDao().deleteByIds(ids)
    }

    override suspend fun countPending(): Int =
        db.sampleDao().count() + db.notificationDao().count()

    fun observePendingCount(): Flow<Int> =
        combine(db.sampleDao().observeCount(), db.notificationDao().observeCount()) { s, n -> s + n }
}
