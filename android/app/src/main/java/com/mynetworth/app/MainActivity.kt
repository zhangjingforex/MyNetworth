package com.mynetworth.app

import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Message
import android.provider.Settings
import android.util.Base64
import android.util.TypedValue
import android.view.Gravity
import android.view.HapticFeedbackConstants
import android.view.View
import android.view.ViewGroup
import android.webkit.JavascriptInterface
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.FileProvider
import androidx.core.content.pm.PackageInfoCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import org.json.JSONObject
import java.io.File
import java.util.Locale
import java.util.concurrent.Executors

class MainActivity : AppCompatActivity() {

    private data class PendingSave(
        val filename: String,
        val mimeType: String,
        val content: String,
        val isBase64: Boolean
    )

    private lateinit var webView: WebView
    private lateinit var loadingOverlay: LinearLayout
    private lateinit var loadingStatus: TextView
    private lateinit var loadingSpinner: ProgressBar
    private lateinit var retryButton: Button

    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private var pendingSave: PendingSave? = null
    private var pendingResumeSource: String? = null
    private var pendingInstallApkPath: String? = null
    private var pageLoaded = false
    private val ioExecutor = Executors.newSingleThreadExecutor()

    private val installPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) {
        val granted = canInstallPackagesInternal()
        val pendingPath = pendingInstallApkPath
        pendingInstallApkPath = null
        if (granted && !pendingPath.isNullOrBlank()) {
            triggerApkInstallerUi(pendingPath)
        }
        if (pageLoaded) {
            webView.evaluateJavascript(
                "window.__mnwOnInstallPermissionResult && window.__mnwOnInstallPermissionResult(${if (granted) "true" else "false"});",
                null
            )
        }
    }

    private val openFileLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        val cb = filePathCallback
        filePathCallback = null
        if (cb == null) return@registerForActivityResult
        if (result.resultCode != Activity.RESULT_OK || result.data == null) {
            cb.onReceiveValue(null)
            return@registerForActivityResult
        }
        val data = result.data!!
        val uris = mutableListOf<Uri>()
        data.clipData?.let { clip ->
            for (i in 0 until clip.itemCount) {
                clip.getItemAt(i)?.uri?.let { uris.add(it) }
            }
        }
        if (uris.isEmpty()) {
            data.data?.let { uris.add(it) }
        }
        cb.onReceiveValue(if (uris.isEmpty()) null else uris.toTypedArray())
    }

    private val createFileLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        val item = pendingSave
        pendingSave = null
        val uri = result.data?.data
        if (item == null || result.resultCode != Activity.RESULT_OK || uri == null) return@registerForActivityResult
        ioExecutor.execute {
            val ok = try {
                val bytes = if (item.isBase64) {
                    Base64.decode(item.content, Base64.DEFAULT)
                } else {
                    item.content.toByteArray(Charsets.UTF_8)
                }
                contentResolver.openOutputStream(uri)?.use { out ->
                    out.write(bytes)
                    out.flush()
                }
                true
            } catch (_: Exception) {
                false
            }
            runOnUiThread {
                val msg = if (ok) "Saved ${item.filename}" else "Could not save ${item.filename}"
                Toast.makeText(this, msg, Toast.LENGTH_SHORT).show()
            }
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)

        extractOAuthSource(intent)?.let { pendingResumeSource = it }

        val root = FrameLayout(this).apply {
            layoutParams = ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT
            )
        }
        ViewCompat.setOnApplyWindowInsetsListener(root) { v, insets ->
            val bars = insets.getInsets(
                WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.ime()
            )
            v.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            insets
        }

        webView = WebView(this).apply {
            layoutParams = FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT
            )
            overScrollMode = WebView.OVER_SCROLL_NEVER
            settings.apply {
                javaScriptEnabled = true
                domStorageEnabled = true
                databaseEnabled = true
                allowFileAccess = false
                allowContentAccess = true
                mediaPlaybackRequiresUserGesture = false
                mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
                setSupportZoom(false)
                builtInZoomControls = false
                displayZoomControls = false
                useWideViewPort = true
                loadWithOverviewMode = false
                setSupportMultipleWindows(true)
                userAgentString = userAgentString.replace("; wv)", ")")
            }
            addJavascriptInterface(AndroidJsBridge(), "MyNetWorthAndroid")

            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(
                    view: WebView,
                    request: WebResourceRequest
                ): Boolean {
                    val uri = request.url
                    val host = uri.host.orEmpty()
                    if (host == "127.0.0.1" || host == "localhost") {
                        return false
                    }
                    if (uri.scheme == "http" || uri.scheme == "https") {
                        openExternalUri(uri)
                        return true
                    }
                    return false
                }

                override fun onPageFinished(view: WebView, url: String) {
                    super.onPageFinished(view, url)
                    pageLoaded = true
                    loadingOverlay.visibility = View.GONE
                    val src = pendingResumeSource
                    if (src != null) {
                        pendingResumeSource = null
                        dispatchResumeToJs(src)
                    }
                }
            }

            webChromeClient = object : WebChromeClient() {
                override fun onShowFileChooser(
                    webView: WebView,
                    filePathCallback: ValueCallback<Array<Uri>>,
                    fileChooserParams: FileChooserParams
                ): Boolean {
                    this@MainActivity.filePathCallback?.onReceiveValue(null)
                    this@MainActivity.filePathCallback = filePathCallback
                    val allowMultiple =
                        fileChooserParams.mode == FileChooserParams.MODE_OPEN_MULTIPLE
                    val pickIntent = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                        addCategory(Intent.CATEGORY_OPENABLE)
                        type = "*/*"
                        putExtra(Intent.EXTRA_ALLOW_MULTIPLE, allowMultiple)
                        putExtra(
                            Intent.EXTRA_MIME_TYPES,
                            arrayOf(
                                "text/csv",
                                "text/comma-separated-values",
                                "application/json",
                                "application/pdf",
                                "text/plain",
                                "*/*"
                            )
                        )
                    }
                    return try {
                        openFileLauncher.launch(pickIntent)
                        true
                    } catch (_: Exception) {
                        this@MainActivity.filePathCallback = null
                        false
                    }
                }

                override fun onCreateWindow(
                    view: WebView,
                    isDialog: Boolean,
                    isUserGesture: Boolean,
                    resultMsg: Message?
                ): Boolean {
                    val extra = view.hitTestResult.extra
                    if (!extra.isNullOrBlank()) {
                        openExternalUri(Uri.parse(extra))
                    }
                    return false
                }
            }
        }

        loadingOverlay = buildLoadingOverlay()
        root.addView(webView)
        root.addView(loadingOverlay)
        setContentView(root)

        startEngineAndLoad()

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (!pageLoaded) {
                    finish()
                    return
                }
                webView.evaluateJavascript(
                    "(function(){ return (typeof window.__mnwHandleBack === 'function' && window.__mnwHandleBack()) ? '1' : '0'; })()"
                ) { raw ->
                    val handled = raw != null && raw.contains("1")
                    if (!handled) {
                        finish()
                    }
                }
            }
        })
    }

    private fun buildLoadingOverlay(): LinearLayout {
        val isNight = (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) ==
            Configuration.UI_MODE_NIGHT_YES
        val bgColor = if (isNight) Color.parseColor("#14171C") else Color.parseColor("#FFFFFF")
        val titleColor = if (isNight) Color.parseColor("#E6EAF0") else Color.parseColor("#0F172A")
        val subColor = if (isNight) Color.parseColor("#9AA3B0") else Color.parseColor("#64748B")

        val dp = { v: Int ->
            TypedValue.applyDimension(
                TypedValue.COMPLEX_UNIT_DIP,
                v.toFloat(),
                resources.displayMetrics
            ).toInt()
        }

        loadingSpinner = ProgressBar(this).apply {
            isIndeterminate = true
        }
        val titleView = TextView(this).apply {
            text = getString(R.string.app_name)
            textSize = 20f
            setTextColor(titleColor)
            setPadding(0, dp(14), 0, dp(6))
        }
        loadingStatus = TextView(this).apply {
            text = "Starting standalone engine…"
            textSize = 13.5f
            gravity = Gravity.CENTER
            setTextColor(subColor)
            setPadding(dp(24), 0, dp(24), dp(14))
        }
        retryButton = Button(this).apply {
            text = "Retry"
            visibility = View.GONE
            setOnClickListener { startEngineAndLoad() }
        }

        return LinearLayout(this).apply {
            layoutParams = FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT
            )
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundColor(bgColor)
            addView(loadingSpinner)
            addView(titleView)
            addView(loadingStatus)
            addView(retryButton)
        }
    }

    private fun startEngineAndLoad() {
        val existingUrl = EmbeddedServerManager.currentUrl()
        if (existingUrl != null) {
            webView.loadUrl(existingUrl)
            return
        }
        loadingOverlay.visibility = View.VISIBLE
        loadingSpinner.visibility = View.VISIBLE
        retryButton.visibility = View.GONE
        loadingStatus.text = "Starting standalone engine…"

        ioExecutor.execute {
            try {
                val url = EmbeddedServerManager.ensureStarted(applicationContext)
                runOnUiThread {
                    if (!isDestroyed && !isFinishing) {
                        webView.loadUrl(url)
                    }
                }
            } catch (err: Exception) {
                val msg = err.message?.takeIf { it.isNotBlank() } ?: err.javaClass.simpleName
                runOnUiThread {
                    if (!isDestroyed && !isFinishing) {
                        loadingSpinner.visibility = View.GONE
                        loadingStatus.text = "Could not start on-device engine: $msg"
                        retryButton.visibility = View.VISIBLE
                    }
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        val src = extractOAuthSource(intent) ?: "resume"
        if (pageLoaded) {
            dispatchResumeToJs(src)
        } else {
            pendingResumeSource = src
        }
    }

    override fun onResume() {
        super.onResume()
        webView.onResume()
        if (pageLoaded) {
            dispatchResumeToJs("resume")
        }
    }

    override fun onPause() {
        webView.onPause()
        super.onPause()
    }

    override fun onDestroy() {
        filePathCallback?.onReceiveValue(null)
        filePathCallback = null
        ioExecutor.shutdown()
        webView.destroy()
        super.onDestroy()
    }

    private fun extractOAuthSource(intent: Intent?): String? {
        val data = intent?.data ?: return null
        if (data.scheme == "mynetworth") {
            if (data.getQueryParameter("snaptrade") == "connected") {
                return "snaptrade"
            }
            if (data.getQueryParameter("gdrive") == "connected") {
                return "gdrive"
            }
        }
        return null
    }

    private fun dispatchResumeToJs(source: String) {
        val js = "window.__mnwOnResume && window.__mnwOnResume(${JSONObject.quote(source)});"
        webView.evaluateJavascript(js, null)
    }

    private fun openExternalUri(uri: Uri) {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, uri))
        } catch (_: Exception) {
        }
    }

    private fun canInstallPackagesInternal(): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            packageManager.canRequestPackageInstalls()
        } else {
            true
        }
    }

    private fun resolveVerifiedUpdateApk(apkPath: String): File? {
        return try {
            val updatesDir = File(File(filesDir, "mynetworth_data"), "updates").canonicalFile
            val candidate = File(apkPath).canonicalFile
            if (!candidate.path.startsWith(updatesDir.path + File.separator)) return null
            if (!candidate.isFile || !candidate.name.endsWith(".apk", ignoreCase = true)) return null
            candidate
        } catch (_: Exception) {
            null
        }
    }

    private fun triggerApkInstallerUi(apkPath: String): Boolean {
        val apkFile = resolveVerifiedUpdateApk(apkPath) ?: return false
        return try {
            val contentUri = FileProvider.getUriForFile(
                this,
                "${packageName}.fileprovider",
                apkFile
            )
            val intent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(contentUri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            startActivity(intent)
            true
        } catch (err: Exception) {
            Toast.makeText(
                this,
                "Could not open Android package installer: ${err.message ?: err.javaClass.simpleName}",
                Toast.LENGTH_LONG
            ).show()
            false
        }
    }

    private fun applySystemBarAppearance(theme: String) {
        val nightMode = (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) ==
            Configuration.UI_MODE_NIGHT_YES
        val useDark = when (theme.lowercase(Locale.US)) {
            "dark" -> true
            "light" -> false
            else -> nightMode
        }
        val controller = WindowInsetsControllerCompat(window, window.decorView)
        controller.isAppearanceLightStatusBars = !useDark
        controller.isAppearanceLightNavigationBars = !useDark
    }

    inner class AndroidJsBridge {

        @JavascriptInterface
        fun saveFile(filename: String, mimeType: String, content: String, isBase64: Boolean) {
            val safeName = filename.ifBlank { "mynetworth_vault.json" }
            val safeMime = mimeType.ifBlank { "application/json" }
            runOnUiThread {
                pendingSave = PendingSave(safeName, safeMime, content, isBase64)
                val intent = Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    type = safeMime
                    putExtra(Intent.EXTRA_TITLE, safeName)
                }
                try {
                    createFileLauncher.launch(intent)
                } catch (_: Exception) {
                    pendingSave = null
                    Toast.makeText(this@MainActivity, "Could not open file saver", Toast.LENGTH_SHORT).show()
                }
            }
        }

        @JavascriptInterface
        fun vibrateTick() {
            runOnUiThread {
                webView.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP)
            }
        }

        @JavascriptInterface
        fun setSystemBarTheme(theme: String) {
            runOnUiThread { applySystemBarAppearance(theme) }
        }

        @JavascriptInterface
        fun getAppVersion(): String {
            return try {
                val pkgInfo = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    packageManager.getPackageInfo(
                        packageName,
                        PackageManager.PackageInfoFlags.of(0)
                    )
                } else {
                    @Suppress("DEPRECATION")
                    packageManager.getPackageInfo(packageName, 0)
                }
                pkgInfo.versionName ?: "1.0.0"
            } catch (_: Exception) {
                "1.0.0"
            }
        }

        @JavascriptInterface
        fun getAppVersionCode(): Long {
            return try {
                val pkgInfo = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    packageManager.getPackageInfo(
                        packageName,
                        PackageManager.PackageInfoFlags.of(0)
                    )
                } else {
                    @Suppress("DEPRECATION")
                    packageManager.getPackageInfo(packageName, 0)
                }
                PackageInfoCompat.getLongVersionCode(pkgInfo)
            } catch (_: Exception) {
                1L
            }
        }

        @JavascriptInterface
        fun canInstallPackages(): Boolean = canInstallPackagesInternal()

        @JavascriptInterface
        fun openInstallPermissionSettings() {
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
            runOnUiThread {
                try {
                    val intent = Intent(
                        Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:$packageName")
                    )
                    installPermissionLauncher.launch(intent)
                } catch (_: Exception) {
                    Toast.makeText(
                        this@MainActivity,
                        "Enable 'Install unknown apps' for MyNetWorth in Android Settings",
                        Toast.LENGTH_LONG
                    ).show()
                }
            }
        }

        @JavascriptInterface
        fun installApk(apkPath: String): String {
            val apkFile = resolveVerifiedUpdateApk(apkPath)
                ?: return JSONObject()
                    .put("ok", false)
                    .put("error", "Invalid or missing APK file in app updates folder.")
                    .toString()

            if (!canInstallPackagesInternal() && Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                pendingInstallApkPath = apkFile.absolutePath
                runOnUiThread {
                    try {
                        val intent = Intent(
                            Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                            Uri.parse("package:$packageName")
                        )
                        installPermissionLauncher.launch(intent)
                    } catch (_: Exception) {
                        pendingInstallApkPath = null
                        Toast.makeText(
                            this@MainActivity,
                            "Please allow 'Install unknown apps' for MyNetWorth in Android Settings.",
                            Toast.LENGTH_LONG
                        ).show()
                    }
                }
                return JSONObject()
                    .put("ok", true)
                    .put("status", "permission_required")
                    .toString()
            }

            runOnUiThread { triggerApkInstallerUi(apkFile.absolutePath) }
            return JSONObject()
                .put("ok", true)
                .put("status", "installing")
                .toString()
        }
    }
}
