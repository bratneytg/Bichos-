"use strict";
// Nada de lo que llega de la red se inserta como HTML sin pasar por esc():
// los nombres de dispositivo los controla cualquiera que esté en el wifi.
const $ = (s) => document.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

let token = sessionStorage.getItem("bicho_token") || "";
let devices = [];
let ws = null;
let toastTimer = null;

function toast(msg) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 3000);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    ...opts,
    headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
  });
  if (res.status === 401) { showLogin("Token incorrecto"); throw new Error("no autorizado"); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

const act = (name, params = {}) => api("/api/actions/" + encodeURIComponent(name), { method: "POST", body: JSON.stringify(params) });
async function run(name, params, okMsg) {
  try { await act(name, params); toast(okMsg || "Hecho"); } catch (e) {
    toast(e.message.startsWith("acción desconocida")
      ? "Esa función necesita tener el router configurado ([router] en /etc/bicho/bicho.toml)"
      : "Error: " + e.message);
  }
}

// ---------------------------------------------------------------- login
function showLogin(error = "") {
  $("#loginError").textContent = error;
  if (!$("#login").open) $("#login").showModal();
}
$("#loginForm").addEventListener("submit", (e) => {
  token = $("#tokenInput").value.trim();
  sessionStorage.setItem("bicho_token", token);
  $("#tokenInput").value = "";
  start();
});
$("#logout").addEventListener("click", () => {
  sessionStorage.removeItem("bicho_token"); token = ""; if (ws) ws.close(); showLogin();
});

// ---------------------------------------------------------------- render
const KIND_ICON = {
  router: "📡", phone: "📱", android: "🤖", ios: "📱", pc: "💻", mac: "💻", linux: "🖥️", printer: "🖨️", tv: "📺", chromecast: "📺",
  airplay: "📺", camera: "📷", raspberry: "🍓", iot: "💡", homekit: "🏠", speaker: "🔊", console: "🎮",
};
const KIND_NAME = {
  router: "router", phone: "móvil", android: "dispositivo Android (móvil, TV, tablet...)", ios: "iPhone/iPad", pc: "PC", mac: "Mac", linux: "equipo Linux", printer: "impresora",
  tv: "televisor", chromecast: "Chromecast", airplay: "dispositivo AirPlay", camera: "cámara", raspberry: "Raspberry Pi",
  iot: "dispositivo IoT", homekit: "accesorio HomeKit", speaker: "altavoz", console: "consola",
};
let routerOn = false; // ¿hay un router configurado? (sin él no existen Cortar Internet ni el control del wifi)
let me = null; // MAC del dispositivo desde el que estás viendo el dashboard
let myIp = ""; // IP desde la que te ve Bicho (los mensajes para "este dispositivo" se reconocen por ella)
let features = { ntfy: false };

function renderDevices() {
  $("#devices").innerHTML = devices.map((d) => `
    <tr class="${d.mac === me ? "me" : ""}">
      <td><span class="dot ${d.online ? "on" : ""}" title="${d.online ? "en línea" : "sin conexión"}"></span></td>
      <td>${esc(KIND_ICON[d.kind] || "❔")} ${esc(d.display_name)}${d.mac === me ? '<span class="tag you">este dispositivo</span>' : ""}${d.agent ? '<span class="tag">agente</span>' : ""}${(d.tags || []).map((t) => `<span class="tag chip">${esc(t)}</span>`).join("")}${d.private_mac ? '<span class="tag">MAC privada</span>' : ""}</td>
      <td>${esc(d.ip)}</td>
      <td>${esc([KIND_NAME[d.kind] || d.kind, d.vendor].filter(Boolean).join(" · "))}</td>
      <td>${esc(d.owner)}</td>
      <td>${d.trusted ? "✔ de confianza" : '<span class="tag warn">desconocido</span>'}</td>
      <td>
        <button class="small ghost" data-op="info" data-mac="${esc(d.mac)}">Detalles</button>
        ${d.online ? `<button class="small" data-op="msg" data-mac="${esc(d.mac)}">Mensaje</button>` : ""}
        <button class="small ghost" data-op="trust" data-mac="${esc(d.mac)}">${d.trusted ? "Quitar confianza" : "Confiar"}</button>
        <button class="small ghost" data-op="rename" data-mac="${esc(d.mac)}">Renombrar</button>
        ${d.online ? "" : `<button class="small" data-op="wake" data-mac="${esc(d.mac)}">Encender</button>`}
        ${routerOn && d.online && d.ip ? `<button class="small danger" data-op="block" data-mac="${esc(d.mac)}">Cortar Internet</button>` : ""}
      </td>
    </tr>`).join("") || '<tr><td colspan="7" class="muted">Sin dispositivos todavía: el primer barrido tarda unos segundos.</td></tr>';
  const on = devices.filter((d) => d.online).length;
  $("#counts").textContent = `${on} en línea · ${devices.length} conocidos`;
}

// Ficha con todo lo que se sabe de un dispositivo, para poder reconocerlo
function showDetail(d) {
  const m = d.meta || {};
  const when = (t) => (t ? new Date(t * 1000).toLocaleString() : "—");
  const rows = [
    ["Nombre", d.display_name],
    ["Nombre que tú le diste", d.name],
    ["Nombre en la red", d.hostname],
    ["Nombre que anuncia", m.friendly],
    ["Modelo", m.model || (m.upnp && m.upnp.model)],
    ["Fabricante", d.vendor || (m.upnp && m.upnp.manufacturer)],
    ["Tipo (estimado)", KIND_NAME[d.kind] || d.kind],
    ["Persona", d.owner],
    ["IP", d.ip],
    ["MAC", d.mac],
    ["Conexión", m.iface === "wifi" ? "wifi" : m.iface === "lan" ? "cable" : ""],
    ["Servicios que anuncia", (m.services || []).join(", ")],
    ["Puertos abiertos", (m.ports || []).join(", ")],
    ["Detectado por", (d.sources || []).join(", ")],
    ["Primera vez visto", when(d.first_seen)],
    ["Última vez visto", when(d.last_seen)],
    ["Estado", d.online ? "en línea" : "sin conexión"],
    ["De confianza", d.trusted ? "sí" : "no"],
  ].filter(([, v]) => v);
  let html = `<h2>${esc(KIND_ICON[d.kind] || "❔")} ${esc(d.display_name)}</h2><dl>${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>`;
  if (d.private_mac) {
    html += '<p class="muted">Esta MAC es <b>aleatoria</b>: el móvil o el PC genera una distinta para cada red wifi, por eso no se reconoce el fabricante. Para ver cuál usa tu aparato en esta red, mira en sus ajustes de wifi (dirección MAC privada o "usar MAC del dispositivo"). Si lo reconoces, pulsa Renombrar y Confiar.</p>';
  }
  if (d.channels && d.channels.length) html += `<p class="muted">Mensajes: se le puede avisar por ${esc(d.channels.map((c) => CHANNEL_NAME[c] || c).join(", "))}.</p>`;
  else html += '<p class="muted">Mensajes: ahora mismo no hay forma de avisarle (abre Bicho en ese aparato, instala bicho-agent o vincula ntfy).</p>';
  html += `<div class="detail-actions" data-mac="${esc(d.mac)}">
    ${d.online ? '<button class="small" data-dop="msg">Enviar mensaje</button><button class="small" data-dop="ring">Hacer sonar</button>' : ""}
    <button class="small ghost" data-dop="ping">Ping</button>
    <button class="small ghost" data-dop="ports">Puertos</button>
    <button class="small ghost" data-dop="owner">Persona</button>
    <button class="small ghost" data-dop="tags">Etiquetas</button>
    ${features.ntfy ? '<button class="small ghost" data-dop="pair">Vincular ntfy</button>' : ""}
  </div><pre id="detailOut" hidden></pre><div id="detailHistory" class="muted">Cargando historial…</div>`;
  html += '<form method="dialog"><button>Cerrar</button></form>';
  $("#detail").innerHTML = html;
  $("#detail").showModal();
  loadHistory(d);
}
const CHANNEL_NAME = { agent: "bicho-agent", screen: "el dashboard abierto", ntfy: "ntfy" };

async function loadHistory(d) {
  const box = $("#detailHistory");
  try {
    const h = (await act("device.history", { device: d.mac, hours: 24 })).result;
    const peak = Math.max(...h.hourly, 1);
    const fmt = (t) => new Date(t * 1000).toLocaleString([], { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
    box.className = "";
    box.innerHTML = `<h3>Historial</h3>
      <p>Conectado el <b>${esc(h.uptime_pct)}%</b> de las últimas 24 h · ${esc(h.connections)} conexión(es) en los últimos 7 días.</p>
      <div class="hours" title="Porcentaje del tiempo conectado a cada hora del día (7 días)">${h.hourly.map((v, i) => `<span data-h="${Math.max(4, Math.round(100 * v / peak))}" title="${i}:00 · ${v}%"></span>`).join("")}</div>
      <div class="hours-axis"><span>0 h</span><span>6 h</span><span>12 h</span><span>18 h</span><span>24 h</span></div>
      <ul class="plain">${h.sessions.slice(0, 6).map((s) => `<li>${esc(fmt(s.start))} → ${s.end ? esc(fmt(s.end)) : "ahora"}</li>`).join("")}</ul>`;
    // la política CSP no admite style="..." en el HTML: la altura se asigna desde JS
    box.querySelectorAll(".hours span").forEach((el) => { el.style.height = el.dataset.h + "%"; });
  } catch (e) { box.textContent = ""; }
}

$("#detail").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-dop]");
  if (!btn) return;
  const mac = btn.closest("[data-mac]").dataset.mac;
  const dev = devices.find((x) => x.mac === mac);
  if (!dev) return;
  const out = $("#detailOut");
  const show = (text) => { out.hidden = false; out.textContent = text; };
  const op = btn.dataset.dop;
  try {
    if (op === "msg") { await sendTo(dev); }
    else if (op === "ring") { const r = (await act("message.ring", { to: dev.mac })).result; show(r.found ? "Sonando…" : "No hay forma de hacerlo sonar: necesita bicho-agent o el dashboard abierto."); }
    else if (op === "ping") {
      show("Haciendo ping…");
      const r = (await act("tool.ping", { target: dev.mac })).result;
      show(r.received ? `${r.received}/${r.sent} respuestas · mín ${r.min_ms} ms · media ${r.avg_ms} ms · máx ${r.max_ms} ms` : "Sin respuesta (puede estar bloqueando ping).");
    } else if (op === "ports") {
      show("Escaneando puertos frecuentes…");
      const r = (await act("tool.ports", { target: dev.mac })).result;
      show(r.open.length ? r.open.map((p) => `${p.port}  ${p.service}${p.warning ? "  ⚠ " + p.warning : ""}`).join("\n") : `Ninguno de los ${r.scanned} puertos frecuentes está abierto.`);
    } else if (op === "owner") {
      const name = prompt("¿De quién es este dispositivo? (vacío para quitarlo)", dev.owner || "");
      if (name !== null) { await act("device.update", { device: dev.mac, owner: name }); toast("Guardado"); loadDevices(); loadPeople(); }
    } else if (op === "tags") {
      const raw = prompt("Etiquetas separadas por comas (p. ej. niños, salón)", (dev.tags || []).join(", "));
      if (raw !== null) { await act("device.update", { device: dev.mac, tags: raw.split(",").map((t) => t.trim()).filter(Boolean).slice(0, 10) }); toast("Guardado"); loadDevices(); loadRecipients(); }
    } else if (op === "pair") {
      const r = (await act("message.pair", { device: dev.mac })).result;
      show(r.howto);
    }
  } catch (err) { show("Error: " + err.message); }
});

