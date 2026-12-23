package com.mynetworth.app

import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Message
import android.util.Base64
import android.view.HapticFeedbackConstants
import android.view.ViewGroup
import android.webkit.JavascriptInterface
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.webkit.WebViewAssetLoader
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.util.Locale
import java.util.concurrent.Executors
import java.util.zip.GZIPInputStream

class MainActivity : AppCompatActivity() {

    companion object {
        private const val ASSET_HOST = "appassets.androidplatform.net"
        private const val START_URL = "https://$ASSET_HOST/assets/networth_dashboard.html"
        private const val VAULT_FILENAME = "mynetworth_vault.json"
        private const val FED_FILENAME = "fed_benchmarks.json"
    }

    private data class PendingSave(
        val filename: String,
        val mimeType: String,
        val content: String,
        val isBase64: Boolean
    )

    private lateinit var webView: WebView
    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private var pendingSave: PendingSave? = null
    private var pageLoaded = false
    private val ioExecutor = Executors.newSingleThreadExecutor()
    private val vaultFileLock = Any()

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

        val assetLoader = WebViewAssetLoader.Builder()
            .addPathHandler("/assets/", WebViewAssetLoader.AssetsPathHandler(this))
            .build()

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
                mixedContentMode = WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE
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
                override fun shouldInterceptRequest(
                    view: WebView,
                    request: WebResourceRequest
                ): WebResourceResponse? {
                    return assetLoader.shouldInterceptRequest(request.url)
                }

                override fun shouldOverrideUrlLoading(
                    view: WebView,
                    request: WebResourceRequest
                ): Boolean {
                    val uri = request.url
                    if (uri.host == ASSET_HOST) {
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

        root.addView(webView)
        setContentView(root)
        webView.loadUrl(START_URL)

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

    override fun onResume() {
        super.onResume()
        webView.onResume()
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

    private fun openExternalUri(uri: Uri) {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, uri))
        } catch (_: Exception) {
        }
    }

    private fun writeFileAtomic(filename: String, content: String): Boolean {
        synchronized(vaultFileLock) {
            val target = File(filesDir, filename)
            val tmp = File(filesDir, "$filename.tmp")
            return try {
                tmp.writeText(content, Charsets.UTF_8)
                if (!tmp.renameTo(target)) {
                    tmp.copyTo(target, overwrite = true)
                    tmp.delete()
                }
                true
            } catch (_: Exception) {
                try { tmp.delete() } catch (_: Exception) {}
                false
            }
        }
    }

    private fun readFileText(filename: String): String {
        synchronized(vaultFileLock) {
            val target = File(filesDir, filename)
            if (!target.isFile) return ""
            return try {
                target.readText(Charsets.UTF_8)
            } catch (_: Exception) {
                ""
            }
        }
    }

    private fun isPrivateOrLocalHost(rawHost: String): Boolean {
        val host = rawHost.trim().trim('[', ']').lowercase(Locale.US)
        if (host.isEmpty()) return false
        if (host == "localhost" || host == "::1" || host.endsWith(".local") ||
            host.endsWith(".lan") || host.endsWith(".home") || host.endsWith(".ts.net")
        ) {
            return true
        }
        if (host.startsWith("fc") || host.startsWith("fd")) return true
        val parts = host.split(".")
        if (parts.size == 4) {
            val octets = parts.map { it.toIntOrNull() }
            if (octets.all { it != null && it in 0..255 }) {
                val a = octets[0]!!
                val b = octets[1]!!
                if (a == 127 || a == 10) return true
                if (a == 192 && b == 168) return true
                if (a == 172 && b in 16..31) return true
                if (a == 100 && b in 64..127) return true
            }
        }
        return false
    }

