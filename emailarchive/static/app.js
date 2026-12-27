"use strict";
const $ = s => document.querySelector(s);
let token = sessionStorage.getItem("ea_token") || "";
async function api(path, opts = {}) {
  opts.headers = Object.assign({"X-Requested-With": "emailarchive"}, opts.headers || {});
  if (token) opts.headers.Authorization = "Bearer " + token;
  let r = await fetch(path, opts);
  if (r.status === 401) { token = prompt("Access token:") || ""; sessionStorage.setItem("ea_token", token); return api(path, opts); }
  const data = await r.json().catch(() => ({}));
  const det = data.detail;
  if (!r.ok && det && typeof det === "object" && ["no_location", "reauth"].includes(det.code) && !opts._retried) {
    opts._retried = true;
    if (await chooseLocation(det.code === "reauth" ? "Your NAS sign-in expired. Please sign in again." : "")) return api(path, opts);
    throw new Error("No archive location is connected. Searching and reading still work.");
  }
  if (!r.ok) throw new Error((det && det.message) || det || r.statusText);
  return data;
}
let locDialog = null;
function chooseLocation(note) {
  if (locDialog) return locDialog;
  locDialog = new Promise(async resolve => {
    const info = await fetch("/api/info", {headers: {"X-Requested-With": "emailarchive", ...(token ? {Authorization: "Bearer " + token} : {})}}).then(r => r.json());
    const d = el("dialog"), msg = el("p", {className: "warn", textContent: note || ""});
    const finish = ok => { d.close(); d.remove(); locDialog = null; loadInfo().catch(() => {}); resolve(ok); };
    const home = async () => {
      msg.textContent = "Checking the home location…";
      try { await post("/api/location/home", {}); finish(true); }
      catch (x) { msg.textContent = "Warning: " + x.message + " Choose again, or fix the path in Settings."; ask(); }
    };
    const settings = () => { finish(false); document.querySelector('#tabs button[data-tab="settings"]').click(); };
    const local = async () => {
      try { await post("/api/location/home", {allow_local: true}); finish(true); }
      catch (x) { msg.textContent = "Warning: " + x.message; }
    };
    const setup = () => d.replaceChildren(el("h3", {textContent: "Choose where the archive files go"}),
      el("p", {textContent: "No location has been chosen yet. Set your NAS folder in Settings. Otherwise files go on this computer's own disk: " + info.store_root}), msg,
      el("div", {className: "row"}, el("button", {textContent: "Search only", onclick: () => finish(false)}),
        el("button", {textContent: "Use this computer's disk", onclick: local}), el("button", {textContent: "Open Settings", onclick: settings})));
    const ask = () => d.replaceChildren(el("h3", {textContent: "Are you on your home network?"}),
      el("p", {textContent: "Home: files are read from " + info.store_root + ". Away: files are reached through your UGREENlink."}), msg,
      el("div", {className: "row"}, el("button", {textContent: "Search only", onclick: () => finish(false)}), el("button", {textContent: "Open Settings", onclick: settings}),
        el("button", {textContent: "Away, on my VPN (WebDAV)", onclick: dav}),
        el("button", {textContent: "Away, via UGREENlink (old)", onclick: away}), el("button", {textContent: "Yes, at home", onclick: home})));
    const dav = () => {
      const w = info.webdav || {};
      if (!w.url || !w.username) { msg.textContent = "Warning: set the WebDAV address and username in Settings first."; ask(); return; }
      const pw = el("input", {type: "password", autocomplete: "off"});
      msg.textContent = note || "";
      const go = async () => {
        msg.textContent = "Connecting to " + w.url + "…";
        try { await post("/api/location/webdav", {password: pw.value}); pw.value = ""; finish(true); }
        catch (x) { pw.value = ""; msg.textContent = "Warning: " + x.message + " Check that your VPN is connected, then choose again."; ask(); }
      };
      d.replaceChildren(el("h3", {textContent: "Sign in to your NAS (WebDAV)"}),
        el("p", {className: "note", textContent: `User ${w.username} at ${w.url}. Connect your VPN first. Your password is used once and never saved.`}),
        el("label", {}, "Password", pw), msg,
        el("div", {className: "row"}, el("button", {textContent: "Back", onclick: () => { msg.textContent = ""; ask(); }}), el("button", {textContent: "Connect", onclick: go})));
      pw.focus();
    };
    const away = () => {
      const r = info.remote || {};
      if (!r.link || !r.username || !r.path) { msg.textContent = "Warning: set the UGREENlink address, username and NAS folder in Settings first."; ask(); return; }
      const pw = el("input", {type: "password", autocomplete: "off"}), otp = el("input", {inputMode: "numeric", autocomplete: "one-time-code"});
      msg.textContent = note || "";
      const go = async () => {
        msg.textContent = "Signing in through " + r.link + "… (can take a few seconds)";
        try { await post("/api/location/away", {password: pw.value, otp: otp.value}); pw.value = ""; otp.value = ""; finish(true); }
        catch (x) { pw.value = ""; otp.value = ""; msg.textContent = "Warning: " + x.message + " Choose again."; ask(); }
      };
      d.replaceChildren(el("h3", {textContent: "Sign in to your NAS"}), el("p", {className: "note", textContent: `User ${r.username} · folder ${r.path}. Your password and one-time code are used once and never saved.`}),
        el("label", {}, "Password", pw), el("label", {}, "One-time code", otp), msg,
        el("div", {className: "row"}, el("button", {textContent: "Back", onclick: () => { msg.textContent = ""; ask(); }}), el("button", {textContent: "Sign in", onclick: go})));
      pw.focus();
    };
    d.addEventListener("cancel", e => { e.preventDefault(); finish(false); });
    document.body.append(d); (info.location.setup_needed ? setup : ask)(); d.showModal();
  });
  return locDialog;
}
const post = (p, body) => api(p, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
function el(tag, props = {}, ...kids) {
  const e = Object.assign(document.createElement(tag), props);
  kids.forEach(k => e.append(k)); return e;
}
const fmtSize = n => n < 1024 ? n + " B" : n < 1048576 ? (n / 1024).toFixed(1) + " KB" : (n / 1048576).toFixed(1) + " MB";
function confirmDialog(msg) {
  return new Promise(res => {
    const d = el("dialog", {}, el("p", {textContent: msg}),
      el("div", {className: "row"}, el("button", {textContent: "Cancel", onclick: () => { d.close(); res(false); }}),
        el("button", {className: "danger", textContent: "Confirm", onclick: () => { d.close(); res(true); }})));
    document.body.append(d); d.addEventListener("close", () => d.remove()); d.showModal();
  });
}
function promptDialog(msg, value) {
  return new Promise(res => {
    const inp = el("input", {value, size: 40});
    const d = el("dialog", {}, el("p", {textContent: msg}), inp,
      el("div", {className: "row"}, el("button", {textContent: "Cancel", onclick: () => { d.close(); res(null); }}),
        el("button", {textContent: "OK", onclick: () => { d.close(); res(inp.value); }})));
    document.body.append(d); d.addEventListener("close", () => d.remove()); d.showModal();
  });
}
document.querySelectorAll("#tabs button").forEach(b => b.onclick = () => {
  document.querySelectorAll("#tabs button").forEach(x => x.classList.toggle("active", x === b));
  document.querySelectorAll("main > section").forEach(s => s.hidden = s.id !== "tab-" + b.dataset.tab);
  if (b.dataset.tab === "import") loadSources(); if (b.dataset.tab === "files") loadFiles(""); if (b.dataset.tab === "addresses") loadInfo(); if (b.dataset.tab === "settings") loadInfo();
});
async function loadInfo() {
  const i = await api("/api/info");
  $("#ver").textContent = `v${i.version} · ${i.messages} messages`;
  $("#loc").textContent = i.location.connected ? ({home: "Home: ", away: "Away: ", webdav: "VPN: "}[i.location.mode] || "") + i.location.where : "No file location";
  $("#davurl").value = i.webdav.url; $("#davuser").value = i.webdav.username; $("#davpath").value = i.webdav.path; $("#davtls").checked = !i.webdav.verify_tls;
  $("#remlink").value = i.remote.link; $("#remuser").value = i.remote.username; $("#rempath").value = i.remote.path;
  $("#addrinfo").textContent = `${i.addresses} email addresses and ${i.postal} mailing addresses collected (no duplicates).`;
  $("#storeroot").value = i.store_root; $("#indexpath").textContent = i.index_path; $("#myaddr").value = i.my_addresses.join("\n");
  for (const [id, f] of [["csv", "csv"], ["vcf", "vcf"], ["json", "json"]]) $("#dl-" + id).onclick = e => dl(e, `/api/export/addresses.${f}`, `addresses.${f}`);
  $("#dl-style").onclick = e => dl(e, "/api/export/style-corpus.txt", "my-emails.txt");
  return i;
}
async function dl(e, url, name) {
  e.preventDefault();
  const h = {}; if (token) h.Authorization = "Bearer " + token;
  const r = await fetch(url, {headers: h}); if (!r.ok) throw new Error("Could not read the file (" + r.status + ")"); const a = el("a", {href: URL.createObjectURL(await r.blob()), download: name});
  document.body.append(a); a.click(); a.remove();
}
// Attachment names under an email in a list; a click opens the attachment, not the email.
function attNames(list) {
  const box = el("div", {className: "attnames"});
  const add = part => part.forEach(a => box.append(el("span", {}, "📎 ", el("a", {href: "#", title: "Open " + a.orig_name, textContent: a.orig_name,
    onclick: e => { e.preventDefault(); e.stopPropagation(); openAttachment(a.rel_path, a.orig_name); }}))));
  const all = list || []; add(all.slice(0, 5));
  if (all.length > 5) { const b = el("a", {href: "#", textContent: `and ${all.length - 5} more`, onclick: e => { e.preventDefault(); e.stopPropagation(); b.remove(); add(all.slice(5)); }}); box.append(b); }
  return all.length ? box : "";
}
async function doSearch() {
  const p = new URLSearchParams({q: $("#q").value, sender: $("#sender").value, date_from: $("#dfrom").value, date_to: $("#dto").value, attachments: $("#hasatt").checked, attachment_name: $("#attname").value.trim()});
  const d = await api("/api/search?" + p);
  $("#count").textContent = `${d.total} message(s)`;
  const ul = $("#results"); ul.replaceChildren();
  d.results.forEach(m => ul.append(el("li", {onclick: () => openMsg(m.id)},
    el("div", {textContent: (m.has_attachments ? "📎 " : "") + (m.subject || "(no subject)")}),
    el("div", {className: "meta", textContent: `${m.sender_name || m.sender_email} · ${m.date.slice(0, 10)} · ${m.folder}`}),
    el("div", {className: "snip", textContent: m.snippet || ""}), attNames(m.attachments))));
}
$("#sform").onsubmit = e => { e.preventDefault(); doSearch().catch(x => alert(x.message)); };
async function openAttachment(path, name) {
  const note = el("div", {className: "toast", textContent: "Opening " + name + "…"}); document.body.append(note);
  try { await post("/api/attachments/open", {path}); note.textContent = "Opened " + name; setTimeout(() => note.remove(), 2500); }
  catch (x) { note.remove(); alert(x.message); }
}
const fileLink = (text, fn) => el("a", {href: "#", textContent: text, onclick: e => { e.preventDefault(); fn(); }});
async function openMsg(id, target) {
  const m = await api("/api/messages/" + id), r = target || $("#reader"); r.replaceChildren();
  if (m.attachments.length) {
    const box = el("div", {className: "attbox"}, el("strong", {textContent: `Attachments (${m.attachments.length}) - click a name to open it`}));
    m.attachments.forEach(a => box.append(el("div", {className: "attrow"}, "📎 ", fileLink(`${a.orig_name} (${fmtSize(a.size)})`, () => openAttachment(a.rel_path, a.orig_name)),
      el("button", {type: "button", textContent: "Open", onclick: () => openAttachment(a.rel_path, a.orig_name)}),
      el("button", {type: "button", textContent: "Save as…", onclick: e => dl(e, "/api/attachments/download?path=" + encodeURIComponent(a.rel_path), a.rel_path.split("/").pop()).catch(x => alert(x.message))}))));
    r.append(box);
  }
  r.append(el("iframe", {src: `/view/${id}` + (token ? "?t=" + encodeURIComponent(token) : ""), sandbox: "", title: m.subject || "Message"}));
}
async function openFile(i) {
  if (i.path.startsWith("attachments/")) return openAttachment(i.path, i.name);
  try {
    const m = await api("/api/files/message?path=" + encodeURIComponent(i.path));
    const body = el("div", {className: "msgview"}), d = el("dialog", {className: "wide"}, body,
      el("div", {className: "row"}, el("button", {textContent: "Close", onclick: () => d.close()})));
    document.body.append(d); d.addEventListener("close", () => d.remove()); d.showModal();
    await openMsg(m.id, body);
  } catch (x) { alert(x.message); }
}
async function loadSources() {
  const d = await api("/api/sources"), t = $("#sourcetable");
  t.replaceChildren(el("tr", {}, ...["File", "Size", "Imported", "Messages", "New", "Duplicates", "Status"].map(h => el("th", {textContent: h}))));
  if (!d.sources.length) t.append(el("tr", {}, el("td", {textContent: "Nothing ingested yet.", colSpan: 7})));
  d.sources.forEach(x => t.append(el("tr", {}, el("td", {textContent: x.name, title: x.path + (x.sha256 ? "\nSHA-256 " + x.sha256 : "")}),
    el("td", {className: "num", textContent: x.size ? fmtSize(x.size) : "?"}), el("td", {textContent: (x.imported_at || "").replace("T", " ")}),
    el("td", {className: "num", textContent: x.total}), el("td", {className: "num", textContent: x.added}),
    el("td", {className: "num", textContent: x.duplicates}), el("td", {textContent: x.status}))));
}
const fmtTime = sec => { sec = Math.max(0, Math.round(sec)); return Math.floor(sec / 60) + ":" + String(sec % 60).padStart(2, "0"); };
const fmtLeft = sec => sec < 90 ? "a minute" : sec < 5400 ? Math.round(sec / 60) + " minutes" : (sec / 3600).toFixed(1) + " hours";
function describeJob(j) {
  const n = v => Number(v || 0).toLocaleString();
  const lines = [j.file ? "File: " + j.file : ""];
  let pct = null;
  if (j.status === "queued") lines.push("Starting...");
  else if (j.phase === "hashing") {
    pct = j.bytes_total ? 100 * j.bytes_done / j.bytes_total : null;
    lines.push(`Step 1 of 3: checking the file (${fmtSize(j.bytes_done || 0)} of ${fmtSize(j.bytes_total || 0)})`);
  } else if (j.phase === "counting") lines.push("Step 2 of 3: counting messages...");
  else if (j.phase === "importing" || j.phase === "converting") {
    const label = j.phase === "importing" ? "Step 3 of 3: importing" : "Converting";
    if (j.expected) { pct = 100 * j.processed / j.expected; lines.push(`${label}: ${n(j.processed)} of ${n(j.expected)} messages (${Math.floor(pct)}%)`); }
    else lines.push(`${label}: ${n(j.processed)} messages`);
    if (j.phase === "importing") lines.push(`New ${n(j.added)}, duplicates ${n(j.duplicates)}, attachments saved ${n(j.attachments)}, calendar entries and tasks skipped ${n(j.skipped)}`);
    if (j.folder) lines.push("Folder: " + j.folder);
    if (j.stop && j.status !== "stopped") lines.push("Stopping after the emails being saved now...");
    else if (j.seconds_left != null) lines.push(`Elapsed ${fmtTime(j.elapsed)}, about ${fmtLeft(j.seconds_left)} left`);
    else if (j.phase === "importing" && j.processed < j.expected) lines.push(j.duplicates && !j.added ? "Going past emails that are already in the archive..." : "Working out the time left...");
  }
  if (j.status === "done" && j.result) { pct = 100; lines.push("Finished. " + JSON.stringify(j.result)); }
  if (j.status === "stopped") lines.push(`Stopped. ${n(j.result.added)} new emails were saved. Import the same file again to continue.`);
  if (j.status === "error") lines.push("Error: " + j.error);
  return {text: lines.filter(Boolean).join("\n"), pct};
}
async function runJob(r, onDone) {
  const st = $("#jobstatus"), bar = $("#jobbar");
  const stop = $("#jobstop"); stop.hidden = !!onDone; stop.disabled = false;
  stop.onclick = async () => { stop.disabled = true; try { await post(`/api/jobs/${r.job}/stop`, {}); } catch (x) { stop.disabled = false; alert(x.message); } };
  st.textContent = "Starting..."; bar.hidden = false; bar.removeAttribute("value");
  const t = setInterval(async () => {
    let j;
    try { j = await api("/api/jobs/" + r.job); } catch (x) { st.textContent = "Waiting for the app... " + x.message; return; }
    if (j.status === "skipped") { st.textContent = `Skipped: ${j.file}\n${j.reason}.\nFirst imported ${j.previously.imported_at.replace("T", " ")} as ${j.previously.name} (${j.previously.total} messages). Tick the box above to import it again anyway.`; bar.hidden = true; }
    else if (onDone) { st.textContent = `${j.status}: ${j.processed || 0}/${j.total || "?"} file(s) checked`; bar.hidden = true; }
    else { const d = describeJob(j); st.textContent = d.text; if (d.pct === null) bar.removeAttribute("value"); else bar.value = d.pct; }
    if (["done", "error", "skipped", "stopped"].includes(j.status)) { clearInterval(t); stop.hidden = true; if (!onDone && j.status !== "skipped") bar.hidden = j.status === "error"; loadInfo(); loadSources(); if (onDone) onDone(j); }
  }, 500);
}
$("#pathform").onsubmit = async e => { e.preventDefault(); try { runJob(await post("/api/ingest/path", {path: $("#pstpath").value, force: $("#force").checked})); } catch (x) { alert(x.message); } };
$("#upform").onsubmit = async e => {
  e.preventDefault(); const f = $("#pstfile").files[0]; if (!f) return;
  const fd = new FormData(); fd.append("file", f);
  try { runJob(await api("/api/ingest/upload?force=" + $("#force").checked, {method: "POST", body: fd})); } catch (x) { alert(x.message); }
};
$("#checkform").onsubmit = async e => {
  e.preventDefault();
  try {
    runJob(await post("/api/sources/check", {path: $("#checkpath").value}), j => {
      const t = $("#checktable");
      t.replaceChildren(el("tr", {}, ...["File", "Size", "Already ingested?"].map(h => el("th", {textContent: h}))));
      (j.files || []).forEach(f => t.append(el("tr", {}, el("td", {textContent: f.name}), el("td", {className: "num", textContent: f.size ? fmtSize(f.size) : ""}),
        el("td", {textContent: f.error ? "Error: " + f.error : f.already_ingested ? `YES (as ${f.ingested_as}, ${String(f.ingested_at).slice(0, 10)})` : "No, new"}))));
    });
  } catch (x) { alert(x.message); }
};
let filesReq = 0;
async function loadFiles(path) {
  const req = ++filesReq, crumb = $("#crumb"), t = $("#filetable");
  // The way back is drawn first, so it works while a big folder loads and stays on screen while scrolling.
  const parts = path ? path.split("/") : [];
  crumb.replaceChildren(el("button", {type: "button", textContent: "⬆ Up", disabled: !path, onclick: () => loadFiles(parts.slice(0, -1).join("/"))}), " ", fileLink("Archive", () => loadFiles("")));
  parts.forEach((p, n) => crumb.append(" / ", fileLink(p, () => loadFiles(parts.slice(0, n + 1).join("/")))));
  const status = el("span", {className: "note", textContent: "  Loading…"}); crumb.append(status); t.replaceChildren();
  let d;
  try { d = await api("/api/files?path=" + encodeURIComponent(path)); }
  catch (x) { if (req === filesReq) status.textContent = "  " + x.message; return; }
  if (req !== filesReq) return;  // another folder was opened meanwhile
  const filter = el("input", {placeholder: path.startsWith("messages") ? "Filter by name or attachment" : "Filter by name", size: 24}), more = el("button", {type: "button"});
  const action = async fn => { try { await fn(); loadFiles(path); } catch (x) { alert(x.message); } };
  const row = i => {
    const acts = el("td", {});
    if (!i.is_dir && i.path.startsWith("attachments/")) {
      acts.append(el("button", {textContent: "Rename", onclick: async () => { const n = await promptDialog("New name", i.name); if (n) action(() => post("/api/files/rename", {path: i.path, new_name: n})); }}),
        el("button", {textContent: "Move", onclick: async () => { const n = await promptDialog("Destination folder (inside attachments/)", "attachments/"); if (n) action(() => post("/api/files/move", {path: i.path, destination: n})); }}),
        el("button", {className: "danger", textContent: "Delete", onclick: async () => { if (await confirmDialog(`Delete ${i.name}? This cannot be undone.`)) action(() => post("/api/files/delete", {path: i.path, confirm: true})); }}));
    }
    return el("tr", {}, el("td", {}, i.is_dir ? fileLink("📁 " + i.name, () => loadFiles(i.path)) : fileLink(i.name, () => openFile(i)), attNames(i.attachments)),
      el("td", {className: "num", textContent: i.is_dir ? "" : fmtSize(i.size)}), acts);
  };
  let items = d.items, shown = 0;
  const page = () => {
    items.slice(shown, shown + 200).forEach(i => t.append(row(i)));
    shown = Math.min(shown + 200, items.length);
    status.textContent = `  ${shown.toLocaleString()} of ${items.length.toLocaleString()} shown`;
    more.hidden = shown >= items.length; more.textContent = "Show 200 more";
    if (!more.hidden) t.after(more); else more.remove();
  };
  const draw = () => {
    const q = filter.value.trim().toLowerCase();
    items = q ? d.items.filter(i => i.name.toLowerCase().includes(q) || (i.attachments || []).some(a => a.orig_name.toLowerCase().includes(q))) : d.items; shown = 0;
    t.replaceChildren(el("tr", {}, ...["Name", "Size", ""].map(h => el("th", {textContent: h})))); page();
  };
  more.className = "morefiles"; more.onclick = page; filter.oninput = draw;
  document.querySelectorAll(".morefiles").forEach(b => b.remove());
  crumb.append(" ", filter); draw();
}
$("#verify").onclick = async () => { $("#fileout").textContent = "Verifying…"; $("#fileout").textContent = JSON.stringify(await post("/api/files/verify", {}), null, 2); };
$("#repair").onclick = async () => {
  if (await confirmDialog("Rebuild the search index from the files in the archive? Files are not changed.")) $("#fileout").textContent = JSON.stringify(await post("/api/files/repair", {confirm: true}), null, 2);
};
$("#savesettings").onclick = async () => {
  try { const saved = await post("/api/settings", {store_root: $("#storeroot").value, webdav_url: $("#davurl").value, webdav_username: $("#davuser").value, webdav_path: $("#davpath").value, webdav_verify_tls: !$("#davtls").checked, remote_link: $("#remlink").value, remote_username: $("#remuser").value, remote_path: $("#rempath").value, my_addresses: $("#myaddr").value.split("\n")}); $("#settingsmsg").textContent = saved.warning ? "Saved, but: " + saved.warning : "Saved."; loadInfo(); }
  catch (x) { $("#settingsmsg").textContent = x.message; }
};
$("#changeloc").onclick = () => chooseLocation("");
$("#browseroots").onclick = async () => {
  try {
    const d = await api("/api/remote/roots");
    const dlg = el("dialog", {}, el("p", {textContent: "Pick the NAS folder to hold the archive (you can add a subfolder in the box afterwards)."}),
      ...d.roots.map(r => el("div", {}, el("button", {textContent: r.path, onclick: () => { $("#rempath").value = r.path + "/EmailArchive"; dlg.close(); dlg.remove(); }}))),
      el("div", {className: "row"}, el("button", {textContent: "Close", onclick: () => { dlg.close(); dlg.remove(); }})));
    document.body.append(dlg); dlg.showModal();
  } catch (x) { alert("Sign in to the NAS in away mode first, then try again. (" + x.message + ")"); }
};
// At startup connect to the home location (the NAS share). Ask only when that is not possible.
async function connectAtStartup() {
  const i = await loadInfo();
  if (i.location.connected) return;
  if (i.location.setup_needed) { await chooseLocation(""); return; }
  $("#loc").textContent = "Connecting to " + i.store_root + "…";
  try { await post("/api/location/home", {}); await loadInfo(); }
  catch (x) { $("#loc").textContent = "No file location"; await chooseLocation("Could not connect at startup. " + x.message); }
}
connectAtStartup().catch(x => alert("Startup problem: " + x.message));

// Native window only: Browse buttons use the system file dialogs.
function enableNative() {
  $("#upform").hidden = true;  // uploading copies the whole .pst to this computer's disk first; Browse reads it in place
  document.querySelectorAll("button.native").forEach(b => {
    b.hidden = false;
    b.onclick = async () => {
      try {
        const api = window.pywebview.api;
        if (!api || !api.pick_file) throw new Error("The file dialog is not available in this window. Type the path instead.");
        const p = await (b.dataset.pick === "folder" ? api.pick_folder() : api.pick_file());
        if (p) document.getElementById(b.dataset.target).value = p;
      } catch (x) { alert(x.message || String(x)); }
    };
  });
}
if (window.pywebview) enableNative(); else window.addEventListener("pywebviewready", enableNative);

$("#removeold").onclick = async () => {
  if (!await confirmDialog("Delete the message files made by older versions (the .json and .txt files in the messages folder)? Only files whose message is already in the new format are deleted. Import your PST files again first.")) return;
  try { const r = await post("/api/files/remove-old-format", {confirm: true}); $("#fileout").textContent = `Removed ${r.removed} old file(s). Kept ${r.kept_not_in_new_format} that are not yet in the new format.`; loadFiles(""); }
  catch (x) { alert(x.message); }
};

// In-app browser for folders and network shares (the Windows dialog cannot always reach a NAS).
function netDialog(mode, start) {
  return new Promise(res => {
    const inp = el("input", {className: "netpath", value: start || "", placeholder: "D:\\Mail   or   \\\\nas\\share"});
    const list = el("ul", {id: "netlist"}), msg = el("p", {className: "note"});
    let cur = "";
    const done = v => { d.close(); res(v); };
    async function go(path) {
      try {
        const j = await api("/api/localfs?" + new URLSearchParams({path, files_ext: mode === "pst" ? "pst" : ""}));
        cur = j.path; inp.value = j.path; msg.textContent = "";
        list.replaceChildren();
        if (j.path) list.append(el("li", {textContent: "⬆ Up", onclick: () => go(j.parent || "")}));
        j.folders.forEach(f => list.append(el("li", {textContent: "📁 " + f.name, onclick: () => go(f.path)})));
        j.files.forEach(f => list.append(el("li", {textContent: "📄 " + f.name, onclick: () => done(f.path)})));
        if (!j.folders.length && !j.files.length) list.append(el("li", {textContent: "(empty)"}));
      } catch (x) { msg.textContent = x.message; }
    }
    const d = el("dialog", {}, el("p", {textContent: mode === "pst" ? "Pick a .pst file. Type a network path such as \\\\nas\\share and press Go." : "Pick a folder. Type a network path such as \\\\nas\\share and press Go."}),
      inp, el("button", {type: "button", textContent: "Go", onclick: () => go(inp.value.trim())}), msg, list,
      el("div", {className: "row"}, el("button", {type: "button", textContent: "Cancel", onclick: () => done(null)}),
        ...(mode === "folder" ? [el("button", {type: "button", textContent: "Use this folder", onclick: () => { if (cur) done(cur); }})] : [])));
    inp.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); go(inp.value.trim()); } });
    document.body.append(d); d.addEventListener("close", () => d.remove()); d.showModal();
    go(start || "");
  });
}
document.querySelectorAll("button.netpick").forEach(b => b.onclick = async () => {
  const t = document.getElementById(b.dataset.target);
  const p = await netDialog(b.dataset.mode, b.dataset.mode === "folder" ? t.value : "");
  if (p) t.value = p;
});
loadInfo().then(i => {
  if (i.index_notice) { $("#noticetext").textContent = i.index_notice + " To get the original formatting, import your PST files again (Import tab), then use Remove old-format message files on the Files tab."; $("#notice").hidden = false; }
});
$("#noticeok").onclick = async () => { await post("/api/notice/dismiss", {}); $("#notice").hidden = true; };