// Enviar un mensaje a un dispositivo concreto
async function sendTo(dev) {
  const text = prompt(`Mensaje para ${dev.display_name}:`);
  if (!text) return;
  await sendMessage(dev.mac, text, false, 0);
}

async function sendMessage(to, text, urgent, delay) {
  const sender = (devices.find((d) => d.mac === me) || {}).display_name || "Dashboard";
  try {
    if (delay > 0) {
      await act("reminder.add", { text, minutes: delay, to, sender });
      toast(`Programado dentro de ${delay} min`);
    } else {
      const r = (await act("message.send", { to, text, sender, priority: urgent ? "urgent" : "default" })).result;
      const n = r.delivered.length + (r.extra_screens || 0);
      if (n) toast(`Entregado a ${n}` + (r.failed.length ? ` · no llegó a: ${r.failed.join(", ")}` : ""));
      else toast("No llegó a nadie: " + (r.failed.join(", ") || "sin destinatarios") + " (necesitan el dashboard abierto, bicho-agent o ntfy)");
    }
    loadMessages(); loadReminders();
  } catch (e) { toast("Error: " + e.message); }
}

async function loadWhoami() {
  try { const w = await api("/api/whoami"); me = w.mac; myIp = w.ip; } catch (e) { me = null; }
}

$("#devices").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-op]");
  if (!btn) return;
  const dev = devices.find((d) => d.mac === btn.dataset.mac);
  if (!dev) return;
  const op = btn.dataset.op;
  if (op === "info") return showDetail(dev);
  if (op === "msg") return sendTo(dev);
  if (op === "trust") await run("device.update", { device: dev.mac, trusted: !dev.trusted }, "Actualizado");
  else if (op === "rename") {
    const name = prompt("Nombre para " + dev.display_name, dev.name || "");
    if (name !== null) await run("device.update", { device: dev.mac, name }, "Renombrado");
  } else if (op === "wake") await run("wol.wake", { device: dev.mac }, "Paquete Wake-on-LAN enviado");
  else if (op === "block" && confirm(`¿Cortar el acceso a Internet de ${dev.display_name}?`)) await run("device.block", { device: dev.mac }, "Bloqueado");
  loadDevices();
});

