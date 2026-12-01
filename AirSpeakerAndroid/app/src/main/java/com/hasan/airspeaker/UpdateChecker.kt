package com.hasan.airspeaker

import android.app.DownloadManager
import android.content.ContentValues
import android.provider.DocumentsContract
import java.io.BufferedOutputStream
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.util.Log
import androidx.core.content.FileProvider
import org.json.JSONObject
import java.io.BufferedReader
import java.io.File
import java.io.FileOutputStream
import java.io.InputStream
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.atomic.AtomicBoolean
import java.util.regex.Pattern

object UpdateChecker {
    private const val TAG = "UpdateChecker"
    private const val PREFS_NAME = "AirSpeakerUpdates"
    private const val PREF_SKIPPED_UPDATE_ID = "skipped_update_id"
    private const val RELEASE_API_URL = "https://api.github.com/repos/HSAdib/AirSpeaker/releases/latest"
    private const val RELEASE_WEB_LATEST_URL = "https://github.com/HSAdib/AirSpeaker/releases/latest"
    private const val REPO_PATH = "HSAdib/AirSpeaker"

    @Volatile private var cachedEtag: String? = null
    @Volatile private var cachedJson: String? = null

    data class UpdateInfo(
        val isAvailable: Boolean,
        val tagName: String,
        val displayVersion: String,
        val downloadUrl: String,
        val fileName: String,
        val updateId: String,
        val releaseNotes: String
    )

    fun formatBytes(bytes: Long): String {
        var v = bytes.toDouble().coerceAtLeast(0.0)
        val units = arrayOf("B", "KB", "MB", "GB")
        for (unit in units) {
            if (v < 1024.0 || unit == "GB") {
                return if (unit == "B") "${v.toLong()} B" else String.format(java.util.Locale.US, "%.1f %s", v, unit)
            }
            v /= 1024.0
        }
        return String.format(java.util.Locale.US, "%.1f GB", v)
    }

    fun formatSpeed(bps: Double): String {
        return "${formatBytes(bps.toLong())}/s"
    }

    private fun parseSemver(v: String): Triple<Int, Int, Int> {
        val cleaned = v.trim().trimStart('v', 'V')
        val parts = cleaned.split(".")
        val n0 = parts.getOrNull(0)?.filter { it.isDigit() }?.toIntOrNull() ?: 0
        val n1 = parts.getOrNull(1)?.filter { it.isDigit() }?.toIntOrNull() ?: 0
        val n2 = parts.getOrNull(2)?.filter { it.isDigit() }?.toIntOrNull() ?: 0
        return Triple(n0, n1, n2)
    }

    private fun compareSemver(remote: Triple<Int, Int, Int>, local: Triple<Int, Int, Int>): Int {
        if (remote.first != local.first) return remote.first.compareTo(local.first)
        if (remote.second != local.second) return remote.second.compareTo(local.second)
        return remote.third.compareTo(local.third)
    }

    fun isUpdateSkipped(context: Context, updateId: String): Boolean {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        return prefs.getString(PREF_SKIPPED_UPDATE_ID, "") == updateId
    }

    fun skipUpdate(context: Context, updateId: String) {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        prefs.edit().putString(PREF_SKIPPED_UPDATE_ID, updateId).apply()
    }

