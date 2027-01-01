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
    const info = await fetch("/api/settings", {headers: {"X-Requested-With": "emailarchive", ...(token ? {Authorization: "Bearer " + token} : {})}}).then(r => r.json());
    const d = el("dialog"), msg = el("p", {className: "warn", textContent: note || ""});
    const finish = ok => { d.close(); d.remove(); locDialog = null; loadInfo().catch(() => {}); resolve(ok); };
    const home = async () => {
      msg.textContent = "Checking the home location…";
      try { await post("/api/location/home", {}); finish(true); }
      catch (x) { msg.textContent = "Warning: " + x.message + " Choose again, or fix the path in Settings."; ask(); }
    };
    const settings = () => { finish(false); document.querySelector('#tabs button[data-tab="settings"]').click(); };
    const openBackup = () => { finish(false); document.querySelector('#tabs button[data-tab="backup"]').click(); };
    const local = async () => {
      try { await post("/api/location/home", {allow_local: true}); finish(true); }
      catch (x) { msg.textContent = "Warning: " + x.message; }
    };
    const setup = () => d.replaceChildren(el("h3", {textContent: "Choose where the archive files go"}),
      el("p", {textContent: "No location has been chosen yet. Set your NAS folder in Settings. Otherwise files go on this computer's own disk: " + info.store_root}), msg,
      el("div", {className: "row"}, el("button", {textContent: "Search only", onclick: () => finish(false)}), el("button", {textContent: "Open a backup", onclick: openBackup}),
        el("button", {textContent: "Use this computer's disk", onclick: local}), el("button", {textContent: "Open Settings", onclick: settings})));
    const ask = () => d.replaceChildren(el("h3", {textContent: "How should the app reach your NAS?"}),
      el("p", {textContent: "NAS folder: " + info.store_root + ". Use this at home, and away from home when Tailscale is connected. UGREENlink is the slower backup."}), msg,
      el("div", {className: "row"}, el("button", {textContent: "Search only", onclick: () => finish(false)}), el("button", {textContent: "Open a backup", onclick: openBackup}), el("button", {textContent: "Open Settings", onclick: settings}),
        el("button", {textContent: "UGREENlink (backup)", onclick: away}), el("button", {textContent: "NAS folder (home or Tailscale)", onclick: home})));
    const away = () => {
      const r = {link: info.remote_link, username: info.remote_username, path: info.remote_path};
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
    document.body.append(d); (info.setup_needed ? setup : ask)(); d.showModal();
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
  if (b.dataset.tab === "import") loadSources(); if (b.dataset.tab === "files") loadFiles(""); if (b.dataset.tab === "addresses") { loadInfo(); loadBook(); } if (b.dataset.tab === "backup") openBackupTab().catch(x => alert(x.message)); if (b.dataset.tab === "settings") { loadInfo().catch(() => {}); loadSettings(); }
});
async function loadInfo() {
  const i = await api("/api/info");
  $("#updatebox").hidden = !i.update_needed; $("#viewbox").hidden = !i.backup_view; $("#changeloc").hidden = !!i.backup_view;
  if (i.backup_view) $("#viewtext").textContent = `${i.backup_view.folder}, made ${i.backup_view.made.replace("T", " ").slice(0, 16)}. Nothing in it can be changed.`;
  $("#ver").textContent = `v${i.version} · ${i.messages} messages`;
  $("#loc").textContent = i.location.connected ? ({home: "Home: ", away: "Away: ", backup: "Backup: "}[i.location.mode] || "") + i.location.where : "No file location";
  $("#addrinfo").textContent = `${i.contacts.toLocaleString()} contacts from Outlook. ${i.addresses.toLocaleString()} email addresses and ${i.postal.toLocaleString()} mailing addresses seen in emails.`;
  $("#ncontacts").textContent = i.contacts.toLocaleString(); $("#naddresses").textContent = i.addresses.toLocaleString();
  $("#ndeleted").textContent = `Deleted emails that imports skip: ${i.deleted.toLocaleString()}.`; $("#forgetdeleted").hidden = !i.deleted;
  for (const [id, f] of [["csv", "csv"], ["vcf", "vcf"], ["json", "json"]]) $("#dl-" + id).onclick = e => dl(e, `/api/export/addresses.${f}`, `addresses.${f}`);
  for (const f of ["csv", "vcf", "json"]) $("#dl-c" + f).onclick = e => dl(e, `/api/export/contacts.${f}`, `contacts.${f}`);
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
  const p = new URLSearchParams({q: $("#q").value, sender: $("#sender").value, date_from: $("#dfrom").value, date_to: $("#dto").value, attachments: $("#hasatt").checked, attachment_name: $("#attname").value.trim(), kind: $("#kind").value});
  const d = await api("/api/search?" + p);
  $("#count").textContent = `${d.total} message(s)`;
  const ul = $("#results"); ul.replaceChildren();
  d.results.forEach(m => ul.append(el("li", {onclick: () => openMsg(m.id)},
    el("div", {textContent: (m.has_attachments ? "📎 " : "") + (m.subject || "(no subject)")}, ...(KINDS[m.kind] ? [" ", el("span", {className: "tag", textContent: KINDS[m.kind]})] : []), ...(m.attached_only ? [" ", el("span", {className: "tag", textContent: "attached to another email"})] : [])),
    el("div", {className: "meta", textContent: `${m.sender_name || m.sender_email} · ${m.date.slice(0, 10)} · ${m.folder}`}),
    el("div", {className: "snip", textContent: m.snippet || ""}), attNames(m.attachments))));
}
$("#sform").onsubmit = e => { e.preventDefault(); doSearch().catch(x => alert(x.message)); };
async function openAttachment(path, name) {
  const note = el("div", {className: "toast", textContent: "Opening " + name + "…"}); document.body.append(note);
  try { await post("/api/attachments/open", {path}); note.textContent = "Opened " + name; setTimeout(() => note.remove(), 2500); }
  catch (x) { note.remove(); alert(x.message); }
}
const KINDS = {note: "sticky note", chat: "chat", journal: "journal entry"};
$("#kind").onchange = () => doSearch().catch(x => alert(x.message));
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
  if (m.links.length) {
    const box = el("div", {className: "attbox"}, el("strong", {textContent: `Files that were kept online (${m.links.length}) - the email only had a link, which may no longer work`}));
    m.links.forEach(x => box.append(el("div", {className: "attrow"}, "🔗 ", /^https?:\/\//i.test(x.url) ? el("a", {href: x.url, target: "_blank", rel: "noopener noreferrer", title: x.url, textContent: x.name}) : `${x.name} (${x.url})`)));
    r.append(box);
  }
  const linked = (title, list) => {
    if (!list.length) return;
    const box = el("div", {className: "attbox"}, el("strong", {textContent: title}));
    list.forEach(x => box.append(el("div", {className: "attrow"}, "✉ ", fileLink(`${x.subject || x.name || "(no subject)"}${x.date ? " (" + x.date.slice(0, 10) + ")" : ""}`, () => openMsg(x.id, r).catch(e => alert(e.message))))));
    r.append(box);
  };
  linked(`Attached emails (${m.attached_emails.length}) - click to read`, m.attached_emails); linked("This email is attached to", m.attached_to);
  r.append(el("iframe", {src: `/view/${id}` + (token ? "?t=" + encodeURIComponent(token) : ""), sandbox: "", title: m.subject || "Message"}));
}
async function openFile(i) {
  if (i.path.startsWith("attachments/")) return openAttachment(i.path, i.name);
  try {
    const m = await api("/api/files/message?path=" + encodeURIComponent(i.path));
    const body = el("div", {className: "msgview"}), d = el("dialog", {className: "wide"}, body,
      el("div", {className: "row"}, el("button", {textContent: "Close", onclick: () => d.close()})));
    document.body.append(d); d.addEventListener("close", () => d.remove()); d.showModal();
    if (m.contact) await showContact(m.contact, body, () => { d.close(); loadFiles(i.path.split("/").slice(0, -1).join("/")); }, () => d.close());
    else await openMsg(m.id, body);
  } catch (x) { alert(x.message); }
}
async function loadSources() {
  const d = await api("/api/sources"), t = $("#sourcetable");
  t.replaceChildren(el("tr", {}, ...["File", "Size", "Imported", "Items", "New emails", "Duplicates", "Contacts", "Status"].map(h => el("th", {textContent: h}))));
  if (!d.sources.length) t.append(el("tr", {}, el("td", {textContent: "Nothing ingested yet.", colSpan: 8})));
  $("#againnote").hidden = !d.sources.some(x => x.import_again);
  d.sources.forEach(x => t.append(el("tr", {}, el("td", {textContent: x.name, title: x.path + (x.sha256 ? "\nSHA-256 " + x.sha256 : "")}),
    el("td", {className: "num", textContent: x.size ? fmtSize(x.size) : "?"}), el("td", {textContent: (x.imported_at || "").replace("T", " ")}),
    el("td", {className: "num", textContent: x.total}), el("td", {className: "num", textContent: x.added}),
    el("td", {className: "num", textContent: x.duplicates}), el("td", {className: "num", textContent: x.contacts ?? ""}),
    el("td", {}, x.status + (x.import_again ? ", import again" : ""), ...(x.damaged ? [el("br"), fileLink(`${x.damaged} damaged item(s)`, () => showDamaged(x))] : [])))));
}
async function showDamaged(x) {
  const d = await api(`/api/sources/${x.id}/damaged`), list = el("ul", {});
  d.items.forEach(i => list.append(el("li", {}, `${i.subject || "(no subject)"} · ${(i.date || "").slice(0, 10)} · ${i.folder}`, el("div", {className: "note", textContent: i.problems.join("; ")}))));
  const dlg = el("dialog", {className: "wide"}, el("h3", {textContent: `Damaged items in ${x.name}`}),
    el("p", {textContent: "Parts of these items could not be read from the Outlook file. Everything readable was saved."}), list,
    el("div", {className: "row"}, el("button", {textContent: "Close", onclick: () => dlg.close()})));
  document.body.append(dlg); dlg.addEventListener("close", () => dlg.remove()); dlg.showModal();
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
  } else if (j.phase === "removing") {
    pct = j.total ? 100 * j.done / j.total : null;
    lines.push(({files: "Removing files", index: "Updating the search index", addresses: "Updating the address list"}[j.step] || "Working") + (j.total ? `: ${n(j.done)} of ${n(j.total)}` : "..."));
  } else if (j.phase === "updating") {
    pct = j.total ? 100 * j.done / j.total : null;
    const r = j.updated;
    if (r) lines.push(`${r.stopped ? "Stopped. Update the archive again to continue." : "Finished."} Notes, chats and journal entries: ${n(r.categories)}. Pictures and files added from pasted objects: ${n(r.pictures)}. Signed emails with text added: ${n(r.signed_text)}, files added from signed emails: ${n(r.signed_files)}.`);
    else if (j.status === "running") lines.push(({categories: "Step 1 of 3: finding notes, chats and journal entries", pictures: "Step 2 of 3: looking at attachments without a file type", signed: "Step 3 of 3: reading signed emails"}[j.step]) + (j.total ? `: ${n(j.done)} of ${n(j.total)}` : "..."));
    if (j.stop && j.status === "running") lines.push("Stopping...");
  } else if (j.phase === "finishing" && j.status === "running") lines.push("Finishing...");
  else if (j.phase === "counting") lines.push("Step 2 of 3: counting messages...");
  else if (j.phase === "importing" || j.phase === "converting") {
    const label = j.phase === "importing" ? "Step 3 of 3: importing" : "Converting";
    if (j.expected) { pct = 100 * j.processed / j.expected; lines.push(`${label}: ${n(j.processed)} of ${n(j.expected)} messages (${Math.floor(pct)}%)`); }
    else lines.push(`${label}: ${n(j.processed)} messages`);
    if (j.phase === "importing") lines.push(`New ${n(j.added)}, duplicates ${n(j.duplicates)}, attachments saved ${n(j.attachments)}, emails attached to emails ${n(j.attached_emails)}`,
      `Contacts: new ${n(j.contacts_new)}, added to an existing contact ${n(j.contacts_merged)}, already there ${n(j.contacts_same)}, empty ${n(j.contacts_blank)}`,
      `Skipped: calendar entries, tasks and Outlook logs ${n(j.skipped)}, news feeds and left-out folders ${n(j.feeds)}, delivery failure and mailbox-full notices ${n(j.notices)}, deleted earlier ${n(j.deleted)}` + (j.damaged ? `. Damaged items: ${n(j.damaged)}` : ""));
    if (j.folder) lines.push("Folder: " + j.folder);
    if (j.stop && j.status !== "stopped") lines.push("Stopping after the emails being saved now...");
    else if (j.seconds_left != null) lines.push(`Elapsed ${fmtTime(j.elapsed)}, about ${fmtLeft(j.seconds_left)} left`);
    else if (j.phase === "importing" && j.processed < j.expected) lines.push(j.duplicates && !j.added ? "Going past emails that are already in the archive..." : "Working out the time left...");
  }
  if (j.status === "done" && j.result) { pct = 100; lines.push(...describeResult(j.result)); }
  if (j.status === "stopped" && j.result) lines.push(`Stopped. ${n(j.result.added)} new emails were saved. Import the same file again to continue.`);
  if (j.status === "error") lines.push("Error: " + j.error);
  return {text: lines.filter(Boolean).join("\n"), pct};
}
function describeResult(r) {
  const n = v => Number(v || 0).toLocaleString();
  return [`Finished. ${n(r.total)} items read.`, `Emails: ${n(r.added)} new, ${n(r.duplicates)} already in the archive, ${n(r.attached_emails)} found attached to other emails.`, r.completed ? `Emails already in the archive that were missing something, now completed: ${n(r.completed)}.` : "",
    `Attachments saved: ${n(r.attachments)}.`, `Contacts: ${n(r.contacts_new)} new, ${n(r.contacts_merged)} added to an existing contact, ${n(r.contacts_same)} already there, ${n(r.contacts_blank)} empty.`,
    `Skipped: ${n(r.skipped)} calendar entries, tasks and Outlook logs, ${n(r.feeds)} from news feeds and left-out folders, ${n(r.notices)} delivery failure and mailbox-full notices, ${n(r.deleted)} deleted earlier.`, r.damaged ? `Damaged: ${n(r.damaged)}. See the list below for details.` : ""];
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
$("#updatego").onclick = async () => {
  try { const r = await post("/api/update", {}); document.querySelector('#tabs button[data-tab="import"]').click(); $("#updatebox").hidden = true; runJob(r); }
  catch (x) { alert(x.message); }
};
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
        el("td", {textContent: f.error ? "Error: " + f.error : f.already_ingested ? `YES (as ${f.ingested_as}, ${String(f.ingested_at).slice(0, 10)})` : f.import_again ? "Yes, by an earlier version. Import it again to add what that version left out" : "No, new"}))));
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
// Settings boxes. They are filled only from /api/settings, which answers at once, and never while they hold unsaved changes.
// (Before 1.4.3 they were filled from /api/info. With a large archive its answer could arrive after Save, with the old values.)
const SETTINGS = {store_root: "#storeroot", remote_link: "#remlink", remote_username: "#remuser", remote_path: "#rempath", my_addresses: "#myaddr", skip_folders: "#skipfolders"};
const shownSettings = {};  // what each box showed when it was last filled
let settingsReq = 0;
const settingText = v => Array.isArray(v) ? v.join("\n") : v || "";
const changedSettings = () => Object.keys(SETTINGS).filter(k => k in shownSettings && $(SETTINGS[k]).value !== shownSettings[k]);
function fillSettings(s, sent = {}) {
  for (const [k, sel] of Object.entries(SETTINGS)) {
    const box = $(sel), v = settingText(s[k]);
    if (!(k in shownSettings) ? !box.value : box.value === shownSettings[k] || box.value === sent[k]) { box.value = v; shownSettings[k] = box.value; }
    else shownSettings[k] = v.replace(/\r\n?/g, "\n");
  }
}
function settingsErrors(errors) {
  document.querySelectorAll(".fielderror").forEach(x => x.remove());
  for (const [k, text] of Object.entries(errors)) $(SETTINGS[k]).closest("label").append(el("span", {className: "fielderror", textContent: text}));
}
async function loadSettings() {
  const req = ++settingsReq;
  try {
    const s = await api("/api/settings");
    if (req !== settingsReq) return;  // something newer was loaded or saved meanwhile
    fillSettings(s); $("#indexpath").textContent = s.index_path; $("#savesettings").disabled = $("#removeskipped").disabled = false;
  } catch (x) { $("#settingsmsg").textContent = "The settings could not be read: " + x.message; }
}
async function saveSettings(keys) {
  const msg = $("#settingsmsg"), sent = {}, body = {};
  for (const k of changedSettings().filter(k => !keys || keys.includes(k))) {
    sent[k] = $(SETTINGS[k]).value; body[k] = ["my_addresses", "skip_folders"].includes(k) ? sent[k].split("\n") : sent[k];
  }
  settingsErrors({});
  if (!Object.keys(body).length) { msg.textContent = "Nothing has changed. These settings are saved."; return true; }
  msg.textContent = "Saving…"; $("#savesettings").disabled = true; settingsReq++;
  try {
    const r = await post("/api/settings", body);
    for (const k of Object.keys(r.errors)) delete sent[k];  // what was entered stays in the box
    fillSettings(r.settings, sent); settingsErrors(r.errors);
    msg.textContent = !r.ok ? "Not everything was saved. See the red text above." : r.warning ? "Saved, but: " + r.warning : "Saved.";
    loadInfo().catch(() => {});
    return r.ok;
  } catch (x) { msg.textContent = "Not saved: " + x.message; return false; }
  finally { $("#savesettings").disabled = false; }
}
$("#savesettings").onclick = () => saveSettings();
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
  $("#upform").hidden = true;  // uploading copies the whole file to this computer's disk first; Browse reads it in place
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
        const j = await api("/api/localfs?" + new URLSearchParams({path, files_ext: mode === "mail" ? "mail" : ""}));
        cur = j.path; inp.value = j.path; msg.textContent = "";
        list.replaceChildren();
        if (j.path) list.append(el("li", {textContent: "⬆ Up", onclick: () => go(j.parent || "")}));
        j.folders.forEach(f => list.append(el("li", {textContent: "📁 " + f.name, onclick: () => go(f.path)})));
        j.files.forEach(f => list.append(el("li", {textContent: "📄 " + f.name, onclick: () => done(f.path)})));
        if (!j.folders.length && !j.files.length) list.append(el("li", {textContent: "(empty)"}));
      } catch (x) { msg.textContent = x.message; }
    }
    const d = el("dialog", {}, el("p", {textContent: mode === "mail" ? "Pick a .pst, .ost or .msg file, or open a folder of .msg files and press Use this folder. Type a network path such as \\\\nas\\share and press Go." : "Pick a folder. Type a network path such as \\\\nas\\share and press Go."}),
      inp, el("button", {type: "button", textContent: "Go", onclick: () => go(inp.value.trim())}), msg, list,
      el("div", {className: "row"}, el("button", {type: "button", textContent: "Cancel", onclick: () => done(null)}),
        ...(mode === "folder" || mode === "mail" ? [el("button", {type: "button", textContent: "Use this folder", onclick: () => { if (cur) done(cur); }})] : [])));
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