async function loadDevices() { devices = await api("/api/devices"); renderDevices(); loadRecipients(); }

async function loadWifi() {
  const box = $("#wifi");
  try {
    const nets = (await act("wifi.status")).result;
    box.className = "";
    box.innerHTML = nets.map((n) => `
      <div class="net">
        <span>${esc(n.ssid || "red " + n.id)}${n.guest ? '<span class="tag">invitados</span>' : ""}</span>
        <button class="switch ${n.enabled ? "on" : ""}" data-id="${esc(n.id)}" data-on="${n.enabled}" aria-label="activar o desactivar"></button>
      </div>`).join("") || "Sin redes";
  } catch (e) {
    box.className = "muted";
    box.textContent = "Router no configurado (ver [router] en bicho.toml).";
  }
}
$("#wifi").addEventListener("click", async (e) => {
  const sw = e.target.closest(".switch");
  if (!sw) return;
  await run(sw.dataset.on === "true" ? "wifi.disable" : "wifi.enable", { network: sw.dataset.id }, "Wifi actualizado");
  loadWifi();
});

let agents = [];
function renderAgents() {
  $("#agents").textContent = agents.length ? agents.map((a) => a.name).join(", ") + " con bicho-agent conectado(s)." : "Ningún bicho-agent conectado (opcional: para PCs y Termux).";
}
async function loadAgents() { agents = await api("/api/agents"); renderAgents(); }

