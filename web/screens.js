// Home, conversations, calls, needs a person, calendar, engagement and settings.
"use strict";
const state = {me: null, agents: [], agent: "", days: 30, search: ""};
const owner = () => state.me.user.role === "owner";
const TOOLS = {find_customer: "Looked up customer", register_customer: "Saved new customer", get_available_times: "Checked open times", book_appointment: "Booked appointment",
  reschedule_appointment: "Moved appointment", cancel_appointment: "Cancelled appointment", request_person: "Asked for a person"};
const MOODS = {happy: ["Happy", "good"], neutral: ["Neutral", ""], frustrated: ["Frustrated", "warn"], angry: ["Angry", "bad"]};

function tiles(d, agentId) {
  const q = agentId ? `?agent=${agentId}` : "", failed = d.steps ? 100 * d.failed_steps / d.steps : 0;
  return h("div", {class: "tiles"},
    tile("Active now", d.active, "used in the last 15 minutes", d.active ? "good" : "", `#/conversations${q}`),
    tile("Needs a person now", d.waiting, d.waiting ? `oldest from ${ago(d.waiting_since)}` : "nobody is waiting", d.waiting ? "warn" : "", `#/needs${q}`),
    tile("Failure rate", `${failed && failed < 1 ? "Under 1" : Math.round(failed)}%`, `${d.failed_steps} of ${plural(d.steps, "step")}`, d.failed_steps ? "warn" : ""),
    tile("Typical reply time", secs(d.typical_reply_ms) || "None yet", "half are faster"));
}
function results(d) {
  return h("div", {class: "tiles"}, tile("Conversations", d.conversations, `${plural(d.calls, "call")} among them`), tile("Appointments booked", d.booked, `${d.rescheduled} moved, ${d.cancelled} cancelled`),
    tile("Solved", d.summarised ? `${Math.round(100 * d.solved / d.summarised)}%` : "None yet", `of ${d.summarised} summarized, ${d.unhappy} unhappy`), tile("Claude cost", money(d.cost), d.cost_partial ? "estimate, some calls not priced" : "estimate from list prices"));
}
function chart(d) {
  const max = Math.max(1, ...d.per_day.map(x => x.n));
  return h("div", {class: "box"}, h("h2", {}, "Conversations per day"), h("p", {class: "muted small"}, `Last ${d.per_day.length} days, most in one day: ${Math.max(0, ...d.per_day.map(x => x.n))}. Hover for a day's number.`),
    h("div", {class: "bars", role: "img", "aria-label": d.per_day.filter(x => x.n).map(x => `${x.day}: ${x.n}`).join(", ") || "No conversations"}, d.per_day.map(x => h("span", {title: `${x.day}: ${plural(x.n, "conversation")}`}, x.n ? h("i", {style: `height:${100 * x.n / max}%`}) : null))));
}

const screens = {};
screens.home = root => {
  const steps = h("div"), nums = h("div", {class: "stack"});
  root.append(head("Home", "What's happening across your agents."), h("div", {class: "stack"}, nums, steps));
  live(nums, () => team(`overview?${query({days: state.days, agent_id: state.agent})}`), d => [tiles(d, state.agent), results(d), chart(d)]);
  live(steps, () => team("checklist"), c => {
    const list = [["agent", "Build your first agent", "Describe your business, or start from a preset.", "#/agents"], ["claude", "Get a reply from Claude", "Open an agent and click Test. Settings can check the connection.", "#/settings"],
      ["chat", "Have a test chat", "Book something the way a customer would.", "#/agents"], ["sender", "Connect the Gmail that sends alerts", "It sends the alerts to your team.", "#/engagement"],
      ["recipient", "Add who gets the alerts", "Choose which alerts each person gets.", "#/engagement"], ["live", "Turn your agent on", "Until then, only your team can use it.", "#/agents"]];
    const done = list.filter(([k]) => c[k]).length; if (done === list.length) return null;
    return h("div", {class: "box"}, h("h2", {}, "Get set up"), h("p", {class: "muted small"}, `${done} of ${list.length} done. The guide explains every step.`), h("ol", {class: "steps"}, list.map(([k, t, why, to]) => h("li", {class: c[k] ? "done" : ""}, h("span", {class: "tick", "aria-label": c[k] ? "Done" : "To do"}, c[k] ? "\u2713" : ""), h("div", {}, c[k] ? t : h("a", {href: to}, t), h("div", {class: "muted small"}, why))))));
  });
};

