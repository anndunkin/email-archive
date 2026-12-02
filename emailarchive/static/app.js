"use strict";
const $ = s => document.querySelector(s);
let token = sessionStorage.getItem("ea_token") || "";
async function api(path, opts = {}) {
  opts.headers = Object.assign({"X-Requested-With": "emailarchive"}, opts.headers || {});
  if (token) opts.headers.Authorization = "Bearer " + token;
  let r = await fetch(path, opts);
  if (r.status === 401) { token = prompt("Access token:") || ""; sessionStorage.setItem("ea_token", token); return api(path, opts); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || r.statusText);
  return data;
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
  $("#addrinfo").textContent = `${i.addresses} email addresses and ${i.postal} mailing addresses collected (no duplicates).`;
  $("#storeroot").value = i.store_root; $("#indexpath").textContent = i.index_path; $("#myaddr").value = i.my_addresses.join("\n");
  for (const [id, f] of [["csv", "csv"], ["vcf", "vcf"], ["json", "json"]]) $("#dl-" + id).onclick = e => dl(e, `/api/export/addresses.${f}`, `addresses.${f}`);
  $("#dl-style").onclick = e => dl(e, "/api/export/style-corpus.txt", "my-emails.txt");
}
async function dl(e, url, name) {
  e.preventDefault();
  const h = {}; if (token) h.Authorization = "Bearer " + token;
  const r = await fetch(url, {headers: h}); const a = el("a", {href: URL.createObjectURL(await r.blob()), download: name});
  document.body.append(a); a.click(); a.remove();
}
async function doSearch() {
  const p = new URLSearchParams({q: $("#q").value, sender: $("#sender").value, date_from: $("#dfrom").value, date_to: $("#dto").value, attachments: $("#hasatt").checked});
  const d = await api("/api/search?" + p);
  $("#count").textContent = `${d.total} message(s)`;
  const ul = $("#results"); ul.replaceChildren();
  d.results.forEach(m => ul.append(el("li", {onclick: () => openMsg(m.id)},
    el("div", {textContent: (m.has_attachments ? "📎 " : "") + (m.subject || "(no subject)")}),
    el("div", {className: "meta", textContent: `${m.sender_name || m.sender_email} · ${m.date.slice(0, 10)} · ${m.folder}`}),
    el("div", {className: "snip", textContent: m.snippet || ""}))));
}
$("#sform").onsubmit = e => { e.preventDefault(); doSearch().catch(x => alert(x.message)); };
async function openMsg(id) {
  const m = await api("/api/messages/" + id), r = $("#reader"); r.replaceChildren();
  const rc = k => m.recipients.filter(x => x.kind === k).map(x => x.name ? `${x.name} <${x.email}>` : x.email).join(", ");
  r.append(el("h3", {textContent: m.subject || "(no subject)"}),
    el("div", {className: "meta", textContent: `From: ${m.sender_name} <${m.sender_email}>`}),
    el("div", {className: "meta", textContent: `Date: ${m.date}`}), el("div", {className: "meta", textContent: "To: " + rc("to")}),
    el("div", {className: "meta", textContent: "Cc: " + rc("cc")}), el("pre", {textContent: m.body}));
  m.attachments.forEach(a => r.append(el("div", {}, "📎 ", el("a", {href: "#", textContent: `${a.orig_name} (${fmtSize(a.size)})`,
    onclick: e => dl(e, "/api/attachments/download?path=" + encodeURIComponent(a.rel_path), a.rel_path.split("/").pop())}))));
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
async function runJob(r, onDone) {
  const st = $("#jobstatus");
  const t = setInterval(async () => {
    const j = await api("/api/jobs/" + r.job);
    if (j.status === "skipped") st.textContent = `Skipped: ${j.file}\n${j.reason}.\nFirst imported ${j.previously.imported_at.replace("T", " ")} as ${j.previously.name} (${j.previously.total} messages). Tick the box above to import it again anyway.`;
    else if (onDone) st.textContent = `${j.status}: ${j.processed || 0}/${j.total || "?"} file(s) checked`;
    else st.textContent = JSON.stringify(j, null, 2);
    if (["done", "error", "skipped"].includes(j.status)) { clearInterval(t); loadInfo(); loadSources(); if (onDone) onDone(j); }
  }, 1000);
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
async function loadFiles(path) {
  const d = await api("/api/files?path=" + encodeURIComponent(path));
  $("#crumb").textContent = "/" + d.path;
  const t = $("#filetable"); t.replaceChildren(el("tr", {}, ...["Name", "Size", ""].map(h => el("th", {textContent: h}))));
  if (d.path) t.append(el("tr", {}, el("td", {}, el("a", {href: "#", textContent: "..", onclick: e => { e.preventDefault(); loadFiles(d.path.split("/").slice(0, -1).join("/")); }}))));
  d.items.forEach(i => {
    const acts = el("td", {});
    if (!i.is_dir && i.path.startsWith("attachments/")) {
      acts.append(el("button", {textContent: "Rename", onclick: async () => { const n = await promptDialog("New name", i.name); if (n) try { await post("/api/files/rename", {path: i.path, new_name: n}); loadFiles(d.path); } catch (x) { alert(x.message); } }}),
        el("button", {textContent: "Move", onclick: async () => { const n = await promptDialog("Destination folder (inside attachments/)", "attachments/"); if (n) try { await post("/api/files/move", {path: i.path, destination: n}); loadFiles(d.path); } catch (x) { alert(x.message); } }}),
        el("button", {className: "danger", textContent: "Delete", onclick: async () => { if (await confirmDialog(`Delete ${i.name}? This cannot be undone.`)) try { await post("/api/files/delete", {path: i.path, confirm: true}); loadFiles(d.path); } catch (x) { alert(x.message); } }}));
    }
    const name = i.is_dir ? el("a", {href: "#", textContent: "📁 " + i.name, onclick: e => { e.preventDefault(); loadFiles(i.path); }}) : document.createTextNode(i.name);
    t.append(el("tr", {}, el("td", {}, name), el("td", {className: "num", textContent: i.is_dir ? "" : fmtSize(i.size)}), acts));
  });
}
$("#verify").onclick = async () => { $("#fileout").textContent = "Verifying…"; $("#fileout").textContent = JSON.stringify(await post("/api/files/verify", {}), null, 2); };
$("#repair").onclick = async () => {
  if (await confirmDialog("Rebuild the search index from the files in the archive? Files are not changed.")) $("#fileout").textContent = JSON.stringify(await post("/api/files/repair", {confirm: true}), null, 2);
};
$("#savesettings").onclick = async () => {
  try { await post("/api/settings", {store_root: $("#storeroot").value, my_addresses: $("#myaddr").value.split("\n")}); $("#settingsmsg").textContent = "Saved."; loadInfo(); }
  catch (x) { $("#settingsmsg").textContent = x.message; }
};
loadInfo().catch(() => {});
