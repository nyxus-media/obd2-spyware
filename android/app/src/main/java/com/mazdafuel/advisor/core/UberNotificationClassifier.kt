package com.mazdafuel.advisor.core

/** Classifies Uber Driver notifications passively without retaining raw customer PII. */
object UberNotificationClassifier {
    private val UBER_PACKAGES = setOf("com.ubercab.driver", "com.ubercab.eats")

    fun classify(
        packageName: String,
        timestampIso: String,
        title: String?,
        text: String?,
    ): NotificationEventDto? {
        if (packageName !in UBER_PACKAGES) return null
        val combined = "${title.orEmpty()} ${text.orEmpty()}".lowercase()
        val kind = when {
            "request" in combined || "offer" in combined || "accept" in combined || "$" in combined -> "offer"
            "pickup" in combined || "pick up" in combined || "order ready" in combined -> "pickup"
            "dropoff" in combined || "drop off" in combined || "leave at door" in combined || "delivered" in combined -> "dropoff"
            else -> "other"
        }
        val cleanSummary = text?.trim()?.take(120)
        return NotificationEventDto(
            timestamp = timestampIso,
            packageName = packageName,
            eventKind = kind,
            title = title?.trim()?.take(80),
            summary = cleanSummary,
        )
    }
}