// ---- address book ----
const FIELD_NAMES = {name_prefix: "Title", first_name: "First name", middle_name: "Middle name", last_name: "Last name", name_suffix: "Suffix", full_name: "Full name",
  nickname: "Nickname", company: "Company", department: "Department", job_title: "Job title", email: "Email", phone: "Phone", address: "Address", website: "Website", im: "Instant messaging",
  birthday: "Birthday", anniversary: "Anniversary", spouse: "Spouse", children: "Children", hobbies: "Hobbies", assistant: "Assistant", manager: "Manager", office: "Office",
  profession: "Profession", location: "Location", language: "Language", referred_by: "Referred by", government_id: "Government ID", employee_id: "Employee ID", customer_id: "Customer ID",
  computer: "Computer", custom: "User field", category: "Category", member: "Member", file_as: "Filed as", notes: "Notes"};
const FIELD_ORDER = ["email", "phone", "address", "company", "job_title", "department", "website", "im", "member"];
let book = "contacts", bookShown = 0, bookReq = 0;
async function loadBook(more) {
  const req = ++bookReq; if (!more) bookShown = 0;
  const d = await api(`/api/${book}?` + new URLSearchParams({q: $("#abq").value.trim(), limit: 100, offset: bookShown}));
  if (req !== bookReq) return;
  const ul = $("#abresults"); if (!more) { ul.replaceChildren(); ul.scrollTop = 0; $("#abdetail").textContent = book === "contacts" ? "Select a contact." : "Select an address."; }
  d.results.forEach(c => {
    const meta = book === "contacts" ? [c.kind === "group" ? `Group, ${c.members} member(s)` : "", c.company !== c.name ? c.company : "", ...c.emails, ...c.phones] : [c.name ? c.email : "", `in ${c.count.toLocaleString()} email(s)`];
    const b = el("button", {type: "button"}, el("div", {textContent: c.name || c.email}), el("div", {className: "meta", textContent: meta.filter(Boolean).join(" · ")}));
    b.onclick = () => {
      ul.querySelectorAll("button").forEach(x => x.classList.toggle("on", x === b));
      if (book === "contacts") showContact(c.id, $("#abdetail"), () => { loadInfo(); loadBook(); }).catch(x => alert(x.message));
      else $("#abdetail").replaceChildren(el("div", {className: "card"}, el("h2", {textContent: c.name || c.email}), el("p", {textContent: c.email}), findButton(c.email)));
    };
    ul.append(el("li", {}, b));
  });
  bookShown += d.results.length; $("#abmore").hidden = bookShown >= d.total;
  $("#abcount").textContent = d.total ? `${bookShown.toLocaleString()} of ${d.total.toLocaleString()} shown` : $("#abq").value.trim() ? "Nothing found." : book === "contacts" ? "No contacts yet. They are added when you import an Outlook file." : "No addresses yet.";
}
const findButton = (address, before) => el("button", {type: "button", textContent: "Find emails from " + address, onclick: () => {
  if (before) before(); ["#q", "#dfrom", "#dto", "#attname"].forEach(s => $(s).value = ""); $("#hasatt").checked = false; $("#sender").value = address;
  document.querySelector('#tabs button[data-tab="search"]').click(); doSearch().catch(x => alert(x.message));
}});
async function showContact(id, target, afterDelete, leave) {
  const c = await api("/api/contacts/" + id), dl2 = el("dl"), of = f => c.fields.filter(x => x.field === f);
  const rank = f => f.field === "notes" ? 99 : f.field === "file_as" ? 98 : (FIELD_ORDER.indexOf(f.field) + 1 || 50);

  c.fields.filter(f => !(f.field === "full_name" && f.value === c.name)).map((f, n) => [f, n]).sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1])
    .forEach(([f]) => dl2.append(el("dt", {textContent: (FIELD_NAMES[f.field] || f.field) + (f.label ? ` (${f.label})` : "")}), el("dd", {textContent: f.value})));
  const card = el("div", {className: "card"}, el("h2", {textContent: c.name}), ...(c.kind === "group" ? [el("span", {className: "tag", textContent: "Contact group"})] : []), dl2);
  if (c.attachments.length) c.attachments.forEach(a => card.append(el("div", {className: "attrow"}, "📎 ", fileLink(`${a.orig_name} (${fmtSize(a.size)})`, () => openAttachment(a.rel_path, a.orig_name)))));
  of("email").slice(0, 5).forEach(e => card.append(findButton(e.value, leave)));
  card.append(el("p", {className: "note", textContent: "From " + [...new Set(c.sources.map(s => s.file))].join(", ")}),
    el("button", {type: "button", className: "danger", textContent: "Delete contact", onclick: async () => {
      if (!await confirmDialog(`Delete ${c.name} from the address book? It comes back if you import its Outlook file again.`)) return;
      try { await post("/api/contacts/delete", {id, confirm: true}); afterDelete(); } catch (x) { alert(x.message); }
    }}));
  target.replaceChildren(card);
}
$("#abform").onsubmit = e => { e.preventDefault(); loadBook().catch(x => alert(x.message)); };
$("#abmore").onclick = () => loadBook(true).catch(x => alert(x.message));
document.querySelectorAll("#abmode button").forEach(b => b.onclick = () => {
  book = b.dataset.kind; document.querySelectorAll("#abmode button").forEach(x => x.classList.toggle("on", x === b));
  $("#abq").placeholder = book === "contacts" ? "Name, company, email, phone, city, notes" : "Name or email address"; loadBook().catch(x => alert(x.message));
});

