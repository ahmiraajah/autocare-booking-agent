// The page customers use to chat with one agent, or talk to it by voice.
"use strict";
const $ = id => document.getElementById(id), slug = location.pathname.split("/").pop(), base = `/api/public/${slug}`, test = new URLSearchParams(location.search).has("test"), KEY = `${test ? "test" : "chat"}:${slug}`;
const store = {get: () => { try { return localStorage.getItem(KEY); } catch { return null; } }, set: v => { try { v ? localStorage.setItem(KEY, v) : localStorage.removeItem(KEY); } catch { /* private window: the chat just isn't remembered */ } }};
let about, token = store.get(), last = 0, status = "ai", photo = null, busy = false, timer;

function make(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
// Replies may use **bold** and "- " lists. Everything is added as text, never as HTML.
function rich(box, text) {
  const inline = (el, s) => s.split(/\*\*(.+?)\*\*/).forEach((part, i) => el.append(i % 2 ? make("strong", "", part) : part)); let list = null;
  for (const line of text.split("\n")) { const item = line.match(/^\s*[-*]\s+(.*)/); if (item) { if (!list) box.append(list = make("ul")); const li = make("li"); inline(li, item[1]); list.append(li); } else { list = null; if (line.trim()) { const p = make("p"); inline(p, line); box.append(p); } } }
}
const down = () => { $("log").scrollTop = $("log").scrollHeight; };
function bubble(kind, text, extra = {}) {
  const m = make("div", `m ${kind}`); m.dir = "auto"; if (extra.name) m.append(make("div", "who", extra.name)); if (extra.src) { const i = make("img"); i.src = extra.src; i.alt = "Your photo"; m.append(i); }
  if (kind === "me") m.append(text || (extra.photo && !extra.src ? "Photo sent" : "")); else rich(m, text); $("log").append(m); down(); return m;
}
function note(text, bad) { const n = make("div", `note ${bad ? "error" : ""}`, text); $("log").append(n); down(); return n; }

async function request(url, body, options) {
  let r; try { r = await fetch(base + url, body ? {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body), ...options} : undefined); } catch { throw new Error("The connection dropped. Please try again."); }
  const d = await r.json().catch(() => ({})); if (!r.ok) { const e = new Error(typeof d.detail === "string" ? d.detail : "Something went wrong. Please try again."); e.code = r.status; throw e; } return d;
}
function take(d, skipMine) {
  for (const e of d.events) { if (e.id <= last) continue; last = e.id; if (e.kind === "customer_message") { if (!skipMine) bubble("me", e.text, e); } else bubble(e.kind === "staff_message" ? "staff" : "", e.text, {name: e.kind === "staff_message" ? e.name : ""}); }
  if (d.status !== status) { if (d.status === "waiting") note("We've asked our team to join. You can keep this page open."); if (d.status === "person") note("A person from our team is with you now."); if (d.status === "ai") note("You're back with the AI assistant."); if (d.status === "closed") note("Our team closed this conversation. Send a message to start again."); status = d.status; }
}
async function poll() { clearTimeout(timer); if (token && !busy && !document.hidden) try { const d = await request(`/messages?token=${encodeURIComponent(token)}&after=${last}`); if (!busy) take(d); } catch { /* tries again shortly */ } timer = setTimeout(poll, status === "ai" ? 15000 : 4000); }