    private fun fetchReleaseJsonViaWebFallback(): JSONObject? {
        var webConn: HttpURLConnection? = null
        var assetsConn: HttpURLConnection? = null
        return try {
            webConn = (URL(RELEASE_WEB_LATEST_URL).openConnection() as HttpURLConnection).apply {
                instanceFollowRedirects = true
                connectTimeout = 6000
                readTimeout = 6000
                requestMethod = "GET"
                setRequestProperty("User-Agent", "AirSpeaker-Android/${BuildConfig.VERSION_NAME}")
            }
            val code = webConn.responseCode
            val finalUrl = webConn.url?.toString() ?: ""
            if (code !in 200..399) return null
            val tagMatcher = Pattern.compile("/releases/tag/([^/?#]+)").matcher(finalUrl)
            if (!tagMatcher.find()) return null
            val tagName = java.net.URLDecoder.decode(tagMatcher.group(1) ?: return null, "UTF-8")
            val htmlUrl = "https://github.com/$REPO_PATH/releases/tag/$tagName"

            val assetsArray = org.json.JSONArray()
            try {
                val assetsUrl = "https://github.com/$REPO_PATH/releases/expanded_assets/$tagName"
                assetsConn = (URL(assetsUrl).openConnection() as HttpURLConnection).apply {
                    instanceFollowRedirects = true
                    connectTimeout = 6000
                    readTimeout = 6000
                    requestMethod = "GET"
                    setRequestProperty("User-Agent", "AirSpeaker-Android/${BuildConfig.VERSION_NAME}")
                }
                if (assetsConn.responseCode == HttpURLConnection.HTTP_OK) {
                    val html = assetsConn.inputStream.bufferedReader().use { it.readText() }
                    val prefix = "/$REPO_PATH/releases/download/$tagName/"
                    val linkMatcher = Pattern.compile("href=[\"']([^\"']+)[\"']").matcher(html)
                    val seen = HashSet<String>()
                    while (linkMatcher.find()) {
                        val href = linkMatcher.group(1) ?: continue
                        val idx = href.indexOf(prefix)
                        if (idx >= 0) {
                            val rawName = href.substring(idx + prefix.length).substringBefore('?')
                            val name = java.net.URLDecoder.decode(rawName, "UTF-8")
                            if (name.isNotEmpty() && seen.add(name)) {
                                assetsArray.put(JSONObject().apply {
                                    put("name", name)
                                    put("browser_download_url", "https://github.com$prefix$rawName")
                                })
                            }
                        }
                    }
                }
            } catch (_: Exception) {}

            JSONObject().apply {
                put("tag_name", tagName)
                put("html_url", htmlUrl)
                put("body", "")
                put("assets", assetsArray)
            }
        } catch (e: Exception) {
            Log.w(TAG, "Web fallback release check failed: ${e.message}")
            null
        } finally {
            webConn?.disconnect()
            assetsConn?.disconnect()
        }
    }

