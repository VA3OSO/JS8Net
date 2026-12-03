// JS8Net for Android: JNI glue between Kotlin and Chris's bridge (js8bridge.h).
// The events are turned into the same JSON the Python server sends
// (server/core_ctypes.py), so every client works unchanged.

#include <jni.h>
#include <pthread.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <string>

#include "js8bridge.h"

namespace {

JavaVM* g_vm = nullptr;
pthread_key_t g_detach_key;

void detach_thread(void*) {
  if (g_vm) g_vm->DetachCurrentThread();
}

JNIEnv* env_for_thread() {
  JNIEnv* env = nullptr;
  if (g_vm->GetEnv(reinterpret_cast<void**>(&env), JNI_VERSION_1_6) == JNI_OK) return env;
  if (g_vm->AttachCurrentThread(&env, nullptr) != JNI_OK) return nullptr;
  pthread_setspecific(g_detach_key, env);   // detached when the engine's thread ends
  return env;
}

std::string str(JNIEnv* env, jstring s) {
  if (!s) return {};
  const char* c = env->GetStringUTFChars(s, nullptr);
  std::string out(c ? c : "");
  if (c) env->ReleaseStringUTFChars(s, c);
  return out;
}

void json_str(std::string& o, const char* s) {
  o += '"';
  for (const unsigned char* p = reinterpret_cast<const unsigned char*>(s ? s : ""); *p; ++p) {
    switch (*p) {
      case '"': o += "\\\""; break;
      case '\\': o += "\\\\"; break;
      case '\n': o += "\\n"; break;
      case '\r': o += "\\r"; break;
      case '\t': o += "\\t"; break;
      default:
        if (*p < 0x20) { char b[8]; std::snprintf(b, sizeof b, "\\u%04x", *p); o += b; }
        else o += static_cast<char>(*p);
    }
  }
  o += '"';
}

void num(std::string& o, double v, int decimals) {
  if (!std::isfinite(v)) { o += "0"; return; }
  char b[48];
  std::snprintf(b, sizeof b, "%.*f", decimals, v);
  o += b;
}

void inum(std::string& o, long long v) { o += std::to_string(v); }

const char* kModes[] = {"UNK", "CW", "CW-R", "USB", "LSB", "FSK", "FSK-R", "DIG-U", "DIG-L", "AM", "FM", "DIG-FM"};

// One running engine: the bridge plus the Kotlin object that receives events.
struct Handle {
  js8_bridge_t* bridge = nullptr;
  jobject sink = nullptr;       // global ref, has void onEvent(String)
  jmethodID on_event = nullptr;
  std::string audio_in, audio_out, rig_port;
};

void emit(Handle* h, const std::string& json) {
  JNIEnv* env = env_for_thread();
  if (!env || !h->sink) return;
  jstring js = env->NewStringUTF(json.c_str());
  env->CallVoidMethod(h->sink, h->on_event, js);
  if (env->ExceptionCheck()) env->ExceptionClear();
  env->DeleteLocalRef(js);
}

void on_decoded(void* u, const js8_decoded_event_t* ev) {
  std::string o = "{\"type\":\"decoded\",\"utc\":";
  inum(o, ev->utc);
  o += ",\"snr\":"; inum(o, ev->snr);
  o += ",\"xdt\":"; num(o, ev->xdt, 3);
  o += ",\"frequency\":"; num(o, ev->frequency, 1);
  o += ",\"data\":"; json_str(o, ev->data);
  o += ",\"frame_type\":"; inum(o, ev->type);
  o += ",\"quality\":"; num(o, ev->quality, 3);
  o += ",\"mode\":"; inum(o, ev->mode);
  o += ",\"drift_ms\":"; inum(o, ev->drift_ms);
  o += ",\"tracking_used\":"; o += ev->tracking_used ? "true" : "false";
  o += "}";
  emit(static_cast<Handle*>(u), o);
}

void on_spectrum(void* u, const js8_spectrum_event_t* ev) {
  std::string o = "{\"type\":\"spectrum\",\"bin_hz\":";
  num(o, ev->bin_hz, 3);
  o += ",\"power_db\":"; num(o, ev->power_db, 1);
  o += ",\"peak_db\":"; num(o, ev->peak_db, 1);
  o += ",\"bins\":[";
  if (ev->bins) {
    o.reserve(o.size() + ev->bin_count * 7);
    for (size_t i = 0; i < ev->bin_count; ++i) {
      if (i) o += ',';
      num(o, 10.0 * std::log10(std::max(static_cast<double>(ev->bins[i]), 1e-12)), 1);
    }
  }
  o += "]}";
  emit(static_cast<Handle*>(u), o);
}

void on_started(void* u, const js8_decode_started_t* ev) {
  std::string o = "{\"type\":\"decode_started\",\"submodes\":";
  inum(o, ev->submodes);
  o += "}";
  emit(static_cast<Handle*>(u), o);
}

void on_finished(void* u, const js8_decode_finished_t* ev) {
  std::string o = "{\"type\":\"decode_finished\",\"decoded\":";
  inum(o, static_cast<long long>(ev->decoded));
  o += ",\"canceled\":"; o += ev->canceled ? "true" : "false";
  o += "}";
  emit(static_cast<Handle*>(u), o);
}

void on_error(void* u, const char* msg) {
  std::string o = "{\"type\":\"error\",\"message\":";
  json_str(o, msg);
  o += "}";
  emit(static_cast<Handle*>(u), o);
}

void on_log(void* u, int level, const char* msg) {
  std::string o = "{\"type\":\"log\",\"level\":";
  inum(o, level);
  o += ",\"message\":"; json_str(o, msg);
  o += "}";
  emit(static_cast<Handle*>(u), o);
}

void on_rig_state(void* u, const js8_rig_state_t* st) {
  const char* mode = (st->mode >= 0 && st->mode < 12) ? kModes[st->mode] : "UNK";
  std::string o = "{\"type\":\"rig_state\",\"online\":";
  o += st->online ? "true" : "false";
  o += ",\"rx_frequency\":"; inum(o, static_cast<long long>(st->rx_frequency));
  o += ",\"tx_frequency\":"; inum(o, static_cast<long long>(st->tx_frequency));
  o += ",\"mode\":"; json_str(o, mode);
  o += ",\"ptt\":"; o += st->ptt ? "true" : "false";
  o += "}";
  emit(static_cast<Handle*>(u), o);
}

Handle* H(jlong h) { return reinterpret_cast<Handle*>(h); }

}  // namespace

