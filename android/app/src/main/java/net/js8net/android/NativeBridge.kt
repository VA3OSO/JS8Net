package net.js8net.android

/** Receives the engine's events as JSON text, the same JSON the Python server sends. */
interface EventSink {
    fun onEvent(json: String)
}

/** Kotlin side of js8net_jni.cpp: Chris's bridge (bridge/include/js8bridge.h). */
object NativeBridge {
    init {
        System.loadLibrary("js8net")
    }

    /** JSON list of {"id","name","default"}. */
    @JvmStatic external fun listAudioDevices(capture: Boolean): String

    /** JSON list of {"id","mfg","model"}. */
    @JvmStatic external fun listRigModels(): String

    /** Returns 0 when the bridge could not be created. */
    @JvmStatic external fun create(
        submodes: Int,
        enableAudio: Boolean, audioIn: String, audioOut: String,
        enableRig: Boolean, rigModel: Int, rigPort: String, rigBaud: Int,
        sink: EventSink,
    ): Long

    @JvmStatic external fun start(handle: Long): Boolean
    @JvmStatic external fun destroy(handle: Long)
    @JvmStatic external fun setTxReady(handle: Long, ready: Boolean)
    @JvmStatic external fun transmit(
        handle: Long, text: String, myCall: String, myGrid: String,
        selectedCall: String, submode: Int, audioFreqHz: Double,
    ): Boolean
    @JvmStatic external fun startTune(handle: Long, audioFreqHz: Double, submode: Int): Boolean
    @JvmStatic external fun stopTransmit(handle: Long)
    @JvmStatic external fun setFrequency(handle: Long, hz: Long)
    @JvmStatic external fun setSubmodes(handle: Long, submodes: Int)
}
