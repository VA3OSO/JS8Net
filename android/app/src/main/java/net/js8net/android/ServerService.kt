package net.js8net.android

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.util.Log
import com.js8call.core.BluetoothSerialBridge
import com.js8call.core.UsbSerialBridge
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import java.net.Inet4Address
import java.net.NetworkInterface

/**
 * Runs JS8Net on the phone or tablet: the engine, the radio connection and the web
 * server on port 8080, kept going with the screen off. A notification shows the
 * address other devices on the network can open, and has a Stop button.
 */
class ServerService : Service() {
    companion object {
        const val PORT = 8080
        const val ACTION_STOP = "net.js8net.android.STOP"
        private const val CHANNEL = "js8net"
        private const val NOTE_ID = 1
        @Volatile var running = false
            private set

        fun start(context: Context) {
            val i = Intent(context, ServerService::class.java)
            if (Build.VERSION.SDK_INT >= 26) context.startForegroundService(i) else context.startService(i)
        }

        /** This device's address on the local network, for other devices' browsers. */
        fun lanAddress(): String? = try {
            NetworkInterface.getNetworkInterfaces().toList()
                .filter { it.isUp && !it.isLoopback }
                .flatMap { it.inetAddresses.toList() }
                .firstOrNull { it is Inet4Address && it.isSiteLocalAddress }?.hostAddress
        } catch (e: Exception) { null }
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private var engine: Js8NetEngine? = null
    private var web: WebServer? = null
    private var usbBridge: UsbSerialBridge? = null
    private var btBridge: BluetoothSerialBridge? = null
    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "JS8Net server", NotificationManager.IMPORTANCE_LOW))
        // Microphone only when the user allowed it (Android refuses the service otherwise)
        val micOk = checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) == android.content.pm.PackageManager.PERMISSION_GRANTED
        val type = if (Build.VERSION.SDK_INT >= 30)
            ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE or (if (micOk) ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE else 0) else 0
        if (Build.VERSION.SDK_INT >= 29) startForeground(NOTE_ID, notification(), type) else startForeground(NOTE_ID, notification())

        wakeLock = (getSystemService(Context.POWER_SERVICE) as PowerManager)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "js8net:server").apply { acquire() }
        @Suppress("DEPRECATION")
        wifiLock = (applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager)
            .createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "js8net:server").apply { acquire() }

        // Hamlib (patched, from Easy JS8) reaches USB and Bluetooth serial radios through these
        usbBridge = UsbSerialBridge(applicationContext).also { it.registerNative() }
        btBridge = BluetoothSerialBridge(applicationContext).also { it.registerNative() }

        val eng = Js8NetEngine(applicationContext)
        engine = eng
        web = WebServer(eng, ThemeStore(applicationContext), PORT).also { it.start() }
        running = true
        scope.launch {
            val (ok, msg) = eng.applyEngineConfig()
            if (!ok) Log.e("ServerService", "Initial engine start warning: $msg")
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopSelf()
            return START_NOT_STICKY
        }
        getSystemService(NotificationManager::class.java).notify(NOTE_ID, notification())
        return START_STICKY
    }

    override fun onDestroy() {
        running = false
        web?.stop()
        engine?.shutdown()
        usbBridge?.unregisterNative()
        btBridge?.unregisterNative()
        wifiLock?.let { if (it.isHeld) it.release() }
        wakeLock?.let { if (it.isHeld) it.release() }
        scope.cancel()
        super.onDestroy()
    }

    private fun notification(): Notification {
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val stop = PendingIntent.getService(this, 1, Intent(this, ServerService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE)
        val addr = lanAddress()?.let { "http://$it:$PORT" } ?: "Not on a network"
        return Notification.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_stat_js8net)
            .setContentTitle("JS8Net server running")
            .setContentText(addr)
            .setContentIntent(open)
            .setOngoing(true)
            .addAction(Notification.Action.Builder(null, "Stop", stop).build())
            .build()
    }
}
