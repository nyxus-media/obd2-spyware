package com.mazdafuel.advisor.platform

import com.mazdafuel.advisor.core.ApiTransport
import com.mazdafuel.advisor.core.BatchAck
import com.mazdafuel.advisor.core.DashboardResponse
import com.mazdafuel.advisor.core.EfficiencyResponse
import com.mazdafuel.advisor.core.HealthResponse
import com.mazdafuel.advisor.core.OfferEvalRequestDto
import com.mazdafuel.advisor.core.OfferEvalResult
import com.mazdafuel.advisor.core.OverviewResponse
import com.mazdafuel.advisor.core.RefuelEntryRequestDto
import com.mazdafuel.advisor.core.RefuelEntryResponseDto
import com.mazdafuel.advisor.core.RefuelSummaryResponseDto
import com.mazdafuel.advisor.core.RemoteOfferEvaluator
import com.mazdafuel.advisor.core.SheetPreviewResponse
import com.mazdafuel.advisor.core.SheetSyncResponse
import com.mazdafuel.advisor.core.SyncBatchBuilder
import com.mazdafuel.advisor.core.TelemetryBatchAck
import com.mazdafuel.advisor.core.TelemetryReadingDto
import com.mazdafuel.advisor.core.TimelineImportResponse
import com.mazdafuel.advisor.core.TripDetailResponse
import com.mazdafuel.advisor.core.TripsResponse
import java.io.InputStream
import java.net.URLEncoder
import java.util.concurrent.TimeUnit
import java.util.zip.GZIPOutputStream
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import okhttp3.MediaType
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okio.BufferedSink

