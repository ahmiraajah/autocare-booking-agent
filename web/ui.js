// Small helpers every screen uses.
"use strict";
const $ = id => document.getElementById(id);

// h("div", {class: "box", onclick: f}, "text", node, [nodes]) builds an element.
// Text always goes in as text, so nothing a customer writes can run as code.
function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) e[k] = v;
    else if (k === "class") e.className = v;
    else if (k === "value" || k === "checked" || k === "disabled") e[k] = v;
    else e.setAttribute(k, v === true ? "" : v);
  }
  e.append(...kids.flat(5).filter(x => x != null && x !== false));
  if (tag === "select" && props?.value != null) e.value = props.value;  // options exist only now
  return e;
}
const ICONS = {
  home: "M4 11l8-7 8 7M6 10v10h12V10", agent: "M12 3v3M5 8h14v11H5zM9 13h.01M15 13h.01M2 12v3M22 12v3", lab: "M9 3h6M10 3v6l-5 10a1.5 1.5 0 001.4 2h11.2a1.5 1.5 0 001.4-2L14 9V3M7.5 15h9",
  preset: "M4 4h16v6H4zM4 14h7v6H4zM15 14h5v6h-5z", book: "M12 6c-2-2-5-2-8-2v14c3 0 6 0 8 2 2-2 5-2 8-2V4c-3 0-6 0-8 2zM12 6v14", alert: "M12 4l9 16H3zM12 10v4M12 17h.01", chat: "M4 5h16v11H9l-5 4z",
  call: "M6 3h3l2 5-2.500 1.500a11 11 0 006 6L16 13l5 2v3a3 3 0 01-3 3A15 15 0 013 6a3 3 0 013-3z", calendar: "M4 6h16v14H4zM4 10h16M8 3v4M16 3v4", mail: "M3 6h18v12H3zM3 7l9 7 9-7", help: "M12 21a9 9 0 100-18 9 9 0 000 18zM9.500 9.500a2.500 2.500 0 113.500 2.300c-.7.4-1 .8-1 1.700M12 17h.01",
  gear: "M4 7h10M18 7h2M4 17h2M10 17h10M16 5v4M8 15v4", menu: "M4 7h16M4 12h16M4 17h16",
};
function icon(name) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg"), p = document.createElementNS(s.namespaceURI, "path");
  s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("class", "i"); s.setAttribute("aria-hidden", "true"); p.setAttribute("d", ICONS[name]); s.append(p); return s;
}

async function api(url, method = "GET", body) {
  let r;
  try { r = await fetch(url, {method, headers: {"x-desk": "1", ...(body ? {"Content-Type": "application/json"} : {})}, body: body && JSON.stringify(body)}); }
  catch { throw new Error("Couldn't reach the platform. Is it still running in Terminal?"); }
  const data = await r.json().catch(() => ({}));
  if (r.status === 401 && url !== "/api/login") { location.reload(); return new Promise(() => {}); }  // logged out: show the login
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Something went wrong. The Terminal window may show why.");
  return data;
}
const team = (url, method, body) => api(`/api/team/${url}`, method, body);
const query = o => new URLSearchParams(Object.entries(o).filter(([, v]) => v !== "" && v != null)).toString();

let toastTimer;
function toast(text, bad) { $("toast").textContent = text; $("toast").className = bad ? "bad" : ""; clearTimeout(toastTimer); toastTimer = setTimeout(() => { $("toast").textContent = ""; }, bad ? 9000 : 3500); }

// Runs an action from a button: blocks double clicks, shows progress, reports errors.
async function act(button, job, busy) {
  const kids = [...button.childNodes];
  button.disabled = true; if (busy) button.replaceChildren(busy);
  try { return await job(); } catch (e) { toast(e.message, true); } finally { button.disabled = false; if (busy) button.replaceChildren(...kids); }
}
const button = (text, job, {cls = "", busy, ask} = {}) => { const b = h("button", {type: "button", class: cls}, text); b.onclick = () => { if (!ask || confirm(ask)) act(b, () => job(b), busy); }; return b; };

const plural = (n, w) => `${n.toLocaleString()} ${w}${n === 1 ? "" : "s"}`;
const secs = ms => ms == null ? "" : ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
const money = c => c > 0 && c < 0.01 ? "Under $0.01" : `$${(c || 0).toFixed(2)}`;
const when = s => new Date(s).toLocaleString([], {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"});
const ago = s => { const m = Math.max(0, Math.round((Date.now() - new Date(s)) / 60000)); return m < 1 ? "just now" : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.round(m / 60)}h ago` : `${Math.round(m / 1440)}d ago`; };
const length = c => { const s = Math.max(0, Math.round((new Date(c.ended_at || c.last_at) - new Date(c.started_at)) / 1000)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
const initials = s => (s || "?").split(/\s+/).map(w => w[0]).join("").slice(0, 2).toUpperCase();
const isoDay = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const clock = t => { const [H, M] = t.split(":").map(Number); return `${H % 12 || 12}:${String(M).padStart(2, "0")} ${H < 12 ? "AM" : "PM"}`; };
const tag = (text, cls = "") => h("span", {class: `tag ${cls}`}, text);
const empty = (title, text, ...more) => h("div", {class: "box empty"}, h("h3", {}, title), h("p", {class: "muted"}, text), more);
const head = (title, text, ...actions) => h("div", {class: "head"}, h("div", {}, h("h1", {}, title), text && h("p", {class: "muted"}, text)), h("div", {class: "actions"}, actions));
const field = (label, input, hint, cls = "") => h("label", {class: `f ${cls}`}, h("span", {}, label), input, hint && h("span", {class: "hint"}, hint));
const check = (label, on, change, hint) => h("label", {class: "check"}, h("input", {type: "checkbox", checked: on, onchange: e => change(e.target.checked, e.target)}), h("span", {}, label, hint && h("span", {class: "hint", style: "display:block"}, hint)));
const tile = (label, value, note, cls = "", href) => h(href ? "a" : "div", {class: `tile ${cls}`, href}, h("span", {class: "small"}, label), h("b", {}, value), h("span", {class: "small muted"}, note));

function drawer(title, ...body) {
  document.querySelector(".drawer")?.remove();
  const before = document.activeElement, close = () => { d.remove(); before?.focus?.(); }, x = h("button", {class: "plain", onclick: close}, "Close");
  const d = h("aside", {class: "drawer", role: "dialog", "aria-label": title, onkeydown: e => { if (e.key === "Escape") close(); }}, h("header", {}, h("h2", {}, title), x), body);
  document.body.append(d); x.focus(); return close;
}

// Keeps part of a screen up to date: fetches again every few seconds and redraws only when something changed.
let visit = 0;
async function live(root, fetcher, draw, seconds = 8) {
  const mine = visit; let last = "", timer;
  const run = async first => {
    clearTimeout(timer);
    try {
      const data = await fetcher(); if (mine !== visit) return;
      const now = JSON.stringify(data); if (now !== last) { last = now; root.replaceChildren(...[draw(data)].flat(5).filter(Boolean)); }
    } catch (e) { if (mine === visit && first) root.replaceChildren(empty("This couldn't load", e.message)); }
    if (mine === visit) timer = setTimeout(async () => { while (document.hidden && mine === visit) await new Promise(r => setTimeout(r, 1000)); if (mine === visit) run(); }, seconds * 1000);
  };
  await run(true); return () => run();
}