function greet() {
  bubble("", about.greeting); if (!about.services.length) return; const q = make("div"); q.id = "quick";
  about.services.forEach(s => { const b = make("button", "", s); b.type = "button"; b.onclick = () => send(s); q.append(b); }); $("log").append(q);
}
async function send(text) {
  text = (text ?? $("text").value).trim(); if (busy || (!text && !photo)) return; busy = true; $("send").disabled = true; const pic = photo, old = $("text").value; $("quick")?.remove();
  const mine = bubble("me", text, pic ? {src: `data:image/jpeg;base64,${pic}`} : {}); $("text").value = ""; setPhoto(null); grow(); const typing = status === "ai" || status === "closed" ? note(`${about.agent_name} is writing...`) : null;
  try { const d = await request("/messages", {token, text, photo: pic, after: last}); typing?.remove(); if (token && token !== d.token) last = 0; token = d.token; store.set(token); $("newBtn").hidden = false; take(d, true); }
  catch (e) { typing?.remove(); mine.remove(); $("text").value = old || text; setPhoto(pic); note(e.message, true); } finally { busy = false; $("send").disabled = false; $("text").focus(); poll(); }
}
function setPhoto(data) { photo = data; $("preview").hidden = !data; if (data) $("preview").firstElementChild.src = `data:image/jpeg;base64,${data}`; }
const grow = () => { $("text").style.height = "auto"; $("text").style.height = `${$("text").scrollHeight + 2}px`; };
$("text").oninput = grow; $("text").onkeydown = e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } }; $("form").onsubmit = e => { e.preventDefault(); send(); };
$("photoBtn").onclick = () => $("file").click(); $("preview").lastElementChild.onclick = () => setPhoto(null);
$("file").onchange = async () => { const f = $("file").files[0]; $("file").value = ""; if (!f) return; try { const img = await createImageBitmap(f), k = Math.min(1, 1400 / Math.max(img.width, img.height)), c = make("canvas"); c.width = Math.max(1, img.width * k); c.height = Math.max(1, img.height * k); const x = c.getContext("2d"); x.fillStyle = "#fff"; x.fillRect(0, 0, c.width, c.height); x.drawImage(img, 0, 0, c.width, c.height); setPhoto(c.toDataURL("image/jpeg", .85).split(",")[1]); } catch { note("That picture couldn't be opened. Please try a JPEG or PNG.", true); } };
$("newBtn").onclick = () => { token = null; last = 0; status = "ai"; store.set(null); $("log").replaceChildren(); $("newBtn").hidden = true; greet(); };