$("#forgetdeleted").onclick = async () => {
  if (!await confirmDialog("Allow all deleted emails to be imported again? They come back when you import a file that has them.")) return;
  try { await post("/api/deleted/forget", {confirm: true}); loadInfo(); } catch (x) { alert(x.message); }
};
$("#removeskipped").onclick = async () => {
  const st = $("#removestatus"), b = $("#removeskipped");
  try {
    if (!await saveSettings(["skip_folders"])) { st.textContent = "The list could not be saved. See the message at the bottom."; return; }
    st.textContent = "Counting…";
    const c = await api("/api/cleanup/folders");
    if (!c.total) { st.textContent = "Nothing from these folders is in the archive."; return; }
    st.textContent = "";
    const names = Object.entries(c.folders).slice(0, 8).map(([f, n]) => `${f.split("/").pop()}: ${n.toLocaleString()}`).join(", ");
    if (!await confirmDialog(`Delete ${c.total.toLocaleString()} items from the archive (${names}${Object.keys(c.folders).length > 8 ? ", and others" : ""})? Their files are deleted from the archive location. This cannot be undone.`)) return;
    b.disabled = true;
    const r = await post("/api/cleanup/folders", {confirm: true});
    const t = setInterval(async () => {
      let j; try { j = await api("/api/jobs/" + r.job); } catch (x) { return; }
      st.textContent = j.status === "done" ? `Removed ${j.removed.toLocaleString()} items.` : j.status === "error" ? "Error: " + j.error : describeJob(j).text;
      if (j.status !== "running") { clearInterval(t); b.disabled = false; loadInfo(); }
    }, 1000);
  } catch (x) { st.textContent = x.message; b.disabled = false; }
};