// Destinatarios: todos los conectados, personas, etiquetas y cada dispositivo
async function loadRecipients() {
  const sel = $("#msgTo"), cur = sel.value;
  const people = new Set(devices.map((d) => d.owner).filter(Boolean));
  const tags = new Set(devices.flatMap((d) => d.tags || []));
  const opt = (v, t) => `<option value="${esc(v)}">${esc(t)}</option>`;
  sel.innerHTML = opt("online", "Todos los que estén en línea") + opt("all", "Todos los dispositivos")
    + [...people].map((p) => opt("owner:" + p, "👤 " + p)).join("")
    + [...tags].map((t) => opt("tag:" + t, "🏷 " + t)).join("")
    + devices.map((d) => opt(d.mac, (d.online ? "● " : "○ ") + d.display_name)).join("");
  if ([...sel.options].some((o) => o.value === cur)) sel.value = cur;
}

$("#msgForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = $("#msgText").value.trim();
  if (!text) return;
  await sendMessage($("#msgTo").value || "online", text, $("#msgUrgent").checked, Number($("#msgDelay").value) || 0);
  $("#msgText").value = "";
});

async function loadMessages() {
  const log = await api("/api/messages?limit=15");
  const when = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  $("#msgLog").innerHTML = log.map((m) => {
    const d = m.data || {};
    return m.topic === "message.received"
      ? `<li>${esc(when(m.ts))} ← <b>${esc(d.from)}</b>: ${esc(d.text)}</li>`
      : `<li>${esc(when(m.ts))} → <b>${esc(d.to)}</b>: ${esc(d.text)} <span class="muted">(${esc(d.delivered)} entregado${d.failed ? ", " + esc(d.failed) + " sin entregar" : ""})</span></li>`;
  }).join("") || '<li class="muted">Todavía no hay mensajes.</li>';
}

async function loadReminders() {
  try {
    const items = (await act("reminder.list")).result;
    const fmt = (t) => new Date(t * 1000).toLocaleString([], { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
    $("#reminders").innerHTML = items.map((r) => `<li>${esc(fmt(r.due))}${r.repeat ? " 🔁" : ""} → ${esc(r.to)}: ${esc(r.text)} <button class="small ghost" data-cancel="${esc(r.id)}">✕</button></li>`).join("") || "<li>Nada programado.</li>";
  } catch (e) { $("#reminders").innerHTML = ""; }
}
$("#reminders").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-cancel]");
  if (b) { await run("reminder.cancel", { id: b.dataset.cancel }, "Cancelado"); loadReminders(); }
});

