package com.mazdafuel.advisor.core

import java.io.ByteArrayOutputStream
import java.util.zip.GZIPOutputStream
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json

object SyncBatchBuilder {
    private val json = Json {
        encodeDefaults = true
        ignoreUnknownKeys = true
    }

    fun encodeGzip(
        samples: List<CompanionSampleDto>,
        notifications: List<NotificationEventDto>,
        offerCaptures: List<OfferCaptureDto> = emptyList(),
    ): ByteArray {
        val raw = json.encodeToString(
            CompanionBatchPayload(
                samples = samples,
                notifications = notifications,
                offerCaptures = offerCaptures,
            )
        )
        return gzipString(raw)
    }

    fun encodeTelemetryBatchGzip(readings: List<TelemetryReadingDto>): ByteArray {
        val raw = json.encodeToString(TelemetryBatchPayload(readings = readings))
        return gzipString(raw)
    }

    fun encodeTelemetryJson(reading: TelemetryReadingDto): String =
        json.encodeToString(reading)

    fun encodeRefuelJson(request: RefuelEntryRequestDto): String =
        json.encodeToString(request)

    private fun gzipString(raw: String): ByteArray {
        val baos = ByteArrayOutputStream()
        GZIPOutputStream(baos).use { gz ->
            gz.write(raw.toByteArray(Charsets.UTF_8))
        }
        return baos.toByteArray()
    }
}
