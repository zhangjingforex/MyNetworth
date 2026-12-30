package com.mynetworth.app

import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.content.pm.PackageInfoCompat
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File

/**
 * Process-wide singleton hosting the embedded Python 3.12 MyNetWorth engine on 127.0.0.1.
 * Keeps SnapTrade, Plaid, Yahoo quotes, Federal Reserve benchmarks, Fixed Assets valuation,
 * and CSV/PDF importing 100% standalone on-device with zero desktop server dependency.
 */
object EmbeddedServerManager {

    private const val ASSET_HTML_NAME = "networth_dashboard.html"
    private const val STAMP_NAME = ".html_asset_stamp"

    private val lock = Any()
    @Volatile
    private var runningUrl: String? = null

    fun currentUrl(): String? = runningUrl

    fun ensureStarted(context: Context): String {
        runningUrl?.let { return it }
        synchronized(lock) {
            runningUrl?.let { return it }
            val appCtx = context.applicationContext
            val dataDir = File(appCtx.filesDir, "mynetworth_data").apply { mkdirs() }
            val htmlFile = extractDashboardAsset(appCtx, dataDir)

            if (!Python.isStarted()) {
                Python.start(AndroidPlatform(appCtx))
            }
            val py = Python.getInstance()
            val mod = py.getModule("android_server")
            val (verCode, verName) = getPackageVersion(appCtx)
            val port = mod.callAttr(
                "start_embedded_server",
                dataDir.absolutePath,
                htmlFile.absolutePath,
                verCode,
                verName
            ).toInt()
            if (port <= 0) {
                throw IllegalStateException("On-device engine failed to bind a local port.")
            }
            val url = "http://127.0.0.1:$port/"
            runningUrl = url
            return url
        }
    }

    private fun extractDashboardAsset(context: Context, dataDir: File): File {
        val outFile = File(dataDir, ASSET_HTML_NAME)
        val stampFile = File(dataDir, STAMP_NAME)
        val pkgStamp = getPackageStamp(context)
        val savedStamp = if (stampFile.isFile) stampFile.readText(Charsets.UTF_8).trim() else ""
        if (outFile.isFile && outFile.length() > 10_000L && savedStamp == pkgStamp) {
            return outFile
        }
        val tmpFile = File(dataDir, "$ASSET_HTML_NAME.tmp")
        context.assets.open(ASSET_HTML_NAME).use { input ->
            tmpFile.outputStream().use { output ->
                input.copyTo(output)
            }
        }
        if (!tmpFile.renameTo(outFile)) {
            tmpFile.copyTo(outFile, overwrite = true)
            tmpFile.delete()
        }
        try {
            stampFile.writeText(pkgStamp, Charsets.UTF_8)
        } catch (_: Exception) {
        }
        return outFile
    }

    private fun getPackageVersion(context: Context): Pair<Long, String> {
        return try {
            val info = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                context.packageManager.getPackageInfo(
                    context.packageName,
                    PackageManager.PackageInfoFlags.of(0)
                )
            } else {
                @Suppress("DEPRECATION")
                context.packageManager.getPackageInfo(context.packageName, 0)
            }
            Pair(PackageInfoCompat.getLongVersionCode(info), info.versionName ?: "1.0.0")
        } catch (_: Exception) {
            Pair(1L, "1.0.0")
        }
    }

    private fun getPackageStamp(context: Context): String {
        return try {
            val info = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                context.packageManager.getPackageInfo(
                    context.packageName,
                    PackageManager.PackageInfoFlags.of(0)
                )
            } else {
                @Suppress("DEPRECATION")
                context.packageManager.getPackageInfo(context.packageName, 0)
            }
            "${info.lastUpdateTime}:${PackageInfoCompat.getLongVersionCode(info)}"
        } catch (_: Exception) {
            "v1"
        }
    }
}