function happened(c) {
  const t = [];
  if (c.status === "waiting") t.push(tag("Needs a person", "warn")); if (c.status === "person") t.push(tag("With your team", "good")); if (c.status === "closed") t.push(tag("Closed"));
  if (c.booked) t.push(tag("Booked", "good")); if (c.rescheduled) t.push(tag("Moved")); if (c.cancelled) t.push(tag("Cancelled")); if (c.errors) t.push(tag(plural(c.errors, "error"), "bad"));
  if (c.summary && c.summary.mood !== "neutral") t.push(tag(...MOODS[c.summary.mood])); return t;
}
function chatTable(items) {
  return h("div", {class: "box scroll"}, h("table", {}, h("thead", {}, h("tr", {}, ["Customer", "What happened", "Agent", "Channel", "Length", "Last activity"].map(x => h("th", {}, x)))), h("tbody", {}, items.map(c => h("tr", {class: "go", onclick: () => { location.hash = `#/c/${c.id}`; }},
    h("td", {}, h("div", {class: "who"}, h("div", {class: "face"}, initials(c.customer)), h("div", {}, h("a", {href: `#/c/${c.id}`, style: "color:inherit;text-decoration:none"}, c.customer || "Unknown customer"), h("div", {class: "muted small cut"}, c.summary?.topic || c.first_message)))),
    h("td", {}, happened(c).length ? happened(c) : h("span", {class: "muted"}, "Conversation only")), h("td", {}, c.agent), h("td", {}, c.channel === "call" ? "Call" : "Chat"), h("td", {}, c.channel === "call" ? length(c) : plural(c.messages, "message")), h("td", {class: "muted"}, when(c.last_at)))))));
}
function chats(root, fixed, title, about, none, agentId) {
  let show = "", page = 1; const box = h("div", {class: "stack"}), filters = h("div", {class: "tabs"}); let again = () => {};
  const draw = () => { filters.replaceChildren(...[["", "All"], ...(fixed.channel === undefined ? [["chat", "Chats"], ["call", "Calls"]] : []), ["booked", "Booked"], ["errors", "With errors"]].map(([k, t]) => h("button", {"aria-current": show === k ? "true" : null, onclick: () => { show = k; page = 1; draw(); again(); }}, t))); };
  draw(); if (title) root.append(head(title, about)); root.append(h("div", {class: "stack"}, fixed.status ? null : h("div", {}, filters), box));
  const get = () => { const channel = ["chat", "call"].includes(show) ? show : ""; return team(`conversations?${query({channel, ...fixed, show: channel ? "" : show, agent_id: agentId || state.agent, search: state.search, days: fixed.status ? 3650 : state.days, page})}`); };
  live(box, get, d => [d.items.length ? chatTable(d.items) : state.search ? empty("No matches", `Nothing matches "${state.search}" in this period.`) : empty(...none),
    (page > 1 || d.more) && h("div", {class: "actions"}, page > 1 && h("button", {onclick: () => { page--; again(); }}, "Newer"), d.more && h("button", {onclick: () => { page++; again(); }}, "Older"))]).then(r => { again = r; });
}
screens.conversations = root => chats(root, {}, "Conversations", "Every chat and call with your agents. Open one to read it, see each step behind it, or take over.", ["No conversations yet", "They appear here as soon as someone messages one of your agents."]);
screens.calls = root => chats(root, {channel: "call"}, "Calls", "Voice calls customers made from your agent's page, with a full transcript.", ["No calls yet", "Open an agent, click Test, then press Call. You need Chrome, Edge or Safari and a microphone."]);
screens.needs = root => chats(root, {status: "needs"}, "Needs a person", "Customers waiting for your team, longest wait first. Open one and reply to take over from the AI.", ["Nobody is waiting", "When a customer asks for a person, or an agent can't help, the conversation appears here and your team gets an alert."]);

