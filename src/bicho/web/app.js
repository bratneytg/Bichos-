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
  try { await act(name, params); toast(okMsg || "Hecho"); } catch (e) { toast("Error: " + e.message); }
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
function renderDevices() {
  $("#devices").innerHTML = devices.map((d) => `
    <tr>
      <td><span class="dot ${d.online ? "on" : ""}" title="${d.online ? "en línea" : "sin conexión"}"></span></td>
      <td>${esc(d.display_name)}${d.agent ? '<span class="tag">agente</span>' : ""}${d.private_mac ? '<span class="tag">MAC privada</span>' : ""}</td>
      <td>${esc(d.ip)}</td>
      <td>${esc([d.kind, d.vendor].filter(Boolean).join(" · "))}</td>
      <td>${esc(d.owner)}</td>
      <td>${d.trusted ? "✔ de confianza" : '<span class="tag warn">desconocido</span>'}</td>
      <td>
        <button class="small ghost" data-op="trust" data-mac="${esc(d.mac)}">${d.trusted ? "Quitar confianza" : "Confiar"}</button>
        <button class="small ghost" data-op="rename" data-mac="${esc(d.mac)}">Renombrar</button>
        ${d.online ? "" : `<button class="small" data-op="wake" data-mac="${esc(d.mac)}">Encender</button>`}
        ${d.online && d.ip ? `<button class="small danger" data-op="block" data-mac="${esc(d.mac)}">Cortar Internet</button>` : ""}
      </td>
    </tr>`).join("") || '<tr><td colspan="7" class="muted">Sin dispositivos todavía: el primer barrido tarda unos segundos.</td></tr>';
  const on = devices.filter((d) => d.online).length;
  $("#counts").textContent = `${on} en línea · ${devices.length} conocidos`;
}

$("#devices").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-op]");
  if (!btn) return;
  const dev = devices.find((d) => d.mac === btn.dataset.mac);
  if (!dev) return;
  const op = btn.dataset.op;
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
    await api("/api/status");
    if ($("#login").open) $("#login").close();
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
