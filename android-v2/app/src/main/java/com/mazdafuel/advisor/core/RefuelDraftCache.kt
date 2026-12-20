package com.mazdafuel.advisor.core

import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json

@Serializable
data class RefuelDraft(
    val selectedCardChip: String = DEFAULT_CARD,
    val customCard: String = "",
    val tripMiles: String = "",
    val displayedMpg: String = "",
    val pricePerGal: String = "",
    val gallons: String = "",
    val selectedStation: String = DEFAULT_STATION,
    val customStation: String = "",
    val isFullTank: Boolean = true,
) {
    val resolvedCardUsed: String
        get() = if (selectedCardChip == OTHER_OPTION) customCard else selectedCardChip

    val resolvedStation: String
        get() = if (selectedStation == OTHER_OPTION) customStation else selectedStation

    companion object {
        const val DEFAULT_CARD = "Citi Costco"
        const val DEFAULT_STATION = "Costco Gas"
        const val OTHER_OPTION = "Other"

        val PRESET_CARDS = listOf("Citi Costco", "AmEx", "Discover", OTHER_OPTION)
        val PRESET_STATIONS = listOf("Costco Gas", "Sheetz", "Wawa", OTHER_OPTION)
    }
}

interface RefuelDraftStorage {
    fun read(): String?
    fun write(value: String)
    fun clear()
}

class RefuelDraftCache(private val storage: RefuelDraftStorage) {
    private val json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = true
    }

    fun load(): RefuelDraft {
        val raw = storage.read()?.takeIf { it.isNotBlank() } ?: return RefuelDraft()
        return runCatching { json.decodeFromString<RefuelDraft>(raw) }
            .getOrDefault(RefuelDraft())
    }

    fun save(draft: RefuelDraft) {
        storage.write(json.encodeToString(draft))
    }

    fun clear(): RefuelDraft {
        storage.clear()
        return RefuelDraft()
    }
}