    fun checkForUpdates(
        context: Context,
        isManual: Boolean,
        onError: ((String) -> Unit)? = null,
        callback: (UpdateInfo?) -> Unit
    ) {
        Thread {
            val mainHandler = Handler(Looper.getMainLooper())
            var conn: HttpURLConnection? = null
            try {
                val url = URL(RELEASE_API_URL)
                conn = url.openConnection() as HttpURLConnection
                conn.connectTimeout = 6000
                conn.readTimeout = 6000
                conn.requestMethod = "GET"
                conn.setRequestProperty("User-Agent", "AirSpeaker-Android/${BuildConfig.VERSION_NAME}")
                conn.setRequestProperty("Accept", "application/vnd.github.v3+json")

                cachedEtag?.let { etag ->
                    if (cachedJson != null) {
                        conn.setRequestProperty("If-None-Match", etag)
                    }
                }

                val responseCode = conn.responseCode
                val json: JSONObject

                if (responseCode == HttpURLConnection.HTTP_NOT_MODIFIED && cachedJson != null) {
                    json = JSONObject(cachedJson!!)
                } else if (responseCode == HttpURLConnection.HTTP_OK) {
                    conn.getHeaderField("ETag")?.let { cachedEtag = it }
                    val reader = BufferedReader(InputStreamReader(conn.inputStream))
                    val sb = StringBuilder()
                    var line: String?
                    while (reader.readLine().also { line = it } != null) {
                        sb.append(line)
                    }
                    reader.close()
                    val responseBodyStr = sb.toString()
                    cachedJson = responseBodyStr
                    json = JSONObject(responseBodyStr)
                } else {
                    Log.w(TAG, "GitHub release API returned code: $responseCode — trying web fallback")
                    val fallbackJson = fetchReleaseJsonViaWebFallback()
                    if (fallbackJson != null) {
                        json = fallbackJson
                    } else {
                        val errMsg = when (responseCode) {
                            HttpURLConnection.HTTP_NOT_FOUND -> "No published release found yet on GitHub."
                            HttpURLConnection.HTTP_FORBIDDEN -> "GitHub API rate limit exceeded — try again in a few minutes."
                            else -> "Update check failed (HTTP $responseCode)."
                        }
                        mainHandler.post {
                            if (onError != null) onError(errMsg) else callback(null)
                        }
                        return@Thread
                    }
                }
                val tagName = json.optString("tag_name", "")
                val htmlUrl = json.optString("html_url", "https://github.com/HSAdib/AirSpeaker/releases/latest")
                val body = json.optString("body", "")

                if (tagName.isEmpty()) {
                    mainHandler.post { callback(null) }
                    return@Thread
                }

                // Parse build sha from release notes body: <!-- build: a1b2c3d -->
                var remoteSha: String? = null
                val pattern = Pattern.compile("<!--\\s*build:\\s*([a-fA-F0-9]+)\\s*-->", Pattern.CASE_INSENSITIVE)
                val matcher = pattern.matcher(body)
                if (matcher.find()) {
                    remoteSha = matcher.group(1)?.trim()
                }

                val localVersionName = BuildConfig.VERSION_NAME
                val localBuildSha = BuildConfig.BUILD_SHA

                // Exact build SHA short-circuit: already running exact same commit
                if (remoteSha != null && localBuildSha != "dev" &&
                    remoteSha.take(7).equals(localBuildSha.take(7), ignoreCase = true)
                ) {
                    mainHandler.post { callback(null) }
                    return@Thread
                }

                val remoteSem = parseSemver(tagName)
                val localSem = parseSemver(localVersionName)
                val cmp = compareSemver(remoteSem, localSem)

                val isNewerSemver = cmp > 0
                var isNewerRebuild = false
                if (cmp == 0 && remoteSha != null && localBuildSha != "dev") {
                    if (!remoteSha.take(7).equals(localBuildSha.take(7), ignoreCase = true)) {
                        isNewerRebuild = true
                    }
                }

                if (!isNewerSemver && !isNewerRebuild) {
                    mainHandler.post { callback(null) }
                    return@Thread
                }

                val updateId = if (remoteSha != null) "${tagName}_$remoteSha" else tagName
                if (!isManual && isUpdateSkipped(context, updateId)) {
                    Log.d(TAG, "Update $updateId has been skipped by user.")
                    mainHandler.post { callback(null) }
                    return@Thread
                }

                // Locate APK asset in assets array matching device supported ABI
                var apkDownloadUrl: String = htmlUrl
                var apkFileName = "AirSpeaker-$tagName.apk"
                val assets = json.optJSONArray("assets")
                if (assets != null) {
                    val assetMap = mutableMapOf<String, Pair<String, String>>()
                    for (i in 0 until assets.length()) {
                        val asset = assets.optJSONObject(i) ?: continue
                        val name = asset.optString("name", "")
                        val dlUrl = asset.optString("browser_download_url", "")
                        if (name.endsWith(".apk", ignoreCase = true) && dlUrl.isNotEmpty()) {
                            assetMap[name.lowercase()] = Pair(dlUrl, name)
                        }
                    }

                    var matchedPair: Pair<String, String>? = null
                    // 1. Match device supported ABIs in priority order
                    val supportedAbis = android.os.Build.SUPPORTED_ABIS ?: emptyArray()
                    for (abi in supportedAbis) {
                        val normalizedAbi = abi.lowercase()
                        val matched = assetMap.entries.firstOrNull { it.key.contains(normalizedAbi) }
                        if (matched != null) {
                            matchedPair = matched.value
                            break
                        }
                    }

                    // 2. Fall back to universal APK
                    if (matchedPair == null) {
                        val universal = assetMap.entries.firstOrNull { it.key.contains("universal") }
                        if (universal != null) {
                            matchedPair = universal.value
                        }
                    }

                    // 3. Fall back to any .apk
                    if (matchedPair == null && assetMap.isNotEmpty()) {
                        matchedPair = assetMap.values.first()
                    }

                    if (matchedPair != null) {
                        apkDownloadUrl = matchedPair.first
                        apkFileName = matchedPair.second
                    }
                }

                val displayVersion = if (isNewerRebuild && remoteSha != null) {
                    "$tagName (${remoteSha.take(7)})"
                } else {
                    tagName
                }

                val info = UpdateInfo(
                    isAvailable = true,
                    tagName = tagName,
                    displayVersion = displayVersion,
                    downloadUrl = apkDownloadUrl,
                    fileName = apkFileName,
                    updateId = updateId,
                    releaseNotes = body
                )

                mainHandler.post { callback(info) }
            } catch (e: Exception) {
                Log.e(TAG, "Failed to check for updates: ${e.message}")
                mainHandler.post {
                    if (onError != null) onError("Could not check for updates (offline).") else callback(null)
                }
            } finally {
                conn?.disconnect()
            }
        }.start()
    }

