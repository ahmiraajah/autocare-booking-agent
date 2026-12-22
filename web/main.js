// Login, the frame around every screen, and moving between screens.
"use strict";
const NAV = [["", [["home", "Home", "home"]]], ["Agents", [["agents", "Agents", "agent"], ["lab", "Scenario Lab", "lab"], ["presets", "Presets", "preset"], ["knowledge", "Knowledge", "book"]]],
  ["Work", [["needs", "Needs a person", "alert"], ["conversations", "Conversations", "chat"], ["calls", "Calls", "call"], ["calendar", "Calendar", "calendar"], ["engagement", "Engagement", "mail"]]], ["Workspace", [["settings", "Settings", "gear"], ["guide", "Guide", "help"]]]];
const FILTERS = {home: "agent days", conversations: "agent days search", calls: "agent days search", needs: "agent", calendar: "agent", agent: "days"};

const refreshAgents = async () => { state.agents = await team("agents"); if ($("total")) $("total").textContent = state.agents.length; };
async function badges() { try { const {waiting} = await team("badges"); const b = $("waiting"); if (b) { b.hidden = !waiting; b.textContent = waiting; } document.title = `${waiting ? `(${waiting}) ` : ""}${state.me.company || "Agent platform"}`; } catch { /* the screen itself reports connection problems */ } }

function show(name, ...args) {
  visit++; dirty = false; document.querySelector(".drawer")?.remove(); const mine = visit, root = h("div");
  const active = {c: "conversations", agent: "agents"}[name] || name; document.querySelectorAll(".side a").forEach(a => a.getAttribute("href") === `#/${active}` ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")); $("side").classList.remove("open");
  const want = FILTERS[name] || "", again = () => show(name, ...args); let typing;
  const bar = h("div", {class: "bar"}, h("button", {id: "menu", onclick: () => { const open = $("side").classList.toggle("open"); if (open) $("side").querySelector("a").focus(); }}, icon("menu"), "Menu"), name === "agent" && h("a", {href: "#/agents", style: "margin-right:auto"}, "All agents"), name === "c" && h("a", {href: "#/conversations", style: "margin-right:auto"}, "All conversations"),
    want.includes("agent") && h("select", {"aria-label": "Agent", value: state.agent, onchange: e => { state.agent = e.target.value; again(); }}, h("option", {value: ""}, "All agents"), state.agents.map(a => h("option", {value: a.id}, a.name))),
    want.includes("days") && h("select", {"aria-label": "Period", value: state.days, onchange: e => { state.days = Number(e.target.value); again(); }}, [7, 30, 90].map(n => h("option", {value: n}, `${n} days`))),
    want.includes("search") && h("input", {id: "search", type: "search", placeholder: "Search name, phone or words", "aria-label": "Search conversations", value: state.search, oninput: e => { clearTimeout(typing); typing = setTimeout(() => { state.search = e.target.value; const at = e.target.selectionStart; again(); $("search")?.focus(); $("search")?.setSelectionRange(at, at); }, 400); }}));
  $("main").replaceChildren(bar, root); badges();
  Promise.resolve().then(() => screens[name](root, ...args)).catch(e => { if (mine === visit) root.replaceChildren(empty("This couldn't load", e.message, h("button", {onclick: again}, "Try again"))); });
}
let current = "";
function route() {
  if (location.hash === current) return;
  if (dirty && !confirm("Leave without saving your changes?")) { history.replaceState(null, "", current); return; }
  current = location.hash; const [path, q] = current.replace(/^#\/?/, "").split("?"), [name, ...args] = path.split("/"), agent = new URLSearchParams(q).get("agent");
  if (agent) state.agent = agent; if (!["conversations", "calls"].includes(name)) state.search = "";
  scrollTo(0, 0); show(Object.hasOwn(screens, name) ? name : "home", ...args);
}

function frame() {
  const u = state.me.user;
  $("app").replaceChildren(h("div", {class: "shell"}, h("nav", {class: "side", id: "side", "aria-label": "Main"}, h("div", {class: "brand"}, state.me.company || "Agent platform"),
    NAV.map(([title, items]) => [title && h("div", {class: "group"}, title), items.map(([k, t, i]) => h("a", {href: `#/${k}`, onclick: () => $("side").classList.remove("open")}, icon(i), t, k === "agents" && h("span", {class: "total", id: "total"}), k === "needs" && h("span", {class: "count", id: "waiting", hidden: true, "aria-label": "waiting"})))]),
    h("div", {class: "me"}, h("div", {class: "face", style: "flex:none"}, initials(u.name)), h("div", {}, h("div", {class: "cut"}, u.name), h("button", {class: "plain small muted", style: "padding:0", onclick: async () => { await api("/api/logout", "POST"); location.hash = ""; location.reload(); }}, "Log out")))), h("main", {class: "main", id: "main"})));
}
function gate(setup) {
  const input = (label, name, type = "text", hint, auto) => field(label, h("input", {name, type, required: true, autocomplete: auto, minlength: name === "password" && setup ? 10 : null}), hint);
  const form = h("form", {onsubmit: e => { e.preventDefault(); act(e.submitter || form.querySelector("button"), async () => { await api(setup ? "/api/setup" : "/api/login", "POST", Object.fromEntries(new FormData(form))); await start(); }); }},
    setup && [input("Company name", "company", "text", "Shown to your team in the sidebar.", "organization"), input("Your name", "name", "text", null, "name")], input("Email", "email", "email", setup ? "Your login for this platform. It stays on this computer." : null, "username"), input("Password", "password", "password", setup ? "At least 10 characters. Make a new one, don't reuse your Gmail password." : null, setup ? "new-password" : "current-password"), h("button", {class: "primary"}, setup ? "Create my platform" : "Log in"));
  $("app").replaceChildren(h("main", {class: "gate"}, h("h1", {}, setup ? "Set up your agent platform" : `Log in${state.me.company ? ` to ${state.me.company}` : ""}`), setup && h("p", {class: "muted"}, "Create the owner login first. You can add your team later."), form));
}
async function start() {
  state.me = await api("/api/me"); if (!state.me.user) return gate(state.me.setup_needed);
  frame(); await refreshAgents(); current = null; route();
}
addEventListener("hashchange", () => { if (state.me?.user) route(); });
addEventListener("beforeunload", e => { if (dirty) e.preventDefault(); });
addEventListener("keydown", e => { if ((e.metaKey || e.ctrlKey) && e.key === "k" && state.me?.user) { e.preventDefault(); if ($("search")) $("search").focus(); else { location.hash = "#/conversations"; setTimeout(() => $("search")?.focus(), 300); } } });
setInterval(() => { if (state.me?.user && !document.hidden) badges(); }, 10000);
start().catch(e => $("app").replaceChildren(h("main", {class: "gate"}, empty("This couldn't load", e.message, h("button", {onclick: () => location.reload()}, "Try again")))));
