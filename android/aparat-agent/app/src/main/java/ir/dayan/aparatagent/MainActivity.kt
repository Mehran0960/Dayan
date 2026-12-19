package ir.dayan.aparatagent

import android.app.Activity
import android.content.ComponentName
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.provider.Settings
import android.view.Gravity
import android.view.ViewGroup
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.core.content.FileProvider
import java.io.File

class MainActivity : Activity() {
    private lateinit var reportView: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(32, 32, 32, 32)
        }

        root.addView(TextView(this).apply {
            text = "آماده‌سازی اتوماسیون شورت آپارات دایان"
            textSize = 21f
            gravity = Gravity.CENTER
        }, matchWidth())

        root.addView(TextView(this).apply {
            text = "این نسخه فقط ابزار تشخیصی است و هنوز چیزی منتشر نمی‌کند. متن فیلدهای ویرایش‌پذیر/رمز، شماره‌ها و URLها حذف می‌شوند؛ برچسب‌های قابل‌مشاهدهٔ صفحه ممکن است در گزارش بمانند. گزارش فقط روی همین گوشی ذخیره می‌شود و بدون اقدام دستی شما ارسال نخواهد شد."
            textSize = 15f
            setPadding(0, 24, 0, 24)
        }, matchWidth())

        addAction(root, "۱) فعال‌کردن دسترسی تشخیصی") {
            startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
        }
        addAction(root, "۲) بازکردن اپ رسمی آپارات") {
            val launch = packageManager.getLaunchIntentForPackage(APARAT_PACKAGE)
            if (launch != null) startActivity(launch)
            else Toast.makeText(this, "اپ آپارات نصب نیست؛ نسخه رسمی را نصب کنید.", Toast.LENGTH_LONG).show()
        }
        addAction(root, "۳) نمایش آخرین گزارش محلی") {
            reportView.text = getSharedPreferences(PREFS, MODE_PRIVATE)
                .getString(KEY_REPORT, "هنوز صفحه‌ای از آپارات ثبت نشده است.")
        }
        addAction(root, "۴) اشتراک‌گذاری گزارش با خودتان") {
            shareReport()
        }

        reportView = TextView(this).apply {
            text = "گزارش تشخیصی هنوز ثبت نشده است."
            textSize = 12f
            setPadding(0, 24, 0, 0)
            setTextIsSelectable(true)
        }
        val scroll = ScrollView(this).apply { addView(reportView) }
        root.addView(scroll, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f
        ))

        setContentView(root)
    }

    override fun onResume() {
        super.onResume()
        if (::reportView.isInitialized) {
            val enabled = isProbeEnabled()
            reportView.text = if (enabled) {
                getSharedPreferences(PREFS, MODE_PRIVATE)
                    .getString(KEY_REPORT, "دسترسی فعال است. اپ آپارات را باز کنید و وارد صفحه موردنظر انتشار شورت شوید.")
            } else {
                "دسترسی تشخیصی هنوز فعال نشده است."
            }
        }
    }

    private fun addAction(parent: LinearLayout, title: String, action: () -> Unit) {
        parent.addView(Button(this).apply {
            text = title
            setOnClickListener { action() }
        }, matchWidth())
    }

    private fun matchWidth() = LinearLayout.LayoutParams(
        ViewGroup.LayoutParams.MATCH_PARENT,
        ViewGroup.LayoutParams.WRAP_CONTENT
    ).apply { bottomMargin = 12 }

    private fun isProbeEnabled(): Boolean {
        val expected = ComponentName(this, AparatUiProbeService::class.java).flattenToString()
        val enabled = Settings.Secure.getString(
            contentResolver,
            Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES
        ) ?: return false
        return enabled.split(':').any { it.equals(expected, ignoreCase = true) }
    }

    private fun shareReport() {
        val report = getSharedPreferences(PREFS, MODE_PRIVATE)
            .getString(KEY_REPORT, null)
        if (report.isNullOrBlank()) {
            Toast.makeText(this, "هنوز گزارشی ثبت نشده است.", Toast.LENGTH_LONG).show()
            return
        }
        val file = File(cacheDir, "aparat-ui-diagnostic.txt")
        file.writeText(report, Charsets.UTF_8)
        val uri: Uri = FileProvider.getUriForFile(this, "${packageName}.fileprovider", file)
        val send = Intent(Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(Intent.EXTRA_STREAM, uri)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        startActivity(Intent.createChooser(send, "ارسال گزارش تشخیصی"))
    }

    companion object {
        const val APARAT_PACKAGE = "com.aparat"
        const val PREFS = "aparat_probe"
        const val KEY_REPORT = "latest_report"
    }
}
