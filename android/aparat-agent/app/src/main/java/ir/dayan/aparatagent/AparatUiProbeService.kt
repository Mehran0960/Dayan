package ir.dayan.aparatagent

import android.accessibilityservice.AccessibilityService
import android.os.SystemClock
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

class AparatUiProbeService : AccessibilityService() {
    private var lastCaptureAtMs = 0L

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event?.eventType != AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) return
        if (event.packageName?.toString() != MainActivity.APARAT_PACKAGE) return

        val now = SystemClock.elapsedRealtime()
        if (now - lastCaptureAtMs < MIN_CAPTURE_INTERVAL_MS) return

        val root = rootInActiveWindow ?: return
        if (root.packageName?.toString() != MainActivity.APARAT_PACKAGE) return
        lastCaptureAtMs = now

        val lines = mutableListOf<String>()
        lines += "Dayan Aparat UI diagnostic"
        lines += "Captured: ${SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssZ", Locale.US).format(Date())}"
        lines += "Package: ${root.packageName}"
        lines += "Window event: TYPE_WINDOW_STATE_CHANGED"
        lines += "Note: editable fields and password values are intentionally excluded."
        lines += ""

        collectNodes(root, lines, 0)
        val report = lines.take(MAX_REPORT_LINES).joinToString("\n").take(MAX_REPORT_CHARS)
        getSharedPreferences(MainActivity.PREFS, MODE_PRIVATE)
            .edit()
            .putString(MainActivity.KEY_REPORT, report)
            .apply()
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
            collectNodes(child, output, depth + 1)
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
        const val MIN_CAPTURE_INTERVAL_MS = 2_500L
        const val MAX_NODES = 60
        const val MAX_DEPTH = 9
        const val MAX_REPORT_LINES = 70
        const val MAX_REPORT_CHARS = 10_000
    }
}