// --- voice call --------------------------------------------------------------
// The browser listens and speaks. Each call is its own conversation on the "call" channel.
const Listen = window.SpeechRecognition || window.webkitSpeechRecognition; let call = null;
function speak(text, then) {
  const mine = call, words = text.replace(/\*\*/g, "").replace(/^\s*[-*]\s+/gm, "").trim(), parts = (words.match(/[^.!?\n]+[.!?]*\n*/g) || [words]).map(s => s.trim()).filter(Boolean); let i = 0; mine.state = "speaking"; $("callState").textContent = `${about.agent_name} is speaking`; $("talk").hidden = false; $("talk").textContent = "Interrupt"; speechSynthesis.cancel();
  const next = () => { clearTimeout(mine.guard); if (call !== mine || mine.state !== "speaking") return; if (i >= parts.length) return then(); const u = new SpeechSynthesisUtterance(parts[i++]); let done = false; const once = () => { if (!done) { done = true; next(); } }; u.lang = navigator.language; u.onend = u.onerror = once; mine.keep = u; speechSynthesis.speak(u); mine.guard = setTimeout(once, 4000 + parts[i - 1].length * 130); }; next();
}
function listen() {
  const mine = call; if (!mine) return; mine.state = "listening"; $("callState").textContent = "Listening"; $("talk").hidden = true; const r = mine.rec = new Listen(); r.lang = navigator.language || "en-US"; r.interimResults = true; let heard = "", failed = "";
  r.onresult = e => { heard = [...e.results].map(x => x[0].transcript).join(" "); $("heard").textContent = heard; }; r.onerror = e => { failed = e.error; };
  r.onend = () => { if (call !== mine || mine.state !== "listening") return; if (["not-allowed", "service-not-allowed", "audio-capture"].includes(failed)) return hang("The microphone isn't available. Allow it in your browser's address bar, then press Call again.", true); if (failed === "network") return hang("Your browser's speech service couldn't be reached. Please use the chat instead.", true); if (heard.trim()) { mine.quiet = 0; return say(heard.trim()); }
    if (++mine.quiet >= 3) { mine.state = "paused"; $("callState").textContent = "Are you still there?"; $("talk").textContent = "Speak now"; $("talk").hidden = false; } else listen(); };
  try { r.start(); } catch { hang("The call couldn't start listening. Please use the chat instead.", true); }
}
async function say(text) {
  const mine = call; mine.state = "thinking"; $("talk").hidden = true; $("callState").textContent = "One moment"; bubble("me", text);
  try { const d = await request("/messages", {token: mine.token, text, channel: "call", after: mine.last}); if (call !== mine) return; mine.token = d.token; hear(d); }
  catch (e) { if (call !== mine) return; note(e.message, true); speak(e.message, listen); }
}
function hear(d) { // messages from the agent, or from a person who took over
  const news = d.events.filter(e => e.id > call.last); if (news.length) call.last = news.at(-1).id; const said = news.filter(e => e.kind !== "customer_message"); said.forEach(e => bubble(e.kind === "staff_message" ? "staff" : "", e.text, {name: e.kind === "staff_message" ? e.name : ""})); $("heard").textContent = "";
  if (said.length) speak(said.map(e => e.text).join("\n"), listen); else if (call.state === "thinking") listen();
}
async function follow(mine) { while (call === mine) { await new Promise(r => setTimeout(r, 4000)); if (call !== mine || !mine.token || !["listening", "paused"].includes(mine.state)) continue; try { const d = await request(`/messages?token=${encodeURIComponent(mine.token)}&after=${mine.last}`); if (call === mine && ["listening", "paused"].includes(mine.state) && d.events.some(e => e.kind !== "customer_message" && e.id > mine.last)) { mine.state = "speaking"; mine.rec?.abort(); hear(d); } } catch { /* tries again */ } } }
$("callBtn").onclick = () => {
  if (!Listen || !window.speechSynthesis) return note("Calls need Chrome, Edge or Safari. You can keep chatting here instead.", true);
  if (!window.isSecureContext) return note("Calls need a secure (https) address. You can keep chatting here instead.", true);
  call = {token: null, last: 0, quiet: 0, state: "speaking"}; $("call").hidden = false; $("form").hidden = true; $("callBtn").disabled = $("newBtn").disabled = true; $("quick")?.remove(); note("Call started. Your browser turns your speech into text to do this, and in some browsers its maker processes the audio. The text is saved."); $("heard").textContent = ""; $("hang").focus(); speak(about.greeting, listen); follow(call);
};
$("talk").onclick = () => { call.quiet = 0; call.state = "listening"; speechSynthesis.cancel(); listen(); };
function hang(why, bad) { const c = call; if (!c) return; call = null; clearTimeout(c.guard); c.rec?.abort(); speechSynthesis.cancel(); if (c.token) request("/end", {token: c.token}, {keepalive: true}).catch(() => {}); $("call").hidden = true; $("form").hidden = false; $("callBtn").disabled = $("newBtn").disabled = false; note(why || "Call ended.", bad); }
$("hang").onclick = () => hang(); addEventListener("pagehide", () => hang());

(async () => {
  try { about = await request(""); } catch (e) { $("name").textContent = "Not available"; note(e.message, true); return; }
  document.title = `${about.agent_name}, ${about.business}`; $("name").textContent = about.business; $("sub").textContent = `${about.agent_name}, AI assistant${about.live ? "" : ". Testing, only your team can see this"}`; $("callBtn").hidden = !about.calls; $("photoBtn").hidden = !about.photos; $("form").hidden = $("small").hidden = false; greet();
  if (token) try { const d = await request(`/messages?token=${encodeURIComponent(token)}`); if (d.events.length) $("quick")?.remove(); take(d); $("newBtn").hidden = false; } catch (e) { if (e.code === 404) { token = null; store.set(null); } }
  poll();
})();
