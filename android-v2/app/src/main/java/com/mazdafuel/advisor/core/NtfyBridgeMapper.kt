package com.mazdafuel.advisor.core

data class NtfyNotificationInput(
    val packageName: String,
    val notificationKey: String,
    val channelId: String?,
    val isOngoing: Boolean,
    val flags: Int,
    val title: String?,
    val text: String?,
    val bigText: String?,
    val subText: String?,
    val postTimeMs: Long,
)

data class BridgedAaMessage(
    val notificationId: Int,
    val senderName: String,
    val senderKey: String,
    val messageText: String,
    val timestampMs: Long,
)

object NtfyBridgeMapper {
    const val FLAG_ONGOING_EVENT = 0x00000002
    const val FLAG_FOREGROUND_SERVICE = 0x00000040
    const val FLAG_GROUP_SUMMARY = 0x00000200

    const val NTFY_BASE_NOTIFICATION_ID = 4300
    const val NTFY_NOTIFICATION_SLOTS = 100
    const val DEDUP_WINDOW_MS = 10_000L

    const val MAX_SENDER_CHARS = 60
    const val MAX_BODY_CHARS = 400

    val IGNORED_CHANNELS: Set<String> = setOf("ntfy-subscriber")

    fun isNtfyPackage(packageName: String): Boolean =
        packageName == "io.heckel.ntfy" || packageName.startsWith("io.heckel.ntfy.")

    fun map(input: NtfyNotificationInput): BridgedAaMessage? {
        if (!isNtfyPackage(input.packageName)) return null
        if (input.isOngoing) return null
        val suppressedFlags = FLAG_ONGOING_EVENT or FLAG_FOREGROUND_SERVICE or FLAG_GROUP_SUMMARY
        if ((input.flags and suppressedFlags) != 0) return null
        if (input.channelId?.lowercase() in IGNORED_CHANNELS) return null

        val cleanTitle = input.title?.trim().orEmpty()
        val rawBody = sequenceOf(input.bigText, input.text, input.subText)
            .firstOrNull { !it.isNullOrBlank() }
            .orEmpty()
        val cleanBody = normalizeBody(rawBody)

        if (cleanTitle.isBlank() && cleanBody.isBlank()) return null

        val (senderRaw, bodyRaw) = if (cleanBody.isBlank()) {
            "ntfy" to cleanTitle
        } else {
            cleanTitle.ifBlank { "ntfy" } to cleanBody
        }

        val senderName = truncateWithEllipsis(senderRaw, MAX_SENDER_CHARS)
        val messageText = truncateWithEllipsis(bodyRaw, MAX_BODY_CHARS)
        val notificationId = NTFY_BASE_NOTIFICATION_ID +
            Math.floorMod(input.notificationKey.hashCode(), NTFY_NOTIFICATION_SLOTS)
        val senderKey = "ntfy_${Math.floorMod(senderName.lowercase().hashCode(), 100_000)}"

        return BridgedAaMessage(
            notificationId = notificationId,
            senderName = senderName,
            senderKey = senderKey,
            messageText = messageText,
            timestampMs = input.postTimeMs,
        )
    }

    private fun normalizeBody(raw: String): String =
        raw.lineSequence()
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .joinToString("\n")

    private fun truncateWithEllipsis(value: String, maxChars: Int): String {
        if (value.length <= maxChars) return value
        return value.take((maxChars - 1).coerceAtLeast(1)).trimEnd() + "…"
    }
}

class NtfyBridgeDeduplicator(
    private val windowMs: Long = NtfyBridgeMapper.DEDUP_WINDOW_MS,
) {
    private val recentSignatures = mutableMapOf<String, Long>()

    @Synchronized
    fun shouldForward(message: BridgedAaMessage, nowMs: Long): Boolean {
        val iterator = recentSignatures.entries.iterator()
        while (iterator.hasNext()) {
            val entry = iterator.next()
            if (nowMs - entry.value >= windowMs) {
                iterator.remove()
            }
        }
        val sig = "${message.senderName}|${message.messageText}"
        val lastSeen = recentSignatures[sig]
        if (lastSeen != null && (nowMs - lastSeen) < windowMs) {
            return false
        }
        recentSignatures[sig] = nowMs
        return true
    }
}