function step(e, max, open) {
  const d = e.data; let name, body = null, cls = e.is_error ? "bad" : "";
  if (e.kind === "claude_call") { name = d.stop_reason === "tool_use" ? "Claude chose an action" : d.stop_reason === "end_turn" ? "Claude wrote a reply" : `Claude stopped: ${d.stop_reason}`;
    body = `Model: ${d.model}\nNew input tokens: ${d.input_tokens}\nInput read from cache: ${d.cache_read_tokens}\nInput saved to cache: ${d.cache_write_tokens}\nOutput tokens: ${d.output_tokens}`; }
  else if (e.kind === "tool_call") { name = (TOOLS[e.name] || e.name) + (e.is_error ? " (refused by the rules)" : d.result.found === false ? " (not found)" : ""); cls = e.is_error ? "warn" : ""; body = `The agent asked for:\n${JSON.stringify(d.input, null, 2)}\n\nWhat came back:\n${JSON.stringify(d.result, null, 2)}`; }
  else if (e.kind === "check") { name = `Safety check: ${e.name}`; cls = "warn"; body = d.text ? `The customer did not see this reply:\n${d.text}` : null; }
  else { name = `Error: ${e.name}`; body = d.message || null; }
  const line = h(body ? "summary" : "div", {class: "line"}, h("span", {class: `n ${cls}`}, name), h("span", {class: "track"}, e.ms != null && h("i", {style: `width:${100 * e.ms / max}%`})), h("span", {class: "ms"}, secs(e.ms)));
  return h(body ? "details" : "div", {class: "step", open: open.has(e.id), ontoggle: x => { x.stopPropagation(); x.target.open ? open.add(e.id) : open.delete(e.id); }}, line, body && h("pre", {}, body));
}
const plainText = s => s.replace(/\*\*(.+?)\*\*/g, "$1");
function transcript(c, open, words) {
  const turns = new Map(); for (const e of c.events) { if (!turns.has(e.turn)) turns.set(e.turn, []); turns.get(e.turn).push(e); }
  return [...turns].map(([n, events]) => {
    const seen = ["customer_message", "agent_reply", "staff_message", "status"], steps = events.filter(e => !seen.includes(e.kind)), max = Math.max(1, ...steps.map(e => e.ms || 0)), key = `t${n}`, failed = steps.some(e => e.kind === "error"); let traced = false;
    const trace = () => { traced = true; return steps.length ? h("details", {class: "trace", open: open.has(key), ontoggle: x => { if (x.target !== x.currentTarget) return; x.target.open ? open.add(key) : open.delete(key); }}, h("summary", {class: failed ? "bad" : ""}, `Event trace: ${plural(steps.length, "step")}${failed ? ", with an error" : ""}`), steps.map(e => step(e, max, open))) : null; };
    const out = [];
    for (const e of events) {
      if (e.kind === "status") { out.push(h("div", {class: "note"}, `${e.name}, ${when(e.at)}`)); continue; } if (!seen.includes(e.kind)) continue;
      const mine = e.kind !== "customer_message"; if (mine && !traced) out.push(trace());
      out.push(h("div", {class: `by ${mine ? "right" : ""}`}, `${e.kind === "customer_message" ? "Customer" : e.kind === "staff_message" ? e.name : "AI agent"}, ${when(e.at)}`),
        h("div", {class: `msg ${e.kind}`, dir: "auto"}, e.data.photo && h("img", {src: `/api/team/photos/${e.data.photo}`, alt: "Photo from the customer"}), plainText(e.data.text || ""), words?.[e.id] && h("div", {class: "tr"}, plainText(words[e.id]))));
    }
    if (!traced) out.push(trace()); return h("div", {class: "turn"}, out);
  });
}
screens.c = async (root, id) => {
  const open = new Set(), top = h("div"), talk = h("div", {class: "box"}), info = h("div", {class: "stack"}); let c, words = null, language = "English", again = () => {};
  const text = h("textarea", {placeholder: "Write to the customer. Sending takes the conversation over from the AI.", "aria-label": "Reply to the customer", maxlength: 4000});
  const status = (s, t, cls) => button(t, async () => { await team(`conversations/${id}/status`, "POST", {status: s}); await again(); }, {cls});
  const send = button("Send reply", async () => { if (!text.value.trim()) return; await team(`conversations/${id}/reply`, "POST", {text: text.value}); text.value = ""; await again(); }, {cls: "primary"});
  const suggest = button("Suggest a reply with AI", async () => { if (text.value.trim() && !confirm("Replace what you've written?")) return; text.value = (await team(`conversations/${id}/suggest`, "POST")).text; text.focus(); }, {busy: "Writing..."});
  const compose = h("div", {class: "compose"}, text, h("div", {class: "actions"}, suggest, send));
  root.append(top, h("div", {class: "talk"}, h("div", {}, talk, compose), info));
  const draw = () => {
    top.replaceChildren(head(c.customer || "Unknown customer", `${c.channel === "call" ? `Call, ${length(c)}` : "Chat"} with ${c.agent}, started ${when(c.started_at)}`, happened(c),
      c.status !== "person" && status("person", "Take over", c.status === "waiting" ? "primary" : ""), c.status !== "ai" && status("ai", "Hand back to AI"), c.status !== "closed" && status("closed", "Close")));
    const s = c.summary; info.replaceChildren(...[c.person_reason && ["waiting", "person"].includes(c.status) && h("div", {class: "box"}, h("h3", {class: "warn"}, "Why they need a person"), h("p", {}, c.person_reason)),
      h("div", {class: "box stack tight"}, h("h3", {}, "AI summary"), s ? [h("p", {}, s.summary), h("div", {}, tag(...MOODS[s.mood]), tag(s.solved ? "Solved" : "Not solved", s.solved ? "good" : "warn")), s.follow_up && h("p", {}, h("strong", {}, "To do: "), s.follow_up)] : h("p", {class: "muted small"}, "Written by itself about 10 minutes after the conversation goes quiet, if the agent has summaries on."),
        h("div", {}, button(s ? "Summarize again" : "Summarize now", async () => { await team(`conversations/${id}/summary`, "POST"); await again(); }, {busy: "Summarizing..."}))),
      h("div", {class: "box stack tight"}, h("h3", {}, "Translate"), (() => { const to = h("input", {value: language, "aria-label": "Language", maxlength: 40, oninput: e => { language = e.target.value; }}); return [to, h("div", {}, button("Translate messages", async () => { words = Object.fromEntries((await team(`conversations/${id}/translate`, "POST", {text: to.value || "English"})).map(m => [m.id, m.text])); talk.replaceChildren(...transcript(c, open, words)); }, {busy: "Translating..."}))]; })()),
      h("div", {class: "box"}, h("dl", {}, [["Phone", c.phone], ["Email", c.email], ["Conversation number", c.id], ["Tokens", c.tokens.toLocaleString()], ["Claude cost", money(c.cost)]].filter(([, v]) => v).map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, v))))),
      owner() && h("div", {}, button("Delete conversation", async () => { await team(`conversations/${id}`, "DELETE"); location.hash = "#/conversations"; }, {cls: "danger", ask: "Delete this conversation and its photos for good? Appointments are kept."}))].flat().filter(Boolean));
  };
  again = await live(talk, () => team(`conversations/${id}`), d => { c = d; draw(); return transcript(d, open, words); }, 4);
};