// ¿Quién está en casa?
async function loadPeople() {
  const box = $("#people");
  try {
    const who = (await act("presence.who")).result;
    const names = Object.keys(who);
    box.className = names.length ? "" : "muted";
    box.innerHTML = names.map((p) => `<div class="person"><span class="dot ${who[p].home ? "on" : ""}"></span><span class="who"><b>${esc(p)}</b> <span class="muted">${esc(who[p].devices.join(", "))}</span></span><span class="tag">${who[p].home ? "en casa" : "fuera"}</span></div>`).join("")
      || "Asigna una persona a un dispositivo (Detalles → Persona) y aquí verás quién está en casa.";
  } catch (e) { box.textContent = ""; }
}

async function loadScenes() {
  try {
    const list = (await act("scene.list")).result;
    $("#scenesCard").hidden = !list.length;
    $("#scenes").innerHTML = list.map((s) => `<button class="scene-btn" data-scene="${esc(s.name)}">${esc(s.icon)} ${esc(s.name)}</button>`).join("");
  } catch (e) { $("#scenesCard").hidden = true; }
}
$("#scenes").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-scene]");
  if (!b) return;
  try {
    const r = (await act("scene.run", { name: b.dataset.scene })).result;
    const bad = r.results.filter((x) => !x.ok).length;
    toast(bad ? `${r.scene}: ${bad} paso(s) fallaron` : `${r.scene}: hecho`);
  } catch (err) { toast("Error: " + err.message); }
});

async function loadDigest() {
  try { $("#digest").textContent = (await act("digest.now")).result.text; } catch (e) { $("#digest").textContent = ""; }
}
$("#digestBtn").addEventListener("click", loadDigest);

$("#scan").addEventListener("click", () => run("discovery.scan", {}, "Escaneo completado").then(loadDevices));

// ---------------------------------------------------------------- eventos en vivo
function addEvent(ev) {
  if (["net.health", "agent.telemetry", "action.called"].includes(ev.topic)) return;
  const li = document.createElement("li");
  const time = new Date(ev.ts * 1000).toLocaleTimeString();
  const d = ev.data || {};
  const text = d.display_name || d.name || d.person || d.text || d.title || d.reason || d.network || "";
  li.innerHTML = `<span class="t">${esc(time)}</span><span class="k">${esc(ev.topic)}</span>${esc(text)}`;
  $("#events").prepend(li);
  while ($("#events").children.length > 150) $("#events").lastChild.remove();
}

// ---------------------------------------------------------------- avisos del navegador (solo con HTTPS)
const canNotify = "Notification" in window && window.isSecureContext;
function refreshNotifButton() {
  const b = $("#notif");
  b.hidden = !canNotify || Notification.permission === "granted" || Notification.permission === "denied";
}
$("#notif").addEventListener("click", async () => { await Notification.requestPermission(); refreshNotifButton(); });
function browserNotify(title, body) {
  if (canNotify && Notification.permission === "granted" && document.hidden) new Notification(title, { body, icon: "/static/icon-192.png" });
}
// ---------------------------------------------------------------- mensajes que llegan a ESTE dispositivo
const seenMsgs = new Set();
let audio = null, ringTimer = null, ringStop = null;

function beep(freq, ms) {
  try {
    audio = audio || new (window.AudioContext || window.webkitAudioContext)();
    if (audio.state === "suspended") audio.resume();
    const o = audio.createOscillator(), g = audio.createGain();
    o.frequency.value = freq; g.gain.value = 0.25;
    o.connect(g); g.connect(audio.destination);
    o.start(); o.stop(audio.currentTime + ms / 1000);
  } catch (e) { /* sin audio permitido: queda el aviso visual */ }
}

function showIncoming(d) {
  if (seenMsgs.has(d.id)) return;
  seenMsgs.add(d.id);
  $("#inTitle").textContent = d.title;
  $("#inText").textContent = d.text;
  $("#incoming").classList.toggle("urgent", d.priority === "urgent");
  if (!$("#incoming").open) $("#incoming").showModal();
  if (navigator.vibrate) navigator.vibrate(d.priority === "urgent" ? [300, 100, 300, 100, 300] : [200]);
  beep(d.priority === "urgent" ? 880 : 660, 250);
  if (document.hidden) systemNotify(d.title, d.text);
}