    fun downloadApkToDownloads(
        context: Context,
        info: UpdateInfo,
        cancelFlag: AtomicBoolean,
        onProgress: (downloadedBytes: Long, totalBytes: Long, speedBytesPerSec: Double) -> Unit,
        onComplete: (uri: Uri, displayPath: String) -> Unit,
        onError: (Exception) -> Unit
    ) {
        Thread {
            val mainHandler = Handler(Looper.getMainLooper())
            var currentUrl = info.downloadUrl
            var conn: HttpURLConnection? = null
            var redirects = 0
            var inputStream: InputStream? = null

            try {
                // Follow redirects (GitHub release asset URLs redirect to objects.githubusercontent.com)
                while (redirects < 8) {
                    val urlObj = URL(currentUrl)
                    conn = urlObj.openConnection() as HttpURLConnection
                    conn.instanceFollowRedirects = false
                    conn.connectTimeout = 10000
                    conn.readTimeout = 15000
                    conn.setRequestProperty("User-Agent", "AirSpeaker-Android/${BuildConfig.VERSION_NAME}")
                    val code = conn.responseCode
                    if (code in 300..399) {
                        val location = conn.getHeaderField("Location") ?: break
                        currentUrl = location
                        conn.disconnect()
                        redirects++
                    } else if (code == HttpURLConnection.HTTP_OK) {
                        break
                    } else {
                        throw RuntimeException("HTTP error $code from $currentUrl")
                    }
                }

                if (conn == null || conn.responseCode != HttpURLConnection.HTTP_OK) {
                    throw RuntimeException("Failed to establish download connection")
                }

                val totalBytes = conn.contentLength.toLong()
                val stream = conn.inputStream ?: throw RuntimeException("Empty response stream")
                inputStream = stream

                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    val resolver = context.contentResolver
                    val contentValues = ContentValues().apply {
                        put(MediaStore.Downloads.DISPLAY_NAME, info.fileName)
                        put(MediaStore.Downloads.MIME_TYPE, "application/vnd.android.package-archive")
                        put(MediaStore.Downloads.RELATIVE_PATH, "${Environment.DIRECTORY_DOWNLOADS}/AirSpeaker")
                        put(MediaStore.Downloads.IS_PENDING, 1)
                    }

                    val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, contentValues)
                        ?: throw RuntimeException("Could not create MediaStore download entry")

                    try {
                        resolver.openOutputStream(uri)?.use { rawOut ->
                            BufferedOutputStream(rawOut, 131072).use { out ->
                                val buf = ByteArray(131072)
                                var read: Int
                                var downloaded: Long = 0
                                var lastProgressTime = System.currentTimeMillis()
                                var lastProgressBytes: Long = 0
                                var emaSpeed = 0.0

                                while (stream.read(buf).also { read = it } != -1) {
                                    if (cancelFlag.get()) {
                                        throw InterruptedException("Download cancelled by user")
                                    }
                                    out.write(buf, 0, read)
                                    downloaded += read

                                    val now = System.currentTimeMillis()
                                    val dt = (now - lastProgressTime) / 1000.0
                                    if (dt >= 0.12 || (totalBytes > 0 && downloaded >= totalBytes)) {
                                        val instSpeed = (downloaded - lastProgressBytes) / dt.coerceAtLeast(0.001)
                                        emaSpeed = if (emaSpeed <= 0.0) instSpeed else (0.7 * emaSpeed + 0.3 * instSpeed)
                                        lastProgressTime = now
                                        lastProgressBytes = downloaded
                                        val curD = downloaded
                                        val curSpeed = emaSpeed
                                        mainHandler.post { onProgress(curD, totalBytes, curSpeed) }
                                    }
                                }
                                out.flush()
                            }
                        } ?: throw RuntimeException("Could not open output stream for $uri")

                        contentValues.clear()
                        contentValues.put(MediaStore.Downloads.IS_PENDING, 0)
                        resolver.update(uri, contentValues, null, null)

                        mainHandler.post { onComplete(uri, "Downloads/AirSpeaker/${info.fileName}") }
                    } catch (e: Exception) {
                        try { resolver.delete(uri, null, null) } catch (_: Exception) {}
                        throw e
                    }
                } else {
                    // API 24–28: Write directly to public Downloads directory
                    val downloadsDir = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS)
                    val baseDir = if (downloadsDir.exists() || downloadsDir.mkdirs()) downloadsDir else context.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS) ?: context.filesDir
                    val targetDir = File(baseDir, "AirSpeaker").apply { mkdirs() }
                    val partFile = File(targetDir, "${info.fileName}.part")
                    val finalFile = File(targetDir, info.fileName)