screens.calendar = root => {
  let start = new Date(); start.setDate(start.getDate() - (start.getDay() + 6) % 7); let again = () => {};
  const title = h("h2"), grid = h("div", {class: "box scroll"}), go = n => async () => { start = new Date(start); start.setDate(start.getDate() + n); await again(); };
  const days = () => [...Array(7)].map((_, i) => { const d = new Date(start); d.setDate(d.getDate() + i); return d; });
  root.append(head("Calendar", "Appointments your agents booked, in each agent's local time. Click one to move or cancel it.", h("button", {onclick: go(-7)}, "Previous week"), h("button", {onclick: async () => { start = new Date(); start.setDate(start.getDate() - (start.getDay() + 6) % 7); await again(); }}, "This week"), h("button", {onclick: go(7)}, "Next week")), h("div", {class: "stack tight"}, title, grid));
  live(grid, async () => ({week: isoDay(start), items: await team(`appointments?${query({start: isoDay(days()[0]), end: isoDay(days()[6]), agent_id: state.agent})}`)}), ({items}) => {
    title.textContent = `Week of ${start.toLocaleDateString([], {month: "long", day: "numeric", year: "numeric"})}`;
    return h("div", {class: "week"}, days().map(d => { const day = isoDay(d), mine = items.filter(a => a.start_at.startsWith(day)); return h("div", {}, h("div", {class: day === isoDay(new Date()) ? "today" : "muted"}, d.toLocaleDateString([], {weekday: "short", day: "numeric"})), mine.map(a => h("button", {class: `slot ${a.status}`, onclick: () => appointment(a, () => again())}, h("strong", {}, clock(a.start_at.slice(11))), h("div", {}, a.name), h("div", {class: "small"}, a.service_name)))); }));
  }).then(r => { again = r; });
};
function appointment(a, changed) {
  const day = h("input", {type: "date", value: a.start_at.slice(0, 10)}), times = h("div", {class: "actions"}), passed = a.start_at < `${isoDay(new Date())}T00:00`;
  const load = async () => { times.replaceChildren(h("span", {class: "muted"}, "Loading...")); try { const r = await team(`appointments/${a.id}/times?day=${day.value}`);
    const open = r.times.filter(t => `${day.value}T${t.time}` !== a.start_at.slice(0, 16));
    times.replaceChildren(...(open.length ? open.map(t => button(t.label, async () => { await team(`appointments/${a.id}/move`, "POST", {date: day.value, time: t.time}); close(); toast("Appointment moved. The team was alerted."); changed(); }, {ask: `Move this appointment to ${day.value} at ${t.label}?`})) : [h("span", {class: "muted"}, r.reason || "No other open times that day.")])); } catch (e) { times.replaceChildren(h("span", {class: "bad"}, e.message)); } };
  day.onchange = load;
  const close = drawer(a.service_name, h("div", {class: "body stack"}, h("dl", {}, [["When", `${a.start_at.slice(0, 10)}, ${clock(a.start_at.slice(11))} to ${clock(a.end_at.slice(11))}`], ["Status", a.status === "booked" ? "Booked" : "Cancelled"], ["Customer", `${a.name}, ${a.phone}, ${a.email}`], ["Transportation", a.transport_name], ["Details", a.details], ["Code", a.code], ["Agent", a.agent]].filter(([, v]) => v).map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, v)))),
    a.conversation_id && h("a", {href: `#/c/${a.conversation_id}`, onclick: () => close()}, "Read the conversation"), a.status === "booked" && !passed && [h("div", {class: "stack tight"}, h("h3", {}, "Move to another time"), day, times), h("div", {}, button("Cancel appointment", async () => { await team(`appointments/${a.id}/cancel`, "POST"); close(); toast("Appointment cancelled. The team was alerted."); changed(); }, {cls: "danger", ask: "Cancel this appointment? It can't be undone. The customer only gets an email if the agent has confirmations on."}))]));
  if (a.status === "booked" && !passed) load();
}

