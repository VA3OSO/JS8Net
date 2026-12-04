// JS8Net loader: loads first, starts a client in the frame, installs theme
// zips, shows the theme manager, and puts a small overlay button on the client.
(() => {
  const $ = (id) => document.getElementById(id);
  const LAST = "js8net.lastTheme";
  const OVY = "js8net.overlayY";

  let themes = [];
  let running = null;   // id of the client loaded in the frame

  const byId = (id) => themes.find((t) => t.id === id);
  const lastId = () => (byId(localStorage.getItem(LAST)) ? localStorage.getItem(LAST) : "default");

  async function loadThemes() {
    const r = await fetch("/api/themes", { cache: "no-store" });
    themes = await r.json();
    renderIntro();
    renderCards();
  }

  function renderIntro() {
    const t = byId(lastId());
    $("btn-start").textContent = `Start ${t ? t.name : "Default"}`;
    $("last").textContent = localStorage.getItem(LAST) ? `Last used: ${t.name}` : "Default client";
  }

  function esc(s) {
    return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  }

  function renderCards() {
    $("cards").innerHTML = themes.map((t) => {
      const shots = t.screenshots.length
        ? `<div class="shots">${t.screenshots.map((s) => `<img src="${esc(s)}" alt="" loading="lazy">`).join("")}</div>`
        : `<div class="noshot">No screenshot</div>`;
      return `<button class="theme${t.id === running ? " current" : ""}" data-id="${esc(t.id)}">
        ${shots}
        <div class="info">
          <p class="name">${esc(t.name)}${t.version ? ` <span class="author">${esc(t.version)}</span>` : ""}</p>
          <p class="desc">${esc(t.description)}</p>
          <p class="author">${esc(t.author)}</p>
        </div></button>`;
    }).join("");
  }

  function showLoader(view) {
    $("intro").hidden = view !== "intro";
    $("manager").hidden = view !== "manager";
    $("radio").hidden = view !== "radio";
    $("settings").hidden = view !== "settings";
    $("loader").classList.toggle("over-client", !!running);
    $("loader").hidden = false;
    $("ov").hidden = true;
    if (view === "manager") renderCards();
  }

  function hideLoader() {
    $("loader").hidden = true;
    $("ov").hidden = !running;
  }

  function start(id) {
    const t = byId(id) || byId("default");
    localStorage.setItem(LAST, t.id);
    if (running !== t.id) {
      $("client").src = `/themes/${encodeURIComponent(t.id)}/${t.entry}`;
      running = t.id;
    }
    $("client").hidden = false;
    renderIntro();
    hideLoader();
  }

  function message(text, isError) {
    const m = $("msg");
    m.textContent = text;
    m.classList.toggle("err", !!isError);
    m.hidden = !text;
  }

  async function installZip(file) {
    message(`Installing ${file.name}…`);
    const fd = new FormData();
    fd.append("file", file);
    try {
      const r = await fetch("/api/themes", { method: "POST", body: fd });
      const j = await r.json();
      if (!j.ok) return message(j.message || "Install failed.", true);
      await loadThemes();
      message("");
      showLoader("manager");
    } catch (e) {
      message("Install failed: the server did not answer.", true);
    }
  }

  // ---------- Radio: the server's rig and audio settings ----------
  let rigModels = [];

  function radioMessage(text, isError) {
    const m = $("r-msg");
    m.textContent = text;
    m.classList.toggle("err", !!isError);
    m.hidden = !text;
  }

  function renderRigModels(filter, selected) {
    const q = (filter || "").toLowerCase().trim();
    const list = q ? rigModels.filter((r) => `${r.id} ${r.mfg} ${r.model}`.toLowerCase().includes(q)) : rigModels;
    $("r-rig-model").innerHTML = list.map((r) =>
      `<option value="${r.id}"${r.id === selected ? " selected" : ""}>${esc(r.mfg)} ${esc(r.model)}</option>`).join("");
  }

  function fillAudio(id, list, current) {
    $(id).innerHTML = `<option value="">System default</option>` + (list || []).map((d) =>
      `<option value="${esc(d.name)}"${d.name === current ? " selected" : ""}>${esc(d.name)}</option>`).join("");
  }

  async function openRadio() {
    showLoader("radio");
    radioMessage("Reading the server's settings…");
    try {
      const [dr, cr] = await Promise.all([fetch("/api/devices", { cache: "no-store" }), fetch("/api/config", { cache: "no-store" })]);
      const devs = await dr.json(), cfg = await cr.json();
      rigModels = devs.rig_models || [];
      $("r-rig-filter").value = "";
      renderRigModels("", Number(cfg.rig_model));
      $("r-ports").innerHTML = (devs.serial_ports || []).map((p) => `<option value="${esc(p)}">`).join("");
      fillAudio("r-audio-in", devs.audio_in, cfg.audio_in);
      fillAudio("r-audio-out", devs.audio_out, cfg.audio_out);
      $("r-enable-rig").checked = !!cfg.enable_rig;
      $("r-rig-port").value = cfg.rig_port || "";
      $("r-rig-baud").value = String(cfg.rig_baud || 38400);
      $("r-enable-audio").checked = !!cfg.enable_audio;
      radioMessage("");
    } catch (e) {
      radioMessage("Could not read the settings from the server.", true);
    }
  }

  async function saveRadio(e) {
    e.preventDefault();
    radioMessage("Saving… the server restarts its radio connection.");
    $("r-save").disabled = true;
    const patch = {
      enable_rig: $("r-enable-rig").checked,
      rig_model: Number($("r-rig-model").value || 2),
      rig_port: $("r-rig-port").value.trim(),
      rig_baud: Number($("r-rig-baud").value || 38400),
      enable_audio: $("r-enable-audio").checked,
      audio_in: $("r-audio-in").value,
      audio_out: $("r-audio-out").value,
    };
    // The server answers the save at once and reports rig or audio failures a moment later on its
    // live connection, so listen there for a few seconds after saving.
    const errors = [];
    let ws = null;
    try {
      ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
      ws.onmessage = (m) => { try { const ev = JSON.parse(m.data); if (ev.type === "error") errors.push(ev.message); } catch (_) {} };
      await new Promise((res) => { ws.onopen = res; ws.onerror = res; setTimeout(res, 2000); });
    } catch (_) { ws = null; }
    try {
      const r = await fetch("/api/config", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(patch) });
      const j = await r.json();
      if (!j.ok) errors.push(j.message);
      radioMessage("Saved. Checking the radio connection…");
      await new Promise((res) => setTimeout(res, 3000));
      // Hamlib errors carry its whole trace; keep the line that names the problem
      const short = (msg) => {
        const lines = String(msg || "").split("\n").map((l) => l.trim()).filter(Boolean);
        const hit = lines.find((l) => !/lookup/i.test(l) && /does not exist|denied|refused|timed? ?out|not found|busy|in use/i.test(l));
        return (hit || lines[lines.length - 1] || "").replace(/^\w+_open:\s*/, "");
      };
      const said = [...new Set(errors.map(short))];
      radioMessage(said.length ? `Saved, but: ${said.join(". ")}` : "Saved. No errors from the server.", said.length > 0);
    } catch (err) {
      radioMessage("Not saved: the server did not answer.", true);
    }
    if (ws) ws.close();
    $("r-save").disabled = false;
  }

  $("r-rig-filter").oninput = () => renderRigModels($("r-rig-filter").value, Number($("r-rig-model").value));
  $("radio-form").onsubmit = saveRadio;

  // ---------- Settings: the station (callsign, grid, groups, messages), kept by the server ----------
  // Saving these does not restart the radio.
  const STATION_FIELDS = { "s-callsign": "callsign", "s-grid": "grid", "s-groups": "groups", "s-cq": "cq_message",
    "s-reply": "reply_message", "s-info": "station_info", "s-status": "station_status" };

  function settingsMessage(text, isError) {
    const m = $("s-msg");
    m.textContent = text;
    m.classList.toggle("err", !!isError);
    m.hidden = !text;
  }

  async function openSettings() {
    showLoader("settings");
    settingsMessage("Reading the server's settings…");
    try {
      const cfg = await (await fetch("/api/config", { cache: "no-store" })).json();
      for (const [id, key] of Object.entries(STATION_FIELDS)) $(id).value = cfg[key] ?? "";
      settingsMessage("");
    } catch (e) {
      settingsMessage("Could not read the settings from the server.", true);
    }
  }

  async function saveSettings(e) {
    e.preventDefault();
    const patch = {};
    for (const [id, key] of Object.entries(STATION_FIELDS)) patch[key] = $(id).value.trim().toUpperCase();
    if (!/^[A-Z0-9/]{3,12}$/.test(patch.callsign) || !/[0-9]/.test(patch.callsign) || !/[A-Z]/.test(patch.callsign))
      return settingsMessage("My Callsign must be like VA3OSO.", true);
    if (!/^[A-R]{2}[0-9]{2}([A-X]{2})?$/.test(patch.grid))
      return settingsMessage("My Maidenhead Grid Locator must be 4 or 6 characters, like EN94 or EN94MN.", true);
    $("s-save").disabled = true;
    settingsMessage("Saving…");
    try {
      const j = await (await fetch("/api/config", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(patch) })).json();
      settingsMessage(j.ok ? "Saved." : `Not saved: ${j.message}`, !j.ok);
    } catch (err) {
      settingsMessage("Not saved: the server did not answer.", true);
    }
    $("s-save").disabled = false;
  }

  $("settings-form").onsubmit = saveSettings;

  // Restart radio: the server stops and starts the audio and the rig link with the saved settings.
  $("s-restart").onclick = async () => {
    $("s-restart").disabled = true;
    settingsMessage("Restarting the radio…");
    try {
      const res = await (await fetch("/api/restart_radio", { method: "POST" })).json();
      if (res.ok) settingsMessage("Radio restarted.");
      else settingsMessage(`Radio did not restart: ${res.message}`, true);
    } catch {
      settingsMessage("Radio did not restart: the server did not answer.", true);
    }
    $("s-restart").disabled = false;
  };

  // ---------- buttons ----------
  $("btn-start").onclick = () => start(lastId());
  $("btn-load").onclick = () => { message(""); $("zip").value = ""; $("zip").click(); };
  $("zip").onchange = () => { const f = $("zip").files[0]; if (f) installZip(f); };
  $("btn-manager").onclick = () => { message(""); showLoader("manager"); };
  $("btn-back").onclick = () => showLoader("intro");
  $("btn-radio").onclick = () => { message(""); openRadio(); };
  $("btn-radio-back").onclick = () => showLoader("intro");
  $("btn-settings").onclick = () => { message(""); openSettings(); };
  $("btn-settings-back").onclick = () => showLoader("intro");
  $("cards").onclick = (e) => {
    const card = e.target.closest(".theme");
    if (card) start(card.dataset.id);
  };
  // Clicking the dimmed area around the intro returns to the running client.
  $("loader").onclick = (e) => { if (e.target === $("loader") && running) hideLoader(); };

  // ---------- overlay button: tap opens the loader, drag moves it up/down ----------
  const ov = $("ov");
  const savedY = parseFloat(localStorage.getItem(OVY));
  if (!Number.isNaN(savedY)) ov.style.top = `${savedY}%`;
  let drag = null;
  ov.addEventListener("pointerdown", (e) => {
    drag = { y0: e.clientY, top0: ov.getBoundingClientRect().top, moved: false };
    ov.setPointerCapture(e.pointerId);
  });
  ov.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const dy = e.clientY - drag.y0;
    if (Math.abs(dy) > 4) drag.moved = true;
    if (!drag.moved) return;
    const h = ov.offsetHeight;
    const top = Math.min(Math.max(drag.top0 + dy, 0), innerHeight - h);
    ov.style.top = `${((top + h / 2) / innerHeight) * 100}%`;
  });
  ov.addEventListener("pointerup", () => {
    if (!drag) return;
    if (drag.moved) localStorage.setItem(OVY, parseFloat(ov.style.top));
    else showLoader("intro");
    drag = null;
  });

  loadThemes().then(() => showLoader("intro")).catch(() => {
    $("btn-start").textContent = "Start Default";
    message("Could not read the theme list from the server.", true);
  });
})();