// ---- backup ----
const size = n => n < 1073741824 ? fmtSize(n) : (n / 1073741824).toFixed(1) + " GB", when = t => t.replace("T", " ").slice(0, 16);
let bReq = 0, bJob = null;
function backupButtons(s) {
  const busy = !!bJob; $("#brun").disabled = busy;
  for (const [id, ok] of [["#bcheck", s && s.exists], ["#bopen", s && s.can_open], ["#bclean", s && s.removed]]) $(id).disabled = busy || !ok;
}
async function showBackup() {
  const req = ++bReq, box = $("#binfo"), path = $("#bpath").value.trim();
  backupButtons(null);
  if (!path) { box.textContent = "Choose a drive first."; return null; }
  box.textContent = "Looking at the drive…";
  let s;
  try { s = await post("/api/backup/status", {path}); } catch (x) { if (req === bReq) box.replaceChildren(el("p", {className: "warn", textContent: x.message})); return null; }
  if (req !== bReq) return null;
  const n = v => v.toLocaleString(), lines = [`Backup folder: ${s.folder}. Free space: ${size(s.free)}.`];
  if (!s.exists) lines.push("There is no backup here yet.");
  else {
    lines.push(s.last ? `Last finished backup: ${when(s.last)}. ${n(s.files)} files, ${size(s.bytes)}.` : `No finished backup yet. ${n(s.files)} files so far, ${size(s.bytes)}.`);
    if (s.unfinished) lines.push("The latest backup did not finish. Back up now continues it.");
    lines.push(s.checked ? `Last check without problems: ${when(s.checked)}.` : "Not checked yet.");
    if (s.removed) lines.push(`Kept although deleted or changed in the archive: ${n(s.removed)} file(s), ${size(s.removed_bytes)}.`);
  }
  box.replaceChildren(...lines.map(t => el("div", {textContent: t})), s.encryption === "on" ? el("div", {textContent: "Encryption: BitLocker is on."})
    : el("div", {className: "warnbox", textContent: s.encryption === "off" ? "Warning: this drive is not encrypted. Anyone who finds it can read your email. Turn on BitLocker for it in Windows first." : "Warning: the app cannot tell whether this drive is encrypted."}));
  backupButtons(s);
  return s;
}
async function openBackupTab() {
  if (!$("#bpath").value) {
    const req = bReq, saved = (await api("/api/settings")).backup_folder;
    if (req === bReq && !$("#bpath").value) $("#bpath").value = saved;  // never replace what was entered in the meantime
  }
  if (!bJob && $("#bpath").value) await showBackup(); else if (!bJob) backupButtons(null);
}
const B_STEPS = {start: "Starting", recheck: "Looking again at the last files of the backup that did not finish", scan: "Step 1 of 4: listing the archive files", scan_drive: "Step 2 of 4: listing the files on the drive",
  copy: "Step 3 of 4: copying and comparing", compare: "Step 4 of 4: comparing with the search index", index: "Step 4 of 4: copying the search index", index_check: "Checking the search index", check: "Reading and comparing", clean: "Deleting from the backup"};