const EVENTS = [["booked", "Booked"], ["rescheduled", "Moved"], ["cancelled", "Cancelled"], ["person", "Needs a person"]];
screens.engagement = async root => {
  const d = await team("engagement"), reload = () => show("engagement");
  const email = h("input", {type: "email", value: d.sender?.email || "", placeholder: "alerts@gmail.com", autocomplete: "off"}), pass = h("input", {type: "password", placeholder: d.sender ? "Saved. Type a new one to change it" : "16-letter app password", autocomplete: "new-password"}), host = h("input", {value: d.sender?.host || "smtp.gmail.com"}), port = h("input", {type: "number", value: d.sender?.port || 587});
  const who = h("input", {type: "email", placeholder: "person@gmail.com", autocomplete: "off"}), which = h("select", {}, h("option", {value: ""}, "All agents"), state.agents.map(a => h("option", {value: a.id}, a.name)));
  const mails = new Map(); d.emails.forEach(m => mails.set(m.alert_id, [...(mails.get(m.alert_id) || []), m])); const stuck = d.emails.some(m => !m.sent_at && m.attempts);
  const mail = m => h("div", {class: m.sent_at ? "good small" : m.attempts ? "bad small" : "muted small"}, m.sent_at ? `Emailed to ${m.to_email}` : m.attempts ? `${m.failed ? "Failed" : "Will try again"}: ${m.to_email}. ${m.last_error || ""}` : d.sender ? `Sending to ${m.to_email}` : `Waiting for a sending account: ${m.to_email}`);
  root.append(head("Engagement", "Who hears about bookings, changes and customers who need a person."), h("div", {class: "stack"},
    h("div", {class: "box"}, h("h2", {}, "People who get alerts"), h("p", {class: "muted"}, "Add each person's Gmail or any other email, then tick what they should hear about."),
      d.recipients.length ? h("div", {class: "scroll", style: "margin-top:10px"}, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Email"), h("th", {}, "Agent"), EVENTS.map(([, t]) => h("th", {class: "c"}, t)), h("th"))), h("tbody", {}, d.recipients.map(r => h("tr", {}, h("td", {}, r.email), h("td", {}, r.agent_id ? state.agents.find(a => a.id === r.agent_id)?.name || "Deleted agent" : "All agents"),
        EVENTS.map(([k, t]) => h("td", {class: "c"}, h("input", {type: "checkbox", checked: !!r[k], disabled: !owner(), "aria-label": `${t} alerts for ${r.email}`, onchange: async e => { const next = {...r, [k]: e.target.checked}; try { await team(`engagement/recipients/${r.id}`, "PUT", {email: r.email, agent_id: r.agent_id, booked: !!next.booked, rescheduled: !!next.rescheduled, cancelled: !!next.cancelled, person: !!next.person}); r[k] = e.target.checked; toast("Saved"); } catch (x) { e.target.checked = !e.target.checked; toast(x.message, true); } }}))), h("td", {}, owner() && button("Remove", async () => { await team(`engagement/recipients/${r.id}`, "DELETE"); reload(); }, {cls: "danger plain", ask: `Stop sending alerts to ${r.email}?`}))))))) : null,
      owner() && h("div", {class: "form"}, field("Email of the person", who), field("Which agent", which), h("div", {}, button("Add person", async () => { await team("engagement/recipients", "POST", {email: who.value, agent_id: Number(which.value) || null}); toast("Added"); reload(); }, {cls: "primary"})))),
    owner() && h("div", {class: "box"}, h("h2", {}, "Gmail that sends the alerts"), h("p", {class: d.sender ? "good" : "warn"}, d.sender ? `Connected: ${d.sender.email}` : "Not connected yet. Alerts are saved below but not emailed."),
      h("p", {class: "muted small", style: "margin-top:6px"}, "Gmail needs an app password, not your normal password. Turn on 2-Step Verification, create one at ", h("a", {href: "https://myaccount.google.com/apppasswords", target: "_blank", rel: "noopener"}, "myaccount.google.com/apppasswords"), " and paste it here. Connecting sends a test email to this same address."),
      h("div", {class: "form"}, field("Gmail address", email), field("App password", pass, "Stored on this computer. It's never shown again."), h("details", {class: "wide"}, h("summary", {class: "muted"}, "Not using Gmail?"), h("div", {class: "form"}, field("Mail server", host), field("Port", port, "Must support STARTTLS, usually 587."))),
        h("div", {class: "actions wide"}, button(d.sender ? "Save and test" : "Connect and test", async () => { await team("engagement/sender", "PUT", {email: email.value, password: pass.value, host: host.value, port: Number(port.value)}); toast("Connected. Check that inbox for the test email."); reload(); }, {cls: "primary", busy: "Sending a test email..."}), d.sender && button("Disconnect", async () => { await team("engagement/sender", "DELETE"); reload(); }, {cls: "danger", ask: "Stop sending emails from this account?"})))),
    h("div", {class: "stack tight"}, h("div", {class: "head", style: "margin:0"}, h("h2", {}, "Alert history"), owner() && stuck && button("Try failed emails again", async () => { await team("engagement/retry", "POST"); toast("Trying again now"); setTimeout(reload, 3000); })),
      d.alerts.length ? d.alerts.map(a => h("div", {class: "box"}, h("div", {class: "head", style: "margin:0"}, h("h3", {}, a.subject), h("span", {class: "muted small"}, `${a.agent}, ${when(a.created_at)}`)), h("p", {style: "white-space:pre-wrap;overflow-wrap:anywhere;margin:6px 0"}, a.body), mails.get(a.id)?.map(mail) || h("div", {class: "muted small"}, "Nobody was set to get this alert."), a.conversation_id && h("a", {href: `#/c/${a.conversation_id}`}, "Open conversation"))) : empty("No alerts yet", "Each booking, change, cancellation and request for a person is listed here."))));
};

