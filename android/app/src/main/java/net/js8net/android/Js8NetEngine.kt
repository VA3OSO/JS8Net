package net.js8net.android

import android.content.Context
import android.hardware.usb.UsbManager
import android.util.Log
import com.hoho.android.usbserial.driver.UsbSerialProber
import com.js8call.core.BluetoothSerialPortCatalog
import com.js8call.core.UsbSerialPortCatalog
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import kotlin.coroutines.resume

/**
 * The engine half of Chris's server/js8server.py, in Kotlin: the saved settings,
 * starting the engine with them, passing its events to every connected client,
 * and carrying out the clients' commands. Same JSON in and out as the Python server.
 */
class Js8NetEngine(private val context: Context) {
    private val tag = "Js8NetEngine"
    private val configFile = File(context.filesDir, "config.json")
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val engineLock = Mutex()
    private val events = Channel<String>(Channel.UNLIMITED)

    @Volatile private var handle = 0L
    val cfg: JSONObject = loadConfig()
    private val recentDecodes = ArrayDeque<String>()
    private val maxHistory = 100
    @Volatile private var latestRig = """{"online":false,"rx_frequency":0,"mode":"UNK","ptt":false}"""

    /** Sends one JSON text to every connected client; set by the web server. */
    var broadcast: suspend (String) -> Unit = {}

    private val sink = object : EventSink {
        override fun onEvent(json: String) { events.trySend(json) }
    }

    init {
        scope.launch { broadcastLoop() }
    }

    // ---------- settings (~/.config/js8net/config.json on the desktop) ----------
    private fun loadConfig(): JSONObject {
        val defaults = JSONObject()
            .put("callsign", "N0CALL")
            .put("grid", "")
            .put("submodes", 0)
            .put("enable_audio", true)     // a phone or tablet always has audio
            .put("audio_in", "")
            .put("audio_out", "")
            .put("enable_rig", false)
            .put("rig_model", 2)
            .put("rig_port", "")
            .put("rig_baud", 38400)
        if (configFile.isFile) {
            try {
                val saved = JSONObject(configFile.readText())
                for (k in saved.keys()) defaults.put(k, saved.get(k))
            } catch (e: Exception) {
                Log.w(tag, "Could not read $configFile: $e")
            }
        }
        return defaults
    }

    private fun saveConfig() {
        configFile.writeText(cfg.toString(2))
    }

    fun configJson(): String = synchronized(cfg) { cfg.toString() }

    /** POST /api/config: keys the server knows are replaced, saved, and the engine restarts. */
    suspend fun updateConfig(data: JSONObject): JSONObject {
        synchronized(cfg) {
            for (k in cfg.keys().asSequence().toList()) if (data.has(k)) cfg.put(k, data.get(k))
            saveConfig()
        }
        val (ok, msg) = applyEngineConfig()
        return JSONObject().put("ok", ok).put("message", msg).put("config", JSONObject(configJson()))
    }

    // ---------- engine ----------
    suspend fun applyEngineConfig(): Pair<Boolean, String> = engineLock.withLock {
        withContext(Dispatchers.IO) {
            stopEngine()
            val c = JSONObject(configJson())
            val sub = c.optInt("submodes", 0)
            val submodes = if (sub <= 1) (if (sub == 0) 31 else sub) else sub
            val enableRig = c.optBoolean("enable_rig", false)
            var rigPort = c.optString("rig_port", "")
            if (enableRig) rigPort = prepareSerialPort(rigPort)
            val h = NativeBridge.create(
                submodes,
                c.optBoolean("enable_audio", false), c.optString("audio_in", ""), c.optString("audio_out", ""),
                enableRig, c.optInt("rig_model", 2), rigPort, c.optInt("rig_baud", 38400),
                sink,
            )
            if (h == 0L || !NativeBridge.start(h)) {
                if (h != 0L) NativeBridge.destroy(h)
                return@withContext false to "Failed to open audio or Hamlib rig backend"
            }
            NativeBridge.setTxReady(h, true)
            handle = h
            Log.i(tag, "Engine active (audio=${c.optBoolean("enable_audio")}, rig=$enableRig model=${c.optInt("rig_model")} port=$rigPort)")
            true to "OK"
        }
    }

    fun stopEngine() {
        val h = handle
        handle = 0L
        if (h != 0L) NativeBridge.destroy(h)
    }

    fun shutdown() {
        stopEngine()
        events.close()
    }

