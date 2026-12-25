package ir.dayan.aparatagent

import android.accessibilityservice.AccessibilityService
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

class AparatUiProbeService : AccessibilityService() {
    private var lastCaptureAtMs = 0L
    private val captureHandler = Handler(Looper.getMainLooper())

    override fun onServiceConnected() {
        super.onServiceConnected()
        Log.i(TAG, "Sanitized Aparat UI probe connected.")
        // The app may already be foregrounded before Android finishes binding the service.
        // Take two bounded, sanitized snapshots after connection in case no new window event arrives.
        captureHandler.postDelayed({ captureCurrentAparatWindow("service_connected") }, 3_000L)
        captureHandler.postDelayed({ captureCurrentAparatWindow("service_connected_retry") }, 8_000L)
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event == null) return
        if (event.eventType != AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED &&
            event.eventType != AccessibilityEvent.TYPE_WINDOW_CONTENT_CHANGED) return
        if (event.packageName?.toString() != MainActivity.APARAT_PACKAGE) return
        captureCurrentAparatWindow("accessibility_event")
    }

    private fun captureCurrentAparatWindow(trigger: String) {
        val now = SystemClock.elapsedRealtime()
        if (now - lastCaptureAtMs < MIN_CAPTURE_INTERVAL_MS) return

        val root = findAparatRoot() ?: return
        lastCaptureAtMs = now

        val lines = mutableListOf<String>()
        lines += "Dayan Aparat UI diagnostic"
        lines += "Captured: ${SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssZ", Locale.US).format(Date())}"
        lines += "Package: ${root.packageName}"
        lines += "Trigger: $trigger"
        lines += "Note: editable fields and password values are intentionally excluded."
        lines += ""

        try {
            collectNodes(root, lines, 0)
        } finally {
            root.recycle()
        }
        val report = lines.take(MAX_REPORT_LINES).joinToString("\n").take(MAX_REPORT_CHARS)
        val saved = getSharedPreferences(MainActivity.PREFS, MODE_PRIVATE)
            .edit()
            .putString(MainActivity.KEY_REPORT, report)
            .commit()
        Log.i(TAG, if (saved) "Sanitized Aparat UI report saved." else "Sanitized Aparat UI report could not be saved.")
    }

    private fun findAparatRoot(): AccessibilityNodeInfo? {
        // A system ANR dialog can become the active window while the Aparat activity
        // remains visible underneath it. Search all retrievable windows first.
        for (window in windows) {
            val candidate = window.root ?: continue
            if (candidate.packageName?.toString() == MainActivity.APARAT_PACKAGE) {
                return candidate
            }
            candidate.recycle()
        }

        val active = rootInActiveWindow ?: return null
        if (active.packageName?.toString() == MainActivity.APARAT_PACKAGE) {
            return active
        }
        active.recycle()
        return null
    }

    private fun collectNodes(
        node: AccessibilityNodeInfo,
        output: MutableList<String>,
        depth: Int
    ) {
        if (output.size >= MAX_NODES || depth > MAX_DEPTH) return

        val className = node.className?.toString().orEmpty()
        val isSensitiveInput = node.isEditable || node.isPassword ||
            className.contains("EditText", ignoreCase = true) ||
            className.contains("TextInput", ignoreCase = true)
        val text = if (isSensitiveInput) "" else redact(node.text?.toString().orEmpty())
        val description = if (isSensitiveInput) "" else redact(node.contentDescription?.toString().orEmpty())
        val id = node.viewIdResourceName.orEmpty()

        if (className.isNotBlank() || id.isNotBlank() || text.isNotBlank() || description.isNotBlank()) {
            output += buildString {
                append("  ".repeat(depth.coerceAtMost(6)))
                append("class=").append(className.take(80))
                if (id.isNotBlank()) append(" | id=").append(id.take(100))
                append(" | clickable=").append(node.isClickable)
                if (description.isNotBlank()) append(" | desc=").append(description.take(100))
                if (text.isNotBlank()) append(" | text=").append(text.take(120))
                if (isSensitiveInput) append(" | input=[omitted]")
            }
        }

        for (index in 0 until node.childCount) {
            if (output.size >= MAX_NODES) break
            val child = node.getChild(index) ?: continue
            try {
                collectNodes(child, output, depth + 1)
            } finally {
                child.recycle()
            }
        }
    }

    private fun redact(value: String): String {
        val trimmed = value.replace(Regex("\\s+"), " ").trim()
        if (trimmed.isEmpty()) return ""
        if (trimmed.contains('@') || Regex("\\+?\\d[\\d\\s-]{3,}").containsMatchIn(trimmed)) {
            return "[possible contact/code value omitted]"
        }
        if (Regex("https?://\\S+", RegexOption.IGNORE_CASE).containsMatchIn(trimmed)) {
            return "[URL omitted]"
        }
        return trimmed
    }

    override fun onInterrupt() = Unit

    private companion object {
        const val TAG = "DayanAparatUiProbe"
        const val MIN_CAPTURE_INTERVAL_MS = 2_500L
        const val MAX_NODES = 60
        const val MAX_DEPTH = 9
        const val MAX_REPORT_LINES = 70
        const val MAX_REPORT_CHARS = 10_000
    }
}