extern "C" {

JNIEXPORT jint JNI_OnLoad(JavaVM* vm, void*) {
  g_vm = vm;
  pthread_key_create(&g_detach_key, detach_thread);
  return JNI_VERSION_1_6;
}

// [{"id":..,"name":..,"default":..}, ...]
JNIEXPORT jstring JNICALL
Java_net_js8net_android_NativeBridge_listAudioDevices(JNIEnv* env, jclass, jboolean capture) {
  std::string o = "[";
  js8_enumerate_audio_devices(capture, [](void* u, const char* id, const char* name, bool is_default) {
    auto& s = *static_cast<std::string*>(u);
    if (s.size() > 1) s += ',';
    s += "{\"id\":"; json_str(s, id);
    s += ",\"name\":"; json_str(s, name);
    s += ",\"default\":"; s += is_default ? "true" : "false";
    s += '}';
  }, &o);
  o += "]";
  return env->NewStringUTF(o.c_str());
}

// [{"id":..,"mfg":..,"model":..}, ...]
JNIEXPORT jstring JNICALL
Java_net_js8net_android_NativeBridge_listRigModels(JNIEnv* env, jclass) {
  std::string o = "[";
  js8_enumerate_rig_models([](void* u, int id, const char* mfg, const char* model) {
    auto& s = *static_cast<std::string*>(u);
    if (s.size() > 1) s += ',';
    s += "{\"id\":"; inum(s, id);
    s += ",\"mfg\":"; json_str(s, mfg);
    s += ",\"model\":"; json_str(s, model);
    s += '}';
  }, &o);
  o += "]";
  return env->NewStringUTF(o.c_str());
}

JNIEXPORT jlong JNICALL
Java_net_js8net_android_NativeBridge_create(JNIEnv* env, jclass, jint submodes,
    jboolean enable_audio, jstring audio_in, jstring audio_out,
    jboolean enable_rig, jint rig_model, jstring rig_port, jint rig_baud, jobject sink) {
  auto* h = new Handle();
  h->audio_in = str(env, audio_in);
  h->audio_out = str(env, audio_out);
  h->rig_port = str(env, rig_port);
  h->sink = env->NewGlobalRef(sink);
  h->on_event = env->GetMethodID(env->GetObjectClass(sink), "onEvent", "(Ljava/lang/String;)V");

  js8_bridge_config_t cfg = js8_default_config();
  cfg.submodes = submodes;
  cfg.enable_audio = enable_audio;
  cfg.audio_in_device = h->audio_in.c_str();
  cfg.audio_out_device = h->audio_out.c_str();
  cfg.enable_rig = enable_rig;
  cfg.rig_model = rig_model;
  cfg.rig_port = h->rig_port.c_str();
  cfg.rig_baud_rate = rig_baud;

  static const js8_bridge_callbacks_t cbs = {
      on_decoded, on_spectrum, on_started, on_finished, on_error, on_log, on_rig_state};
  h->bridge = js8_bridge_create(&cfg, &cbs, h);
  if (!h->bridge) {
    env->DeleteGlobalRef(h->sink);
    delete h;
    return 0;
  }
  return reinterpret_cast<jlong>(h);
}

JNIEXPORT jboolean JNICALL
Java_net_js8net_android_NativeBridge_start(JNIEnv*, jclass, jlong h) {
  return h && js8_bridge_start(H(h)->bridge);
}

JNIEXPORT void JNICALL
Java_net_js8net_android_NativeBridge_destroy(JNIEnv* env, jclass, jlong h) {
  if (!h) return;
  js8_bridge_stop(H(h)->bridge);
  js8_bridge_destroy(H(h)->bridge);
  env->DeleteGlobalRef(H(h)->sink);
  delete H(h);
}

JNIEXPORT void JNICALL
Java_net_js8net_android_NativeBridge_setTxReady(JNIEnv*, jclass, jlong h, jboolean ready) {
  if (h) js8_bridge_set_tx_ready(H(h)->bridge, ready);
}

JNIEXPORT jboolean JNICALL
Java_net_js8net_android_NativeBridge_transmit(JNIEnv* env, jclass, jlong h, jstring text,
    jstring my_call, jstring my_grid, jstring selected_call, jint submode, jdouble audio_freq_hz) {
  if (!h) return false;
  std::string t = str(env, text), c = str(env, my_call), g = str(env, my_grid), s = str(env, selected_call);
  js8_tx_message_t msg{};
  msg.text = t.c_str();
  msg.my_call = c.c_str();
  msg.my_grid = g.c_str();
  msg.selected_call = s.c_str();
  msg.submode = submode;
  msg.audio_frequency_hz = audio_freq_hz;
  msg.tx_delay_s = 0.0;
  msg.force_identify = false;
  msg.force_data = false;
  return js8_bridge_transmit_message(H(h)->bridge, &msg);
}

JNIEXPORT jboolean JNICALL
Java_net_js8net_android_NativeBridge_startTune(JNIEnv*, jclass, jlong h, jdouble audio_freq_hz, jint submode) {
  return h && js8_bridge_start_tune(H(h)->bridge, audio_freq_hz, submode, 0.0);
}

JNIEXPORT void JNICALL
Java_net_js8net_android_NativeBridge_stopTransmit(JNIEnv*, jclass, jlong h) {
  if (h) js8_bridge_stop_transmit(H(h)->bridge);
}

JNIEXPORT void JNICALL
Java_net_js8net_android_NativeBridge_setFrequency(JNIEnv*, jclass, jlong h, jlong hz) {
  if (h && hz > 0) js8_bridge_set_frequency(H(h)->bridge, static_cast<uint64_t>(hz));
}

JNIEXPORT void JNICALL
Java_net_js8net_android_NativeBridge_setSubmodes(JNIEnv*, jclass, jlong h, jint submodes) {
  if (h) js8_bridge_set_submodes(H(h)->bridge, submodes);
}

}  // extern "C"