    /**
     * USB radios: Android numbers a USB device afresh each time it is plugged in, so a saved
     * "android-usb:<id>:<port>" whose id is gone goes to the one USB serial device present.
     * Android then asks the user to allow the app to use it.
     */
    private suspend fun prepareSerialPort(port: String): String {
        if (!port.startsWith("android-usb:")) return port
        val parts = port.removePrefix("android-usb:").split(':')
        var deviceId = parts.getOrNull(0)?.toIntOrNull() ?: return port
        val portIndex = parts.getOrNull(1)?.toIntOrNull() ?: 0
        val usb = context.getSystemService(Context.USB_SERVICE) as UsbManager
        val drivers = UsbSerialProber.getDefaultProber().findAllDrivers(usb)
        var driver = drivers.firstOrNull { it.device.deviceId == deviceId }
        if (driver == null && drivers.size == 1) {
            driver = drivers[0]
            deviceId = driver.device.deviceId
        }
        if (driver == null) {
            sink.onEvent(errorJson("USB radio not found: is it plugged in?"))
            return "android-usb:$deviceId:$portIndex"
        }
        if (!usb.hasPermission(driver.device)) {
            val granted = withTimeoutOrNull(60_000) {
                suspendCancellableCoroutine { cont ->
                    UsbPermissionHelper.requestPermission(context, driver.device) { ok -> if (cont.isActive) cont.resume(ok) }
                }
            } ?: false
            if (!granted) sink.onEvent(errorJson("USB permission was not given for the radio"))
        }
        return "android-usb:$deviceId:$portIndex"
    }

    private fun errorJson(msg: String) = JSONObject().put("type", "error").put("message", msg).toString()

    // ---------- devices (/api/devices) ----------
    fun devicesJson(): String {
        val ports = JSONArray().put("127.0.0.1:4532")
        try {
            for (p in UsbSerialPortCatalog.listPorts(context)) ports.put("android-usb:${p.deviceId}:${p.portIndex}")
        } catch (e: Exception) { Log.w(tag, "USB ports: $e") }
        try {
            for (p in BluetoothSerialPortCatalog.listPorts(context)) ports.put("android-bt:${p.address}:${p.portIndex}")
        } catch (e: Exception) { Log.w(tag, "Bluetooth ports: $e") }
        return """{"audio_in":${NativeBridge.listAudioDevices(true)},"audio_out":${NativeBridge.listAudioDevices(false)},""" +
            """"rig_models":${NativeBridge.listRigModels()},"serial_ports":$ports}"""
    }

    // ---------- events to clients ----------
    private suspend fun broadcastLoop() {
        for (ev in events) {
            when {
                ev.startsWith("{\"type\":\"error\"") -> Log.e(tag, "[engine:error] ${JSONObject(ev).optString("message")}")
                ev.startsWith("{\"type\":\"rig_state\"") -> latestRig = ev
                ev.startsWith("{\"type\":\"decoded\"") -> synchronized(recentDecodes) {
                    recentDecodes.addLast(ev)
                    while (recentDecodes.size > maxHistory) recentDecodes.removeFirst()
                }
            }
            try { broadcast(ev) } catch (e: Exception) { Log.w(tag, "broadcast: $e") }
        }
    }

    /** The first message every client gets. */
    fun helloJson(): String {
        val c = JSONObject(configJson())
        val history = synchronized(recentDecodes) { recentDecodes.joinToString(",", "[", "]") }
        return JSONObject()
            .put("type", "hello")
            .put("callsign", c.opt("callsign"))
            .put("grid", c.opt("grid"))
            .put("submodes", c.opt("submodes"))
            .toString().dropLast(1) + ""","history":$history,"rig":$latestRig}"""
    }

    // ---------- commands from clients ----------
    /** Returns a reply for the sender (tx_ack), or null. */
    fun handleCommand(raw: String): String? {
        val cmd = try { JSONObject(raw) } catch (e: Exception) { return null }
        val h = handle
        when (cmd.optString("cmd")) {
            "tx" -> {
                val c = JSONObject(configJson())
                val ok = h != 0L && NativeBridge.transmit(
                    h,
                    cmd.optString("text", ""),
                    cmd.optString("my_call").ifEmpty { c.optString("callsign") },
                    cmd.optString("my_grid").ifEmpty { c.optString("grid") },
                    cmd.optString("selected_call", ""),
                    cmd.optInt("submode", 0),
                    cmd.optDouble("audio_freq_hz", 1500.0),
                )
                return """{"type":"tx_ack","ok":$ok}"""
            }
            "stop_tx" -> NativeBridge.stopTransmit(h)
            "set_freq" -> NativeBridge.setFrequency(h, cmd.optLong("frequency_hz", 0))
            "set_submodes" -> NativeBridge.setSubmodes(h, cmd.optInt("submodes", 0))
            "tune" -> if (cmd.optBoolean("on", false)) {
                NativeBridge.startTune(h, cmd.optDouble("audio_freq_hz", 1500.0), cmd.optInt("submode", 0))
            } else {
                NativeBridge.stopTransmit(h)
            }
        }
        return null
    }
}
