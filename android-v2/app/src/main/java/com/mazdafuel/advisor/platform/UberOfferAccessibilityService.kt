package com.mazdafuel.advisor.platform

import android.accessibilityservice.AccessibilityService
import android.os.Build
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import com.mazdafuel.advisor.core.OfferCaptureDto
import com.mazdafuel.advisor.core.OfferTextParser
import java.time.Instant
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

/**
 * Strictly read-only AccessibilityService that captures Uber Driver / Android Auto offer UI trees
 * for offline parser verification in shadow mode. Never invokes clicks or gestures.
 */
class UberOfferAccessibilityService : AccessibilityService() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var lastSignature: String? = null
    private var lastCapturedAtMs: Long = 0L

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        event ?: return
        val settings = AppSettingsStore(applicationContext)
        if (!settings.passiveOfferCaptureEnabled) return

        val eventPkg = event.packageName?.toString() ?: return
        if (eventPkg !in TARGET_PACKAGES) return

        val (snapshots, seenDisplays) = collectWindowSnapshots(fallbackPkg = eventPkg)
        if (snapshots.isEmpty()) return

        val nowMs = System.currentTimeMillis()
        val store = RoomPendingSyncStore(AppDatabase.getInstance(applicationContext))
        val displaysJson = if (seenDisplays.isEmpty()) null else "{\"displays\":[${seenDisplays.joinToString(",")}]}"

        for (snap in snapshots) {
            if (snap.texts.isEmpty()) continue
            val isSecondaryOrGearhead = snap.packageName == GEARHEAD_PACKAGE || snap.displayId != 0
            if (!isSecondaryOrGearhead && !OfferTextParser.looksLikeOffer(snap.texts)) {
                continue
            }

            val signature = "${snap.packageName}|${snap.displayId}|${snap.texts.joinToString("|")}"
            if (signature == lastSignature && (nowMs - lastCapturedAtMs) < DEDUP_WINDOW_MS) {
                continue
            }
            lastSignature = signature
            lastCapturedAtMs = nowMs

            val parsed = OfferTextParser.parse(snap.texts)
            val dto = OfferCaptureDto(
                timestamp = Instant.ofEpochMilli(nowMs).toString(),
                source = "accessibility_node",
                packageName = snap.packageName,
                displayId = snap.displayId,
                rawTextNodes = snap.texts.take(MAX_NODES),
                rawNodeIds = snap.nodeIds.take(MAX_NODES),
                extrasJson = displaysJson,
                parsedPayoutUsd = parsed.payoutUsd,
                parsedOfferMiles = parsed.offerMiles,
                parsedEstMinutes = parsed.estMinutes,
                parsedDropoffHint = parsed.dropoffHint,
            )
            scope.launch {
                store.enqueueOfferCapture(dto)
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
        val texts: List<String>,
        val nodeIds: List<String>,
    )

    private fun collectWindowSnapshots(fallbackPkg: String): Pair<List<WindowSnapshot>, Set<Int>> {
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
                    if (pkg in TARGET_PACKAGES) {
                        val texts = LinkedHashSet<String>()
                        val ids = LinkedHashSet<String>()
                        traverseNode(root, texts, ids)
                        out.add(WindowSnapshot(pkg, displayId, texts.toList(), ids.toList()))
                    }
                }
            }
        } else {
            seenDisplays.add(0)
            for (win in windows) {
                val root = win.root ?: continue
                val pkg = root.packageName?.toString() ?: continue
                if (pkg in TARGET_PACKAGES) {
                    val texts = LinkedHashSet<String>()
                    val ids = LinkedHashSet<String>()
                    traverseNode(root, texts, ids)
                    out.add(WindowSnapshot(pkg, 0, texts.toList(), ids.toList()))
                }
            }
        }

        if (out.isEmpty()) {
            val root = rootInActiveWindow
            val pkg = root?.packageName?.toString() ?: fallbackPkg
            if (root != null && pkg in TARGET_PACKAGES) {
                val texts = LinkedHashSet<String>()
                val ids = LinkedHashSet<String>()
                traverseNode(root, texts, ids)
                out.add(WindowSnapshot(pkg, 0, texts.toList(), ids.toList()))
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
        private const val GEARHEAD_PACKAGE = "com.google.android.projection.gearhead"
        private val TARGET_PACKAGES = setOf(UBER_DRIVER_PACKAGE, GEARHEAD_PACKAGE)
        private const val DEDUP_WINDOW_MS = 2500L
        private const val MAX_NODES = 150
    }
}