    private fun httpGetUtf8(urlStr: String, connectMs: Int, readMs: Int): String {
        val conn = (URL(urlStr).openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = connectMs
            readTimeout = readMs
            instanceFollowRedirects = true
            setRequestProperty("Accept", "application/json")
            setRequestProperty("Accept-Encoding", "gzip")
        }
        try {
            val code = conn.responseCode
            val rawStream = if (code in 200..299) conn.inputStream else conn.errorStream
            if (code !in 200..299) {
                throw IllegalStateException("HTTP $code from server")
            }
            if (rawStream == null) {
                throw IllegalStateException("Empty response from server")
            }
            val encoding = conn.contentEncoding.orEmpty().lowercase(Locale.US)
            val stream = if (encoding.contains("gzip")) {
                GZIPInputStream(BufferedInputStream(rawStream))
            } else {
                BufferedInputStream(rawStream)
            }
            return stream.bufferedReader(Charsets.UTF_8).use { it.readText() }
        } finally {
            conn.disconnect()
        }
    }

    private fun dispatchServerVaultCallback(ok: Boolean, detail: String) {
        val js = "window.__mnwOnServerVault && window.__mnwOnServerVault(" +
            "${if (ok) "true" else "false"}, ${JSONObject.quote(detail)});"
        runOnUiThread {
            if (pageLoaded) {
                webView.evaluateJavascript(js, null)
            }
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
        fun loadVault(): String {
            return readFileText(VAULT_FILENAME)
        }

        @JavascriptInterface
        fun saveVault(json: String): Boolean {
            if (json.isBlank()) return false
            ioExecutor.execute {
                writeFileAtomic(VAULT_FILENAME, json)
            }
            return true
        }

        @JavascriptInterface
        fun loadFedBenchmarks(): String {
            return readFileText(FED_FILENAME)
        }

        @JavascriptInterface
        fun fetchServerVault(serverUrl: String) {
            val trimmed = serverUrl.trim().trimEnd('/')
            ioExecutor.execute {
                try {
                    val parsed = URL(trimmed)
                    val proto = parsed.protocol.lowercase(Locale.US)
                    if (proto != "http" && proto != "https") {
                        throw IllegalArgumentException("URL must start with http:// or https://")
                    }
                    if (proto == "http" && !isPrivateOrLocalHost(parsed.host)) {
                        throw SecurityException(
                            "Cleartext http:// is allowed only for private LAN/Wi-Fi or Tailscale hosts; use https:// for public hosts."
                        )
                    }

                    val body = httpGetUtf8("$trimmed/api/vault", 8000, 30000)
                    val root = JSONObject(body)
                    val vaultObj = root.optJSONObject("vault")
                        ?: throw IllegalStateException("Server response did not include a vault payload.")
                    if (!vaultObj.has("accounts")) {
                        throw IllegalStateException("Server vault payload is missing accounts.")
                    }

                    val saved = writeFileAtomic(VAULT_FILENAME, vaultObj.toString())
                    if (!saved) {
                        throw IllegalStateException("Could not write vault to local app storage.")
                    }

                    // Best-effort refresh of Federal Reserve US Net Worth Rank benchmarks
                    try {
                        val fedBody = httpGetUtf8("$trimmed/api/fed/benchmarks", 4000, 8000)
                        val fedRoot = JSONObject(fedBody)
                        val fedObj = fedRoot.optJSONObject("fedBenchmarks")
                        if (fedObj != null) {
                            writeFileAtomic(FED_FILENAME, fedObj.toString())
                        }
                    } catch (_: Exception) {
                        // Optional enhancement; ignore if server is older or offline
                    }

                    val acctCount = vaultObj.optJSONObject("accounts")?.length() ?: 0
                    val posCount = vaultObj.optJSONArray("positions")?.length() ?: 0
                    dispatchServerVaultCallback(
                        true,
                        "Synced $acctCount account(s) & $posCount holding(s) from desktop"
                    )
                } catch (err: Exception) {
                    val msg = err.message?.takeIf { it.isNotBlank() } ?: err.javaClass.simpleName
                    dispatchServerVaultCallback(false, "Could not reach $trimmed: $msg")
                }
            }
        }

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
    }
}