function startRing(d) {
  if (seenMsgs.has(d.id)) return;
  seenMsgs.add(d.id);
  stopRing();
  $("#ring").hidden = false;
  let high = false;
  ringTimer = setInterval(() => { high = !high; beep(high ? 880 : 620, 350); if (navigator.vibrate) navigator.vibrate(300); }, 450);
  ringStop = setTimeout(stopRing, Math.min(Number(d.seconds) || 20, 120) * 1000);
  if (document.hidden) systemNotify("Aquí estoy", "Alguien te está buscando");
}
function stopRing() {
  clearInterval(ringTimer); clearTimeout(ringStop);
  $("#ring").hidden = true;
  if (navigator.vibrate) navigator.vibrate(0);
}
$("#ringStop").addEventListener("click", stopRing);

function forMe(d) { return d.ip === "*" || (myIp && d.ip === myIp); }

// Aviso del sistema: por el service worker (funciona mejor en el móvil instalado) o directamente
async function systemNotify(title, body) {
  if (!canNotify || Notification.permission !== "granted") return;
  try {
    const reg = await navigator.serviceWorker.ready;
    await reg.showNotification(title, { body, icon: "/static/icon-192.png", tag: "bicho-msg", renotify: true, vibrate: [200, 100, 200] });
  } catch (e) { new Notification(title, { body, icon: "/static/icon-192.png" }); }
}

const ALERTS = { "device.new": "Dispositivo nuevo", "net.down": "Internet caído", "net.up": "Internet restablecido", "person.arrived": "Alguien llegó", "person.left": "Alguien salió",
  "device.ports_opened": "Un dispositivo abrió un puerto nuevo", "net.gateway_changed": "Posible suplantación del router" };

function onEvent(ev) {
  if (ev.topic === "screen.message") { if (forMe(ev.data)) showIncoming(ev.data); return; }
  if (ev.topic === "screen.ring") { if (forMe(ev.data)) startRing(ev.data); return; }
  addEvent(ev);
  if (ALERTS[ev.topic] && !(ev.topic === "device.new" && ev.data.baseline)) {
    browserNotify(ALERTS[ev.topic], ev.data.display_name || ev.data.person || ev.data.reason || "");
  }
  if (ev.topic === "net.health") {
    const ok = ev.data.internet;
    const el = $("#net");
    el.className = "pill " + (ok ? "ok" : "bad");
    el.textContent = ok ? `Internet ${ev.data.internet_ms ?? "?"} ms` : "Sin Internet";
  } else if (ev.topic.startsWith("device.") || ev.topic.startsWith("agent.") && ev.topic !== "agent.telemetry") {
    loadDevices(); loadAgents(); loadPeople();
  } else if (ev.topic === "wifi.changed") loadWifi();
  else if (ev.topic.startsWith("person.") || ev.topic.startsWith("home.")) { toast(ev.topic + ": " + (ev.data.person || "")); loadPeople(); }
  if (ev.topic === "message.sent" || ev.topic === "message.received") loadMessages();
  if (ev.topic === "message.received") toast((ev.data.from || "?") + ": " + (ev.data.text || ""));
  if (ev.topic.startsWith("reminder.")) loadReminders();
}

function connect() {
  if (ws) ws.close();
  ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
  ws.onopen = () => ws.send(JSON.stringify({ type: "auth", token }));
  ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.type === "event") onEvent(d); };
  ws.onclose = (e) => {
    if (e.code === 4401) return showLogin("Token incorrecto");
    if (token) setTimeout(connect, 3000);
  };
}

async function start() {
  if (!token) return showLogin();
  try {
    const st = await api("/api/status");
    routerOn = !!(st.plugin_info && st.plugin_info.router && st.plugin_info.router.kind !== "none");
    features.ntfy = !!(st.plugin_info && st.plugin_info.messaging && st.plugin_info.messaging.ntfy);
    if ($("#login").open) $("#login").close();
    await loadWhoami();
    await Promise.all([loadDevices(), loadWifi(), loadAgents(), loadPeople(), loadScenes(), loadMessages(), loadReminders(), loadDigest()]);
    (await api("/api/events?limit=40")).reverse().forEach(addEvent);
    connect();
  } catch (e) { /* api() ya muestra el login si el token es incorrecto */ }
}
refreshNotifButton();
start();

if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("/sw.js").catch(() => { /* sin HTTPS no hay service worker: la web sigue funcionando */ });
}
