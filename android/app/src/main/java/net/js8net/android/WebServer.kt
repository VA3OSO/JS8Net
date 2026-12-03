package net.js8net.android

import io.ktor.http.ContentType
import io.ktor.http.HttpHeaders
import io.ktor.http.HttpStatusCode
import io.ktor.http.content.PartData
import io.ktor.http.content.forEachPart
import io.ktor.http.content.streamProvider
import io.ktor.http.defaultForFilePath
import io.ktor.server.application.call
import io.ktor.server.application.install
import io.ktor.server.cio.CIO
import io.ktor.server.engine.ApplicationEngine
import io.ktor.server.engine.embeddedServer
import io.ktor.server.request.receiveMultipart
import io.ktor.server.request.receiveText
import io.ktor.server.response.header
import io.ktor.server.response.respondBytes
import io.ktor.server.response.respondText
import io.ktor.server.routing.get
import io.ktor.server.routing.post
import io.ktor.server.routing.routing
import io.ktor.server.websocket.DefaultWebSocketServerSession
import io.ktor.server.websocket.WebSockets
import io.ktor.server.websocket.pingPeriod
import io.ktor.server.websocket.webSocket
import io.ktor.websocket.Frame
import io.ktor.websocket.readText
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.io.InputStream
import java.time.Duration
import java.util.concurrent.ConcurrentHashMap

/**
 * The web half of Chris's server/js8server.py plus server/themes.py: the same addresses
 * on one port (8080), so the loader and every client work as they do on the desktop.
 *   /  /loader/...  /themes/<id>/...  /api/themes  /api/devices  /api/config  /ws
 */
class WebServer(private val engine: Js8NetEngine, private val themes: ThemeStore, private val port: Int = 8080) {
    private val clients = ConcurrentHashMap.newKeySet<DefaultWebSocketServerSession>()
    private var server: ApplicationEngine? = null

    fun start() {
        engine.broadcast = { payload ->
            for (ws in clients) {
                try { ws.send(Frame.Text(payload)) } catch (e: Exception) { clients.remove(ws) }
            }
        }
        server = embeddedServer(CIO, port = port, host = "0.0.0.0") {
            install(WebSockets) { pingPeriod = Duration.ofSeconds(20) }
            routing {
                get("/") { serve(call, themes.openLoader("index.html")) }
                get("/loader/{path...}") { serve(call, themes.openLoader(call.parameters.getAll("path").orEmpty().joinToString("/"))) }
                get("/themes/{tid}/{path...}") {
                    val tid = call.parameters["tid"].orEmpty()
                    serve(call, themes.open(tid, call.parameters.getAll("path").orEmpty().joinToString("/")))
                }
                get("/api/themes") { call.respondText(themes.listJson(), ContentType.Application.Json) }
                post("/api/themes") { installTheme(call) }
                get("/api/devices") {
                    val body = withContext(Dispatchers.IO) { engine.devicesJson() }
                    call.respondText(body, ContentType.Application.Json)
                }
                get("/api/config") { call.respondText(engine.configJson(), ContentType.Application.Json) }
                post("/api/config") {
                    val data = try { JSONObject(call.receiveText()) } catch (e: Exception) { JSONObject() }
                    call.respondText(engine.updateConfig(data).toString(), ContentType.Application.Json)
                }
                webSocket("/ws") {
                    clients.add(this)
                    try {
                        send(Frame.Text(engine.helloJson()))
                        for (frame in incoming) {
                            if (frame is Frame.Text) engine.handleCommand(frame.readText())?.let { send(Frame.Text(it)) }
                        }
                    } finally {
                        clients.remove(this)
                    }
                }
            }
        }.start(wait = false)
    }

    fun stop() {
        server?.stop(500, 1500)
        server = null
    }

    private suspend fun serve(call: io.ktor.server.application.ApplicationCall, file: Pair<InputStream, String>?) {
        if (file == null) {
            call.respondText("404: Not Found", status = HttpStatusCode.NotFound)
            return
        }
        val bytes = withContext(Dispatchers.IO) { file.first.use { it.readBytes() } }
        // no-cache: a browser checks for a newer loader or theme every time
        call.response.header(HttpHeaders.CacheControl, "no-cache")
        call.respondBytes(bytes, ContentType.defaultForFilePath(file.second))
    }

    private suspend fun installTheme(call: io.ktor.server.application.ApplicationCall) {
        val tmp = File.createTempFile("theme", ".zip", themes.themesDir)
        try {
            var got = false
            var tooBig = false
            call.receiveMultipart().forEachPart { part ->
                if (part is PartData.FileItem && part.name == "file" && !got) {
                    got = true
                    withContext(Dispatchers.IO) {
                        part.streamProvider().use { inp ->
                            tmp.outputStream().use { out ->
                                val buf = ByteArray(1 shl 16)
                                var size = 0L
                                while (true) {
                                    val n = inp.read(buf)
                                    if (n < 0) break
                                    size += n
                                    if (size > ThemeStore.MAX_ZIP_BYTES) { tooBig = true; break }
                                    out.write(buf, 0, n)
                                }
                            }
                        }
                    }
                }
                part.dispose()
            }
            val bad = { msg: String -> JSONObject().put("ok", false).put("message", msg).toString() }
            when {
                !got -> call.respondText(bad("No file sent."), ContentType.Application.Json, HttpStatusCode.BadRequest)
                tooBig -> call.respondText(bad("The zip is larger than 200 MB."), ContentType.Application.Json, HttpStatusCode.BadRequest)
                else -> try {
                    val meta = withContext(Dispatchers.IO) { themes.installZip(tmp) }
                    call.respondText(JSONObject().put("ok", true).put("theme", meta).toString(), ContentType.Application.Json)
                } catch (e: ThemeStore.InstallError) {
                    call.respondText(bad(e.message ?: "Install failed."), ContentType.Application.Json, HttpStatusCode.BadRequest)
                }
            }
        } finally {
            tmp.delete()
        }
    }
}
