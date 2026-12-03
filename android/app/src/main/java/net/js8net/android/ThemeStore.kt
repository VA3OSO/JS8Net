package net.js8net.android

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.util.zip.ZipException
import java.util.zip.ZipFile

/**
 * Kotlin copy of server/themes.py. The loader and Chris's default client ship in the
 * app's assets (web/loader, web/default); installed themes go in <app files>/themes/<id>/.
 */
class ThemeStore(private val context: Context) {
    companion object {
        const val MAX_ZIP_BYTES = 200L * 1024 * 1024
        const val MAX_UNPACKED_BYTES = 400L * 1024 * 1024
        val ID_RE = Regex("^[a-z0-9][a-z0-9_-]{0,39}$")
        val DEFAULT_THEME: JSONObject
            get() = JSONObject()
                .put("id", "default")
                .put("name", "Default")
                .put("description", "Waterfall, band log and heard stations")
                .put("author", "Chris Olson AC9KH")
                .put("version", "")
                .put("entry", "index.html")
                .put("screenshots", JSONArray().put("/loader/shots/default.png"))
                .put("builtin", true)
    }

    val themesDir = File(context.filesDir, "themes").apply { mkdirs() }

    // ---------- listing ----------
    private fun readMeta(folder: File): JSONObject? {
        val meta = try { JSONObject(File(folder, "theme.json").readText()) } catch (e: Exception) { return null }
        val tid = folder.name
        val shots = JSONArray()
        val list = meta.optJSONArray("screenshots") ?: JSONArray()
        for (i in 0 until list.length()) (list.opt(i) as? String)?.let { shots.put("/themes/$tid/$it") }
        return JSONObject()
            .put("id", tid)
            .put("name", meta.optString("name").ifEmpty { tid })
            .put("description", meta.optString("description"))
            .put("author", meta.optString("author"))
            .put("version", meta.optString("version"))
            .put("entry", meta.optString("entry").ifEmpty { "index.html" })
            .put("screenshots", shots)
            .put("builtin", false)
    }

    fun listJson(): String {
        val out = JSONArray().put(DEFAULT_THEME)
        themesDir.listFiles()?.sortedBy { it.name }?.forEach { f ->
            if (f.isDirectory && f.name != "default" && !f.name.startsWith(".")) readMeta(f)?.let { out.put(it) }
        }
        return out.toString()
    }

    // ---------- install ----------
    class InstallError(msg: String) : Exception(msg)

    fun installZip(zipFile: File): JSONObject {
        val zf = try { ZipFile(zipFile) } catch (e: ZipException) { throw InstallError("That file is not a zip.") }
        zf.use { z ->
            val names = z.entries().asSequence().map { it.name }.toSet()
            if ("theme.json" !in names) throw InstallError("The zip has no theme.json at its top level.")
            val meta = try {
                JSONObject(z.getInputStream(z.getEntry("theme.json")).bufferedReader().readText())
            } catch (e: Exception) { throw InstallError("theme.json is not valid JSON.") }
            val tid = meta.optString("id").trim().lowercase()
            if (!ID_RE.matches(tid)) throw InstallError("theme.json needs an \"id\" of lower-case letters, digits, - or _.")
            if (tid == "default") throw InstallError("\"default\" is the built-in theme's id; pick another.")
            val entry = meta.optString("entry").ifEmpty { "index.html" }
            if (entry !in names) throw InstallError("The zip has no $entry (theme.json \"entry\").")
            var total = 0L
            for (e in z.entries()) {
                val n = e.name
                if (n.startsWith("/") || n.split('/').contains("..") || '\\' in n || ':' in n) throw InstallError("Unsafe path in zip: $n")
                total += maxOf(e.size, 0L)
                if (total > MAX_UNPACKED_BYTES) throw InstallError("The zip unpacks to more than 400 MB.")
            }
            val staging = File(themesDir, ".$tid-${System.nanoTime()}")
            try {
                for (e in z.entries()) {
                    val out = File(staging, e.name)
                    if (e.isDirectory) { out.mkdirs(); continue }
                    out.parentFile?.mkdirs()
                    z.getInputStream(e).use { inp -> out.outputStream().use { inp.copyTo(it) } }
                }
                val target = File(themesDir, tid)
                if (target.exists()) target.deleteRecursively()
                if (!staging.renameTo(target)) throw IOException("could not move the theme into place")
            } catch (e: Exception) {
                staging.deleteRecursively()
                throw e
            }
            return readMeta(File(themesDir, tid))!!
        }
    }

    // ---------- files ----------
    /** A file to serve: the stream and its name (for the content type), or null for 404. */
    fun open(tid: String, relPath: String): Pair<InputStream, String>? {
        val rel = relPath.ifEmpty { "index.html" }
        if (rel.split('/').contains("..")) return null
        if (tid == "default") return openAsset("web/default", rel)
        if (!ID_RE.matches(tid)) return null
        val root = File(themesDir, tid).canonicalFile
        var target = File(root, rel).canonicalFile
        if (!target.path.startsWith(root.path)) return null
        if (target.isDirectory) target = File(target, "index.html")
        if (!target.isFile) return null
        return target.inputStream() to target.name
    }

    fun openLoader(rel: String): Pair<InputStream, String>? {
        if (rel.split('/').contains("..")) return null
        return openAsset("web/loader", rel.ifEmpty { "index.html" })
    }

    private fun openAsset(base: String, rel: String): Pair<InputStream, String>? {
        val clean = rel.trim('/')
        for (path in listOf("$base/$clean", "$base/$clean/index.html")) {
            try { return context.assets.open(path) to path.substringAfterLast('/') } catch (_: IOException) {}
        }
        return null
    }
}