function describeBackup(j) {
  const n = v => Number(v || 0).toLocaleString(), lines = [], r = j.backup;
  if (j.status === "running") {
    lines.push(`${B_STEPS[j.step] || "Working"}${j.total ? `: ${j.step === "index" ? Math.floor(100 * j.done / j.total) + "%" : `${n(j.done)} of ${n(j.total)} files`}` : j.done ? `: ${n(j.done)} files` : "…"}`);
    if (j.bytes) lines.push(size(j.bytes));
    lines.push("Elapsed " + fmtTime(j.elapsed)); if (j.stop) lines.push("Stopping…");
  } else if (j.status === "error") lines.push("Error: " + j.error);
  else if (r.kind === "check") lines.push(r.stopped ? `Stopped after ${n(r.checked)} of ${n(r.total)} files.` : r.problems ? `${n(r.checked)} files checked. Problems: ${n(r.problems)}. Back up again to replace damaged files.` : `All ${n(r.checked)} files and the search index are good.`);
  else if (r.kind === "clean") lines.push(`${r.stopped ? "Stopped. " : ""}Deleted from the backup: ${n(r.deleted)} file(s), ${size(r.bytes)}.` + (r.kept ? ` Kept because the archive still uses them: ${n(r.kept)}.` : ""));
  else if (r.stopped) lines.push(`Stopped. ${n(r.copied)} files were copied. Back up now continues from there.`);
  else lines.push(`Backup finished. ${n(r.copied)} of ${n(r.total)} files were new or changed (${size(r.bytes)}).` + (r.removed_kept ? ` Kept although deleted from the archive: ${n(r.removed_kept)}.` : ""), r.problems ? `Problems: ${n(r.problems)}. See the list.` : "Every copy matches its original.");
  if (r && r.problem_list && r.problem_list.length) lines.push("", ...r.problem_list.map(p => `${p.path}: ${p.error}`), r.problems > r.problem_list.length ? `and ${n(r.problems - r.problem_list.length)} more` : "");
  return lines.join("\n");
}
async function runBackupJob(url, body) {
  const st = $("#bstatus"), bar = $("#bbar"), stop = $("#bstop");
  let r; try { r = await post(url, body); } catch (x) { st.textContent = x.message; return; }
  bJob = r.job; backupButtons(null); stop.hidden = bar.hidden = stop.disabled = false; bar.removeAttribute("value"); st.textContent = "Starting…";
  stop.onclick = async () => { stop.disabled = true; try { await post(`/api/jobs/${r.job}/stop`, {}); } catch (x) { stop.disabled = false; alert(x.message); } };
  const t = setInterval(async () => {
    let j; try { j = await api("/api/jobs/" + r.job); } catch (x) { return; }
    if (bJob !== r.job) return;
    st.textContent = describeBackup(j);
    if (j.total) bar.value = 100 * j.done / j.total; else bar.removeAttribute("value");
    if (j.status !== "running") { clearInterval(t); bJob = null; stop.hidden = bar.hidden = true; showBackup(); }
  }, 1000);
}
$("#bform").onsubmit = e => { e.preventDefault(); showBackup(); };
$("#bpath").oninput = () => { bReq++; $("#binfo").textContent = ""; backupButtons(null); };
$("#brun").onclick = async () => {
  const s = await showBackup(); if (!s) return;
  if (s.encryption !== "on" && !await confirmDialog((s.encryption === "off" ? "This drive is not encrypted." : "The app cannot tell whether this drive is encrypted.") + " Anyone who finds an unencrypted drive can read all of your email. Back up to it anyway?")) return;
  runBackupJob("/api/backup/run", {path: s.folder, not_encrypted: s.encryption !== "on"});
};
$("#bcheck").onclick = () => runBackupJob("/api/backup/check", {path: $("#bpath").value.trim()});
$("#bclean").onclick = async () => {
  const s = await showBackup(); if (!s || !s.removed) return;
  if (await confirmDialog(`Delete ${s.removed.toLocaleString()} file(s) (${size(s.removed_bytes)}) from the backup in ${s.folder}? They were deleted or replaced in the archive, so this may be the only copy. This cannot be undone.`)) runBackupJob("/api/backup/clean", {path: s.folder, confirm: true});
};
function clearShown() { $("#results").replaceChildren(); $("#count").textContent = ""; $("#reader").textContent = "Select a message."; }
$("#bopen").onclick = async () => {
  try { await post("/api/backup/open", {path: $("#bpath").value.trim()}); clearShown(); await loadInfo(); document.querySelector('#tabs button[data-tab="search"]').click(); } catch (x) { alert(x.message); }
};
$("#viewclose").onclick = async () => { try { await post("/api/backup/close", {}); clearShown(); await loadInfo(); document.querySelector('#tabs button[data-tab="search"]').click(); } catch (x) { alert(x.message); } };
