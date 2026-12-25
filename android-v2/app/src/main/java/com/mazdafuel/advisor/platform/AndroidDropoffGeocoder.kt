package com.mazdafuel.advisor.platform

import android.content.Context
import android.location.Address
import android.location.Geocoder
import android.os.Build
import com.mazdafuel.advisor.core.DropoffGeocoder
import com.mazdafuel.advisor.core.GeoPoint
import java.util.Locale
import kotlin.coroutines.resume
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

class AndroidDropoffGeocoder(
    private val context: Context,
) : DropoffGeocoder {
    private val cache = object : LinkedHashMap<String, GeoPoint>(MAX_CACHE, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, GeoPoint>?): Boolean =
            size > MAX_CACHE
    }

    override suspend fun geocode(addressHint: String): GeoPoint? {
        val normalized = normalizeQuery(addressHint)
        synchronized(cache) {
            cache[normalized]?.let { return it }
        }
        val point = withTimeoutOrNull(TIMEOUT_MS) {
            withContext(Dispatchers.IO) {
                lookup(normalized)
            }
        }
        if (point != null) {
            synchronized(cache) {
                cache[normalized] = point
            }
        }
        return point
    }

    private fun normalizeQuery(raw: String): String {
        val trimmed = raw.trim()
        return if (", va" in trimmed.lowercase() || "virginia" in trimmed.lowercase()) {
            trimmed
        } else {
            "$trimmed, VA"
        }
    }

    @Suppress("DEPRECATION")
    private suspend fun lookup(query: String): GeoPoint? {
        if (!Geocoder.isPresent()) return null
        val geocoder = Geocoder(context, Locale.US)
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            suspendCancellableCoroutine { cont ->
                runCatching {
                    geocoder.getFromLocationName(
                        query,
                        1,
                        LOWER_LEFT_LAT,
                        LOWER_LEFT_LON,
                        UPPER_RIGHT_LAT,
                        UPPER_RIGHT_LON,
                        object : Geocoder.GeocodeListener {
                            override fun onGeocode(addresses: MutableList<Address>) {
                                val first = addresses.firstOrNull()
                                if (cont.isActive) {
                                    cont.resume(first?.let { GeoPoint(it.latitude, it.longitude) })
                                }
                            }

                            override fun onError(errorMessage: String?) {
                                if (cont.isActive) cont.resume(null)
                            }
                        },
                    )
                }.onFailure {
                    if (cont.isActive) cont.resume(null)
                }
            }
        } else {
            runCatching {
                geocoder.getFromLocationName(
                    query,
                    1,
                    LOWER_LEFT_LAT,
                    LOWER_LEFT_LON,
                    UPPER_RIGHT_LAT,
                    UPPER_RIGHT_LON,
                )?.firstOrNull()?.let { GeoPoint(it.latitude, it.longitude) }
            }.getOrNull()
        }
    }

    companion object {
        private const val MAX_CACHE = 100
        private const val TIMEOUT_MS = 1_500L
        private const val LOWER_LEFT_LAT = 38.00
        private const val LOWER_LEFT_LON = -77.95
        private const val UPPER_RIGHT_LAT = 38.65
        private const val UPPER_RIGHT_LON = -77.15
    }
}
