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

function renderDevices() {
  $("#devices").innerHTML = devices.map((d) => `
    <tr class="${d.mac === me ? "me" : ""}">
      <td><span class="dot ${d.online ? "on" : ""}" title="${d.online ? "en línea" : "sin conexión"}"></span></td>
      <td>${esc(KIND_ICON[d.kind] || "❔")} ${esc(d.display_name)}${d.mac === me ? '<span class="tag you">este dispositivo</span>' : ""}${d.agent ? '<span class="tag">agente</span>' : ""}${d.private_mac ? '<span class="tag">MAC privada</span>' : ""}</td>
      <td>${esc(d.ip)}</td>
      <td>${esc([KIND_NAME[d.kind] || d.kind, d.vendor].filter(Boolean).join(" · "))}</td>
      <td>${esc(d.owner)}</td>
      <td>${d.trusted ? "✔ de confianza" : '<span class="tag warn">desconocido</span>'}</td>
      <td>
        <button class="small ghost" data-op="info" data-mac="${esc(d.mac)}">Detalles</button>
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
  html += '<form method="dialog"><button>Cerrar</button></form>';
  $("#detail").innerHTML = html;
  $("#detail").showModal();
}

async function loadWhoami() {
  try { me = (await api("/api/whoami")).mac; } catch (e) { me = null; }
}

$("#devices").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-op]");
  if (!btn) return;
  const dev = devices.find((d) => d.mac === btn.dataset.mac);
  if (!dev) return;
  const op = btn.dataset.op;
  if (op === "info") return showDetail(dev);
  if (op === "trust") await run("device.update", { device: dev.mac, trusted: !dev.trusted }, "Actualizado");
  else if (op === "rename") {
    const name = prompt("Nombre para " + dev.display_name, dev.name || "");
    if (name !== null) await run("device.update", { device: dev.mac, name }, "Renombrado");
  } else if (op === "wake") await run("wol.wake", { device: dev.mac }, "Paquete Wake-on-LAN enviado");
  else if (op === "block" && confirm(`¿Cortar el acceso a Internet de ${dev.display_name}?`)) await run("device.block", { device: dev.mac }, "Bloqueado");
  loadDevices();
});

async function loadDevices() { devices = await api("/api/devices"); renderDevices(); renderAgentSelect(); }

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
function renderAgentSelect() {
  const sel = $("#msgTo"), cur = sel.value;
  sel.innerHTML = '<option value="">Todos los agentes</option>' + agents.map((a) => `<option value="${esc(a.id)}">${esc(a.name)}</option>`).join("");
  sel.value = cur;
  $("#agents").textContent = agents.length ? agents.map((a) => a.name).join(", ") + " conectado(s)" : "Ningún agente conectado. Ejecuta bicho-agent en un PC o móvil.";
}
async function loadAgents() { agents = await api("/api/agents"); renderAgentSelect(); }

$("#msgForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const r = await api("/api/messages", { method: "POST", body: JSON.stringify({ text: $("#msgText").value, to: $("#msgTo").value || null }) });
    toast(`Entregado a ${r.delivered} agente(s)`);
    $("#msgText").value = "";
  } catch (err) { toast("Error: " + err.message); }
});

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
const ALERTS = { "device.new": "Dispositivo nuevo", "net.down": "Internet caído", "net.up": "Internet restablecido", "person.arrived": "Alguien llegó", "person.left": "Alguien salió" };

function onEvent(ev) {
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
    loadDevices(); loadAgents();
  } else if (ev.topic === "wifi.changed") loadWifi();
  else if (ev.topic.startsWith("person.") || ev.topic.startsWith("home.")) toast(ev.topic + ": " + (ev.data.person || ""));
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
    if ($("#login").open) $("#login").close();
    await loadWhoami();
    await Promise.all([loadDevices(), loadWifi(), loadAgents()]);
    (await api("/api/events?limit=40")).reverse().forEach(addEvent);
    connect();
  } catch (e) { /* api() ya muestra el login si el token es incorrecto */ }
}
refreshNotifButton();
start();

if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("/sw.js").catch(() => { /* sin HTTPS no hay service worker: la web sigue funcionando */ });
}
