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
    ): ByteArray {
        val raw = json.encodeToString(
            CompanionBatchPayload(samples = samples, notifications = notifications)
        )
        val baos = ByteArrayOutputStream()
        GZIPOutputStream(baos).use { gz ->
            gz.write(raw.toByteArray(Charsets.UTF_8))
        }
        return baos.toByteArray()
    }
}