                    BufferedOutputStream(FileOutputStream(partFile), 131072).use { out ->
                        val buf = ByteArray(131072)
                        var read: Int
                        var downloaded: Long = 0
                        var lastProgressTime = System.currentTimeMillis()
                        var lastProgressBytes: Long = 0
                        var emaSpeed = 0.0

                        while (stream.read(buf).also { read = it } != -1) {
                            if (cancelFlag.get()) {
                                throw InterruptedException("Download cancelled by user")
                            }
                            out.write(buf, 0, read)
                            downloaded += read

                            val now = System.currentTimeMillis()
                            val dt = (now - lastProgressTime) / 1000.0
                            if (dt >= 0.12 || (totalBytes > 0 && downloaded >= totalBytes)) {
                                val instSpeed = (downloaded - lastProgressBytes) / dt.coerceAtLeast(0.001)
                                emaSpeed = if (emaSpeed <= 0.0) instSpeed else (0.7 * emaSpeed + 0.3 * instSpeed)
                                lastProgressTime = now
                                lastProgressBytes = downloaded
                                val curD = downloaded
                                val curSpeed = emaSpeed
                                mainHandler.post { onProgress(curD, totalBytes, curSpeed) }
                            }
                        }
                        out.flush()
                    }

                    if (finalFile.exists()) finalFile.delete()
                    if (!partFile.renameTo(finalFile)) {
                        partFile.copyTo(finalFile, overwrite = true)
                        partFile.delete()
                    }

                    val apkUri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", finalFile)
                    mainHandler.post { onComplete(apkUri, "Downloads/AirSpeaker/${info.fileName}") }
                }
            } catch (e: Exception) {
                if (e is InterruptedException) {
                    Log.i(TAG, "Update download cancelled.")
                } else {
                    Log.e(TAG, "Update download failed: ${e.message}", e)
                }
                mainHandler.post { onError(e) }
            } finally {
                try { inputStream?.close() } catch (_: Exception) {}
                conn?.disconnect()
            }
        }.start()
    }

    fun launchApkInstall(context: Context, apkUri: Uri) {

        try {
            val intent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(apkUri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            context.startActivity(intent)
        } catch (e: Exception) {
            Log.e(TAG, "Failed to launch APK installer: ${e.message}", e)
        }
    }

    fun openDownloadsAirSpeakerFolder(context: Context) {
        val docUri = Uri.parse("content://com.android.externalstorage.documents/document/primary:Download%2FAirSpeaker")
        val treeUri = Uri.parse("content://com.android.externalstorage.documents/tree/primary:Download%2FAirSpeaker")
        val intents = listOf(
            Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(docUri, "vnd.android.document/directory")
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            },
            Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(treeUri, "vnd.android.document/directory")
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            },
            Intent(DownloadManager.ACTION_VIEW_DOWNLOADS).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
        )
        for (intent in intents) {
            try {
                context.startActivity(intent)
                return
            } catch (_: Exception) {}
        }
        try {
            val fallback = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                addCategory(Intent.CATEGORY_OPENABLE)
                type = "*/*"
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    putExtra(DocumentsContract.EXTRA_INITIAL_URI, docUri)
                }
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            context.startActivity(fallback)
        } catch (e: Exception) {
            Log.e(TAG, "Failed to open Downloads/AirSpeaker folder: ${e.message}", e)
        }
    }
}