class OkHttpApiTransport(
    private val settings: AppSettingsStore,
) : ApiTransport, RemoteOfferEvaluator {
    private val client = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(20, TimeUnit.SECONDS)
        .writeTimeout(20, TimeUnit.SECONDS)
        .build()

    private val offerEvalClient = client.newBuilder()
        .connectTimeout(1500, TimeUnit.MILLISECONDS)
        .readTimeout(1500, TimeUnit.MILLISECONDS)
        .writeTimeout(1500, TimeUnit.MILLISECONDS)
        .build()

    private val json = Json { ignoreUnknownKeys = true }
    private val jsonMedia = "application/json; charset=utf-8".toMediaType()

    private fun baseUrl(): String = settings.serverBaseUrl.trim().trimEnd('/')

    private fun requestBuilder(path: String): Request.Builder =
        Request.Builder()
            .url("${baseUrl()}$path")
            .header("X-API-Key", settings.apiKey)

    private suspend inline fun <reified T> getJson(path: String): Result<T> =
        withContext(Dispatchers.IO) {
            runCatching {
                client.newCall(requestBuilder(path).get().build()).execute().use { resp ->
                    if (!resp.isSuccessful) {
                        throw IllegalStateException("HTTP ${resp.code}: ${resp.message}")
                    }
                    val body = resp.body?.string() ?: throw IllegalStateException("Empty body")
                    json.decodeFromString<T>(body)
                }
            }
        }

    override suspend fun postCompanionBatchGzip(gzippedJson: ByteArray): Result<BatchAck> =
        withContext(Dispatchers.IO) {
            runCatching {
                val req = requestBuilder("/api/v1/companion/batch")
                    .header("Content-Encoding", "gzip")
                    .post(gzippedJson.toRequestBody(jsonMedia))
                    .build()
                client.newCall(req).execute().use { resp ->
                    if (!resp.isSuccessful) {
                        throw IllegalStateException("HTTP ${resp.code}: ${resp.message}")
                    }
                    val body = resp.body?.string() ?: "{}"
                    json.decodeFromString<BatchAck>(body)
                }
            }
        }

    override suspend fun postTelemetryBatchGzip(gzippedJson: ByteArray): Result<TelemetryBatchAck> =
        withContext(Dispatchers.IO) {
            runCatching {
                val req = requestBuilder("/api/v1/telemetry/batch")
                    .header("Content-Encoding", "gzip")
                    .post(gzippedJson.toRequestBody(jsonMedia))
                    .build()
                client.newCall(req).execute().use { resp ->
                    if (!resp.isSuccessful) {
                        throw IllegalStateException("HTTP ${resp.code}: ${resp.message}")
                    }
                    val body = resp.body?.string() ?: "{}"
                    json.decodeFromString<TelemetryBatchAck>(body)
                }
            }
        }

    override suspend fun postLiveTelemetry(reading: TelemetryReadingDto): Result<Unit> =
        withContext(Dispatchers.IO) {
            runCatching {
                val req = requestBuilder("/telemetry")
                    .post(SyncBatchBuilder.encodeTelemetryJson(reading).toRequestBody(jsonMedia))
                    .build()
                client.newCall(req).execute().use { resp ->
                    if (!resp.isSuccessful) {
                        throw IllegalStateException("HTTP ${resp.code}: ${resp.message}")
                    }
                }
            }
        }

    override suspend fun postTimelineJson(rawJson: String): Result<TimelineImportResponse> =
        withContext(Dispatchers.IO) {
            runCatching {
                val req = requestBuilder("/api/v1/timeline/import")
                    .post(rawJson.toRequestBody(jsonMedia))
                    .build()
                client.newCall(req).execute().use { resp ->
                    if (!resp.isSuccessful) {
                        throw IllegalStateException("HTTP ${resp.code}: ${resp.message}")
                    }
                    val body = resp.body?.string() ?: "{}"
                    json.decodeFromString<TimelineImportResponse>(body)
                }
            }
        }

    override suspend fun postTimelineStreamGzip(
        openStream: () -> InputStream,
    ): Result<TimelineImportResponse> =
        withContext(Dispatchers.IO) {
            runCatching {
                val longClient = client.newBuilder()
                    .writeTimeout(120, TimeUnit.SECONDS)
                    .readTimeout(120, TimeUnit.SECONDS)
                    .build()
                val streamingBody = object : RequestBody() {
                    override fun contentType(): MediaType = jsonMedia

                    override fun writeTo(sink: BufferedSink) {
                        val buffer = ByteArray(65536)
                        val gz = GZIPOutputStream(sink.outputStream())
                        openStream().use { input ->
                            while (true) {
                                val read = input.read(buffer)
                                if (read <= 0) break
                                gz.write(buffer, 0, read)
                            }
                        }
                        gz.finish()
                        gz.flush()
                    }
                }
                val req = requestBuilder("/api/v1/timeline/import")
                    .header("Content-Encoding", "gzip")
                    .post(streamingBody)
                    .build()
                longClient.newCall(req).execute().use { resp ->
                    if (!resp.isSuccessful) {
                        throw IllegalStateException("HTTP ${resp.code}: ${resp.message}")
                    }
                    val body = resp.body?.string() ?: "{}"
                    json.decodeFromString<TimelineImportResponse>(body)
                }
            }
        }

    override suspend fun getOverview(): Result<OverviewResponse> =
        getJson("/api/v1/overview")

    override suspend fun getTrips(days: Int, category: String?): Result<TripsResponse> {
        val catParam = if (!category.isNullOrBlank()) {
            "&category=${URLEncoder.encode(category, "UTF-8")}"
        } else {
            ""
        }
        return getJson("/api/v1/trips?days=$days$catParam")
    }

    override suspend fun getTripDetail(startUtc: String): Result<TripDetailResponse> {
        val encoded = URLEncoder.encode(startUtc, "UTF-8")
        return getJson("/api/v1/trips/detail?start_utc=$encoded")
    }

    override suspend fun getEfficiency(days: Int): Result<EfficiencyResponse> =
        getJson("/api/v1/efficiency?days=$days")

    override suspend fun getHealth(days: Int): Result<HealthResponse> =
        getJson("/api/v1/health?days=$days")

    override suspend fun getSheetPreview(
        tab: String?,
        maxRows: Int,
    ): Result<SheetPreviewResponse> {
        val tabParam = if (!tab.isNullOrBlank()) {
            "&tab=${URLEncoder.encode(tab, "UTF-8")}"
        } else {
            ""
        }
        return getJson("/api/v1/sheets/preview?max_rows=$maxRows$tabParam")
    }

    override suspend fun syncSheets(days: Int): Result<SheetSyncResponse> =
        withContext(Dispatchers.IO) {
            runCatching {
                val req = requestBuilder("/api/v1/sheets/sync?days=$days")
                    .post("{}".toRequestBody(jsonMedia))
                    .build()
                client.newCall(req).execute().use { resp ->
                    if (!resp.isSuccessful) {
                        throw IllegalStateException("HTTP ${resp.code}: ${resp.message}")
                    }
                    val body = resp.body?.string() ?: "{}"
                    json.decodeFromString<SheetSyncResponse>(body)
                }
            }
        }

    override suspend fun postRefuel(request: RefuelEntryRequestDto): Result<RefuelEntryResponseDto> =
        withContext(Dispatchers.IO) {
            runCatching {
                val req = requestBuilder("/api/v1/refuels")
                    .post(SyncBatchBuilder.encodeRefuelJson(request).toRequestBody(jsonMedia))
                    .build()
                client.newCall(req).execute().use { resp ->
                    if (!resp.isSuccessful) {
                        throw IllegalStateException("HTTP ${resp.code}: ${resp.message}")
                    }
                    val body = resp.body?.string() ?: "{}"
                    json.decodeFromString<RefuelEntryResponseDto>(body)
                }
            }
        }

    override suspend fun getRefuelSummary(): Result<RefuelSummaryResponseDto> =
        getJson("/api/v1/refuels/summary")

    override suspend fun getDashboard(days: Int): Result<DashboardResponse> =
        getJson("/api/v1/dashboard?days=$days")

    override suspend fun evaluate(request: OfferEvalRequestDto): OfferEvalResult? =
        withContext(Dispatchers.IO) {
            val base = baseUrl()
            val key = settings.apiKey.trim()
            if (base.isEmpty() || key.isEmpty()) return@withContext null

            val payload = json.encodeToString(request)
            val req = Request.Builder()
                .url("$base/api/v1/offers/evaluate")
                .header("X-API-Key", key)
                .post(payload.toRequestBody(jsonMedia))
                .build()

            runCatching {
                offerEvalClient.newCall(req).execute().use { resp ->
                    if (!resp.isSuccessful) return@use null
                    val body = resp.body?.string() ?: return@use null
                    json.decodeFromString<OfferEvalResult>(body)
                }
            }.getOrNull()
        }
}
