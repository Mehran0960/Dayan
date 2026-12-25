package ir.dayan.aparatagent

import android.accessibilityservice.AccessibilityService
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

class AparatUiProbeService : AccessibilityService() {
    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event?.packageName?.toString() != MainActivity.APARAT_PACKAGE) return
        val root = rootInActiveWindow ?: return
        if (root.packageName?.toString() != MainActivity.APARAT_PACKAGE) return

        val lines = mutableListOf<String>()
        lines += "Dayan Aparat UI diagnostic"
        lines += "Captured: ${SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssZ", Locale.US).format(Date())}"
        lines += "Package: ${root.packageName}"
        lines += "Note: editable fields and password values are intentionally excluded."
        lines += ""

        collectNodes(root, lines, 0)
        val report = lines.take(110).joinToString("\n").take(18_000)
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
        if (output.size >= 100 || depth > 16) return

        val className = node.className?.toString().orEmpty()
        val isSensitiveInput = node.isEditable || node.isPassword ||
            className.contains("EditText", ignoreCase = true) ||
            className.contains("TextInput", ignoreCase = true)
        val text = if (isSensitiveInput) "" else redact(node.text?.toString().orEmpty())
        val description = if (isSensitiveInput) "" else redact(node.contentDescription?.toString().orEmpty())
        val id = node.viewIdResourceName.orEmpty()

        if (className.isNotBlank() || id.isNotBlank() || text.isNotBlank() || description.isNotBlank()) {
            output += buildString {
                append("  ".repeat(depth.coerceAtMost(8)))
                append("class=").append(className.take(100))
                if (id.isNotBlank()) append(" | id=").append(id.take(120))
                append(" | clickable=").append(node.isClickable)
                if (description.isNotBlank()) append(" | desc=").append(description.take(120))
                if (text.isNotBlank()) append(" | text=").append(text.take(160))
                if (isSensitiveInput) append(" | input=[omitted]")
            }
        }

        for (index in 0 until node.childCount) {
            if (output.size >= 100) break
            node.getChild(index)?.let { child ->
                collectNodes(child, output, depth + 1)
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
}