screens.settings = async root => {
  const d = await team("settings"), result = h("span", {class: "small"}), reload = () => show("settings");
  const company = h("input", {value: d.company}), keep = h("input", {type: "number", min: 1, value: d.keep_days}), now = h("input", {type: "password", autocomplete: "current-password"}), next = h("input", {type: "password", autocomplete: "new-password"});
  const n = h("input"), e = h("input", {type: "email", autocomplete: "off"}), pw = h("input", {type: "text", autocomplete: "off"}), role = h("select", {}, h("option", {value: "member"}, "Member"), h("option", {value: "owner"}, "Owner"));
  root.append(head("Settings", "Your company, your team's logins and the connection to Claude."), h("div", {class: "stack"},
    owner() && h("div", {class: "box"}, h("h2", {}, "Company"), h("div", {class: "form"}, field("Company name", company, "Shown in the sidebar and as the sender's name on emails."), field("Keep conversations for (days)", keep, "Older ones are deleted. Appointments are kept."), h("div", {}, button("Save", async () => { await team("settings", "PUT", {company: company.value, keep_days: Number(keep.value)}); toast("Saved"); await start(); }, {cls: "primary"})))),
    owner() && h("div", {class: "box"}, h("h2", {}, "Claude"), h("p", {class: "muted"}, "Your agents think with Claude. Its usage is billed to your Claude Console account."), h("div", {class: "actions", style: "margin-top:12px"}, button("Check connection", async () => { const r = await team("settings/claude", "POST"); result.textContent = r.message; result.className = `small ${r.ok ? "good" : "bad"}`; }, {busy: "Checking..."}), result)),
    h("div", {class: "box"}, h("h2", {}, "Team"), h("p", {class: "muted"}, "Owners can change everything. Members can read conversations, reply, and manage appointments."), h("div", {class: "scroll", style: "margin-top:8px"}, h("table", {}, h("tbody", {}, d.users.map(u => h("tr", {}, h("td", {}, u.name), h("td", {}, u.email), h("td", {}, u.role === "owner" ? "Owner" : "Member"), h("td", {}, owner() && u.id !== state.me.user.id && button("Remove", async () => { await team(`users/${u.id}`, "DELETE"); reload(); }, {cls: "danger plain", ask: `Remove ${u.name}'s login?`}))))))),
      owner() && h("div", {class: "form"}, field("Name", n), field("Email", e), field("First password", pw, "At least 10 characters. Share it privately, and ask them to change it."), field("Role", role), h("div", {}, button("Add login", async () => { await team("users", "POST", {name: n.value, email: e.value, password: pw.value, role: role.value}); toast("Login added"); reload(); }, {cls: "primary"})))),
    h("div", {class: "box"}, h("h2", {}, "Your password"), h("div", {class: "form"}, field("Current password", now), field("New password", next, "At least 10 characters."), h("div", {}, button("Change password", async () => { await team("password", "POST", {current: now.value, new: next.value}); now.value = next.value = ""; toast("Password changed. Other devices were logged out."); }, {cls: "primary"}))))));
};
