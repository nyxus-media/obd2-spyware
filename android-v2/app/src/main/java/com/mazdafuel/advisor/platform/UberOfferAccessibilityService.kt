package com.mazdafuel.advisor.platform

import android.accessibilityservice.AccessibilityService
import android.os.Build
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityWindowInfo
import com.mazdafuel.advisor.core.OfferCaptureDto
import com.mazdafuel.advisor.core.OfferTextParser
import java.time.Instant
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject

/**
 * Strictly read-only AccessibilityService that captures Uber Driver offer UI trees
 * (including overlay windows via TYPE_WINDOWS_CHANGED) for offline parser verification.
 * Never invokes clicks or gestures.
 */
class UberOfferAccessibilityService : AccessibilityService() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val recentSignatures = LinkedHashMap<String, Long>()

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        event ?: return
        val settings = AppSettingsStore(applicationContext)
        if (!settings.passiveOfferCaptureEnabled) return

        val eventType = event.eventType
        val eventPkg = event.packageName?.toString()
        if (eventType != AccessibilityEvent.TYPE_WINDOWS_CHANGED && eventPkg != UBER_DRIVER_PACKAGE) {
            return
        }

        val (snapshots, seenDisplays) = collectWindowSnapshots(fallbackPkg = eventPkg)
        if (snapshots.isEmpty()) return

        val nowMs = System.currentTimeMillis()
        val store = RoomPendingSyncStore(AppDatabase.getInstance(applicationContext))

        val countsByDisplay = snapshots.groupingBy { it.displayId }.eachCount()
        val minLayerByDisplay = snapshots.groupBy { it.displayId }
            .mapValues { (_, list) -> list.minOf { it.windowLayer } }

        for (snap in snapshots) {
            val uberWinCount = countsByDisplay[snap.displayId] ?: 1
            val minLayer = minLayerByDisplay[snap.displayId] ?: snap.windowLayer
            val isOverlayWindow = snap.windowType != AccessibilityWindowInfo.TYPE_APPLICATION ||
                (uberWinCount > 1 && snap.windowLayer > minLayer)

            if (isOverlayWindow) {
                if (snap.texts.isEmpty() && snap.nodeIds.isEmpty()) continue
            } else {
                if (snap.texts.isEmpty() || !OfferTextParser.looksLikeOffer(snap.texts)) {
                    continue
                }
            }

            val signature = "${snap.packageName}|${snap.displayId}|${snap.windowType}|${snap.windowLayer}|${snap.texts.joinToString("|")}"
            val lastSeen = recentSignatures[signature]
            if (lastSeen != null && (nowMs - lastSeen) < DEDUP_WINDOW_MS) {
                continue
            }
            recentSignatures[signature] = nowMs
            if (recentSignatures.size > MAX_SIGNATURE_CACHE) {
                val iter = recentSignatures.entries.iterator()
                while (recentSignatures.size > MAX_SIGNATURE_CACHE && iter.hasNext()) {
                    iter.next()
                    iter.remove()
                }
            }

            val extrasJson = JSONObject().apply {
                if (seenDisplays.isNotEmpty()) {
                    put("displays", JSONArray(seenDisplays.toList()))
                }
                put("winType", snap.windowType)
                put("winLayer", snap.windowLayer)
                snap.windowTitle?.let { put("winTitle", it) }
                put("uberWinCount", uberWinCount)
                put("eventType", eventType)
            }.toString()

            val parsed = OfferTextParser.parse(snap.texts)
            val dto = OfferCaptureDto(
                timestamp = Instant.ofEpochMilli(nowMs).toString(),
                source = "accessibility_node",
                packageName = snap.packageName,
                displayId = snap.displayId,
                rawTextNodes = snap.texts.take(MAX_NODES),
                rawNodeIds = snap.nodeIds.take(MAX_NODES),
                extrasJson = extrasJson,
                parsedPayoutUsd = parsed.payoutUsd,
                parsedOfferMiles = parsed.offerMiles,
                parsedEstMinutes = parsed.estMinutes,
                parsedDropoffHint = parsed.dropoffHint,
            )
            scope.launch {
                store.enqueueOfferCapture(dto)
                SyncWorker.enqueueWhenConnected(
                    applicationContext,
                    settings.wifiOnlyBatchSync,
                )
            }
        }
    }

    override fun onInterrupt() {}

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    private data class WindowSnapshot(
        val packageName: String,
        val displayId: Int,
        val windowType: Int,
        val windowLayer: Int,
        val windowTitle: String?,
        val texts: List<String>,
        val nodeIds: List<String>,
    )

    private fun extractWindowTitle(win: AccessibilityWindowInfo): String? =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            win.title?.toString()?.trim()?.takeIf { it.isNotEmpty() }?.take(80)
        } else {
            null
        }

    private fun collectWindowSnapshots(fallbackPkg: String?): Pair<List<WindowSnapshot>, Set<Int>> {
        val out = mutableListOf<WindowSnapshot>()
        val seenDisplays = LinkedHashSet<Int>()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val perDisplay = windowsOnAllDisplays
            for (i in 0 until perDisplay.size()) {
                val displayId = perDisplay.keyAt(i)
                seenDisplays.add(displayId)
                val winList = perDisplay.valueAt(i) ?: continue
                for (win in winList) {
                    val root = win.root ?: continue
                    val pkg = root.packageName?.toString() ?: continue
                    if (pkg == UBER_DRIVER_PACKAGE) {
                        val texts = LinkedHashSet<String>()
                        val ids = LinkedHashSet<String>()
                        traverseNode(root, texts, ids)
                        out.add(
                            WindowSnapshot(
                                packageName = pkg,
                                displayId = displayId,
                                windowType = win.type,
                                windowLayer = win.layer,
                                windowTitle = extractWindowTitle(win),
                                texts = texts.toList(),
                                nodeIds = ids.toList(),
                            ),
                        )
                    }
                }
            }
        } else {
            seenDisplays.add(0)
            for (win in windows) {
                val root = win.root ?: continue
                val pkg = root.packageName?.toString() ?: continue
                if (pkg == UBER_DRIVER_PACKAGE) {
                    val texts = LinkedHashSet<String>()
                    val ids = LinkedHashSet<String>()
                    traverseNode(root, texts, ids)
                    out.add(
                        WindowSnapshot(
                            packageName = pkg,
                            displayId = 0,
                            windowType = win.type,
                            windowLayer = win.layer,
                            windowTitle = extractWindowTitle(win),
                            texts = texts.toList(),
                            nodeIds = ids.toList(),
                        ),
                    )
                }
            }
        }

        if (out.isEmpty()) {
            val root = rootInActiveWindow
            val pkg = root?.packageName?.toString() ?: fallbackPkg
            if (root != null && pkg == UBER_DRIVER_PACKAGE) {
                val texts = LinkedHashSet<String>()
                val ids = LinkedHashSet<String>()
                traverseNode(root, texts, ids)
                out.add(
                    WindowSnapshot(
                        packageName = pkg,
                        displayId = 0,
                        windowType = AccessibilityWindowInfo.TYPE_APPLICATION,
                        windowLayer = 0,
                        windowTitle = null,
                        texts = texts.toList(),
                        nodeIds = ids.toList(),
                    ),
                )
            }
        }
        return out to seenDisplays
    }

    private fun traverseNode(
        node: AccessibilityNodeInfo?,
        texts: LinkedHashSet<String>,
        ids: LinkedHashSet<String>,
        depth: Int = 0,
    ) {
        if (node == null || depth > 35 || texts.size >= MAX_NODES) return
        val txt = node.text?.toString()?.trim()
        if (!txt.isNullOrEmpty()) {
            texts.add(txt.take(200))
        }
        val desc = node.contentDescription?.toString()?.trim()
        if (!desc.isNullOrEmpty()) {
            texts.add(desc.take(200))
        }
        val viewId = node.viewIdResourceName?.trim()
        if (!viewId.isNullOrEmpty()) {
            ids.add(viewId.take(120))
        }
        for (i in 0 until node.childCount) {
            traverseNode(node.getChild(i), texts, ids, depth + 1)
        }
    }

    companion object {
        private const val UBER_DRIVER_PACKAGE = "com.ubercab.driver"
        private const val DEDUP_WINDOW_MS = 2500L
        private const val MAX_SIGNATURE_CACHE = 32
        private const val MAX_NODES = 150
    }
}
