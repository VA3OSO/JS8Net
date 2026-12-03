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

  // ---------- buttons ----------
  $("btn-start").onclick = () => start(lastId());
  $("btn-load").onclick = () => { message(""); $("zip").value = ""; $("zip").click(); };
  $("zip").onchange = () => { const f = $("zip").files[0]; if (f) installZip(f); };
  $("btn-manager").onclick = () => { message(""); showLoader("manager"); };
  $("btn-back").onclick = () => showLoader("intro");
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
