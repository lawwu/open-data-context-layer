// The catalog's web page. It reads the HTTP API and renders with DOM nodes only: every value from the catalog is set
// as text, never parsed as HTML, because descriptions and names are whatever people and importers registered.
"use strict";

const main = document.getElementById("main");
const tooltip = document.getElementById("tooltip");
const SVG = "http://www.w3.org/2000/svg";

// ---- small helpers --------------------------------------------------------------------------------------------
function h(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name === "class") node.className = value;
    else if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else node.setAttribute(name, value === true ? "" : String(value));
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function s(tag, attrs, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined) continue;
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else node.setAttribute(name, String(value));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

// Who is signed in: with single sign-on, the browser's session cookie; otherwise an API token pasted once and kept
// for this tab only (sessionStorage), sent as a bearer token.
const TOKEN = "odcl-token";
async function api(path, { method = "GET", body, retried = false, signal } = {}) {
  const token = sessionStorage.getItem(TOKEN);
  const headers = { Accept: "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}),
                    ...(body !== undefined ? { "Content-Type": "application/json" } : {}) };
  const response = await fetch(path, { method, headers, signal, body: body !== undefined ? JSON.stringify(body) : undefined, credentials: "same-origin" });
  const answer = await response.json().catch(() => ({ error: { message: `${response.status} ${response.statusText}` } }));
  signal?.throwIfAborted();
  if (response.status === 401 && !retried) {
    if (answer.error?.sign_in && !token) {
      location.href = `${answer.error.sign_in}?next=${enc(location.pathname + location.hash)}`;
      return new Promise(() => {});  // leaving the page
    }
    sessionStorage.removeItem(TOKEN);
    const given = window.prompt(`${answer.error?.message || "Sign in"}\n\nPaste an odcl API token (odcl users token):`);
    if (given && given.trim()) {
      sessionStorage.setItem(TOKEN, given.trim());
      showAccount();
      return api(path, { method, body, retried: true, signal });
    }
  }
  if (!response.ok) throw Object.assign(new Error(answer.error?.message || response.statusText), { code: answer.error?.code, status: response.status });
  return answer;
}

const enc = encodeURIComponent;
const entryHref = (key) => `#/entry/${enc(key)}`;
const short = (key) => String(key).replace(/^(table|column|project|term|domain):/, "");
const kindOf = (key) => String(key).split(":", 1)[0];
const AGO = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });

// A moment for a reader: how long ago within the last week, the date before that; the exact time on hover.
function when(iso) {
  if (!iso) return "—";
  const at = new Date(iso), now = new Date();
  const sameYear = at.getFullYear() === now.getFullYear();
  const exact = at.toLocaleString(undefined, { month: "short", day: "numeric", ...(sameYear ? {} : { year: "numeric" }), hour: "numeric", minute: "2-digit" });
  const minutes = Math.round((now - at) / 60000);
  const text = minutes < 0 || minutes >= 7 * 24 * 60 ? exact : minutes < 1 ? "just now" : minutes < 60 ? AGO.format(-minutes, "minute")
    : minutes < 24 * 60 ? AGO.format(-Math.round(minutes / 60), "hour") : AGO.format(-Math.round(minutes / 1440), "day");
  return h("span", { class: "nowrap", title: text === exact ? at.toISOString() : `${exact} (${at.toISOString()})` }, text);
}
const plural = (n, word, many = `${word}s`) => `${n.toLocaleString()} ${n === 1 ? word : many}`;

function kindBadge(kind) {
  return h("span", { class: `kind ${kind}` }, kind);
}

function entryLink(key, text) {
  return h("a", { href: entryHref(key) }, text ?? short(key));
}

// ---- links to the Google Cloud console ------------------------------------------------------------------------
// Built from the identifiers the catalog already holds; each answers null when the identifier is not one it knows.
const CONSOLE = "https://console.cloud.google.com";
const gcs = (uri) => /^gs:\/\/([^/]+)\/?(.*)$/.exec(uri || "");
const path = (p) => p.split("/").map(enc).join("/");
const gcp = {
  table(name) {  // project.dataset.table; a domain-scoped project keeps its dots and colon
    const parts = String(name || "").replace(/^table:/, "").split(".");
    if (parts.length < 3) return null;
    const t = parts.pop(), d = parts.pop(), p = parts.join(".");
    return `${CONSOLE}/bigquery?project=${enc(p)}&ws=${enc(`!1m5!1m4!4m3!1s${p}!2s${d}!3s${t}`)}`;  // the console's own form; it still accepts p, d and t
  },
  job(project, location, id) {
    return project && id ? `${CONSOLE}/bigquery?project=${enc(project)}&j=${enc(`bq:${location || "US"}:${id}`)}&page=queryresults` : null;
  },
  pipelineRun(name) {
    const m = /^projects\/([^/]+)\/locations\/([^/]+)\/pipelineJobs\/([^/]+)$/.exec(name || "");
    return m ? `${CONSOLE}/vertex-ai/locations/${enc(m[2])}/pipelines/runs/${enc(m[3])}?project=${enc(m[1])}` : null;
  },
  invocation(name) {
    const m = /^projects\/([^/]+)\/locations\/([^/]+)\/repositories\/([^/]+)\/workflowInvocations\/([^/]+)$/.exec(name || "");
    return m ? `${CONSOLE}/bigquery/dataform/locations/${enc(m[2])}/repositories/${enc(m[3])}/workflows/${enc(m[4])}?project=${enc(m[1])}` : null;
  },
  object(uri) {
    const m = gcs(uri);
    return m && m[2] ? `${CONSOLE}/storage/browser/_details/${enc(m[1])}/${path(m[2])}` : null;
  },
  folder(uri) {
    const m = gcs(uri);
    return m ? `${CONSOLE}/storage/browser/${enc(m[1])}/${path(m[2].replace(/\/?$/, "/"))}` : null;
  },
};

function consoleLink(url, text = "Console") {
  return url ? h("a", { class: "console", href: url, target: "_blank", rel: "noopener noreferrer", title: "Open in the Google Cloud console" }, text, " ↗") : null;
}

// A run's state in its own system's words, marked by the outcome the server read it as (odcl/runs.py). A trace
// that leaves the outcome out holds only runs already checked to have succeeded.
const OUTCOME_BADGE = { succeeded: ["good", "✓"], failed: ["critical", "✕"], cancelled: ["critical", "✕"], skipped: ["", "–"], running: ["", "◷"], unknown: ["", "?"] };

function stateBadge(state, outcome = "succeeded") {
  const [cls, mark] = OUTCOME_BADGE[outcome] || OUTCOME_BADGE.unknown;
  return h("span", { class: `status ${cls}`, title: outcome }, `${mark} `, String(state || "UNKNOWN").replace("PIPELINE_STATE_", ""));
}

function changedBadge(severity) {
  const title = "Redefined after this link was recorded" + (severity ? `; the worst change is ${severity}` : "");
  return h("span", { class: `status ${severity === "breaking" ? "critical" : "warning"}`, title }, "△ changed since" + (severity ? ` · ${severity}` : ""));
}

// cosmetic: what people read; additive: new; semantic: the data may mean something else; breaking: what used it may fail
function severityBadge(severity) {
  const cls = { breaking: "status critical", semantic: "status warning" }[severity] || "status";
  return h("span", { class: cls }, severity);
}

// ---- traps and joins ------------------------------------------------------------------------------------------
// What a page says about an entry can be a trap (looks right and is not), vocabulary, a statistic or coverage.
function claimBadge(claim, severity) {
  if (!claim) return null;
  const level = severity || (claim === "trap" ? "medium" : null);
  const cls = claim !== "trap" ? "status claim" : level === "high" ? "status critical" : level === "low" ? "status claim" : "status warning";
  return h("span", { class: cls, title: claim === "trap" ? `A trap: looks right and is not (${level})` : `A ${claim} claim` }, claim === "trap" ? `△ trap · ${level}` : claim + (level ? ` · ${level}` : ""));
}

// ---- one definition, many tenants -----------------------------------------------------------------------------
// A fact can be of one tenant, of several rolled up, or a copy's from its definition. A definition stands for its copies.
function tenantNote(item) {
  const names = item.count ? `${item.tenants.join(", ")}${item.count > item.tenants.length ? ", …" : ""}` : null;
  return [
    item.count ? h("span", { class: "badge", title: names }, item.count === 1 ? `tenant ${names}` : `${item.count.toLocaleString()} tenants`) : null,
    item.tenant ? h("span", { class: "badge", title: "Holds for this tenant" }, `tenant ${item.tenant}`) : null,
    item.from_definition ? h("span", { class: "badge", title: "Said of the definition this is a copy of" }, "from the definition") : null,
  ].filter(Boolean).map((badge) => [" ", badge]);
}

function standsNote(r) {
  if (typeof r.tenants === "number") {
    return h("span", { class: "muted" }, ` · in ${plural(r.tenants, "tenant")}`, r.at_tenant ? ` (${r.at_tenant.tenant}: ${r.at_tenant.path || "listed"})` : "");
  }
  return r.definition ? h("span", { class: "muted" }, " · copy of ", entryLink(r.definition), r.tenant ? ` for ${r.tenant}` : "") : null;
}

function tenantHref(key, tenant) {
  return `${entryHref(key)}?tenant=${enc(tenant)}`;
}

function rollupRows(entry) {
  const t = entry.tenants, differences = (t.schema || {}).differences || [];
  return table(["", "What differs by tenant", "Tenants"], [
    ...(t.rollups || []).map((r) => [r.claim === "join" ? h("span", { class: "status claim" }, r.fails ? "△ join" : "join") : claimBadge(r.claim, r.severity),
      [r.says, r.claim === "join" ? h("div", { class: "muted" }, joinColumns(r.join)) : r.on !== entry.key && r.claim !== "coverage" ? h("div", { class: "muted" }, "About ", entryLink(r.on, r.on.split(".").pop())) : null],
      h("span", { class: "muted" }, `${r.tenants.join(", ")}${r.count > r.tenants.length ? ", …" : ""}`)]),
    ...differences.map((d) => [h("span", { class: "status warning" }, "△ schema"), d.says, h("span", { class: "muted" }, `${d.tenants.join(", ")}${d.count > d.tenants.length ? ", …" : ""}`)]),
  ], "Nothing is recorded that differs by tenant.");
}

// A definition's tenants: the roll-ups first, then each tenant on request.
function tenantsSection(api, entry) {
  const t = entry.tenants;
  if (!t || t.rollups === undefined) return null;
  const covered = t.coverage, rows = h("div", {});
  let offset = 0;
  const more = h("button", { type: "button", onclick: () => load() }, "Show more tenants");
  const error = h("span", { role: "alert" });
  const load = async (event) => {
    if (more.disabled || (event && (!event.target.open || rows.childNodes.length))) return;
    more.disabled = true;
    error.textContent = "";
    try {
      const found = await api(`/v1/entries/${enc(entry.key)}/tenants?limit=${PAGE_SIZE}&offset=${offset}`);
      rows.append(table(["Tenant", "Table", "Rows", "Data", "Differs", "Of this tenant"], found.rows.map((r) => [
        r.tenant ? h("a", { href: tenantHref(entry.key, r.tenant), title: `Read ${short(entry.key)} for ${r.tenant}` }, r.tenant) : h("span", { class: "muted" }, "not named"),
        r.copy ? entryLink(r.copy, r.path) : r.path ? h("code", { class: "muted", title: "Listed, not registered" }, r.path) : "",
        r.rows === null ? "" : r.rows.toLocaleString(), [r.first, r.last].filter(Boolean).join(" to "),
        [r.missing_columns.length ? h("div", {}, "lacks ", r.missing_columns.join(", ")) : null, r.extra_columns.length ? h("div", {}, "adds ", r.extra_columns.join(", ")) : null],
        [r.claims.map((c) => h("div", {}, claimBadge(c.claim, c.severity), " ", c.says)),
          r.joins.map((j) => h("div", {}, h("span", { class: j.works ? "status good" : "status critical" }, j.works ? "join works" : "join does not work"), " ",
            j.match_rate === null ? "" : `${percent(j.match_rate)} matched`))]])));
      offset += found.rows.length;
      more.hidden = !found.more;
      more.textContent = "Show more tenants";
    } catch (err) {
      if (err.name !== "AbortError") error.textContent = `Tenant list unavailable. ${err.message} `;
      more.textContent = "Retry";
    } finally {
      more.disabled = false;
    }
  };
  return [h("h2", { id: "tenants" }, `Tenants (${t.tenants.toLocaleString()})`),
    h("p", { class: "muted" }, `One definition, deployed in ${plural(t.tenants, "tenant")}; ${plural(t.registered, "copy", "copies")} registered`,
      covered && covered.rows !== null ? `; ${covered.rows.toLocaleString()} rows in all` : "", covered && covered.first ? `; data from ${covered.first} to ${covered.last || "now"}` : "",
      ". What holds for every tenant is on this page; what differs is summed up here."),
    rollupRows(entry),
    (t.unresolved || []).length ? h("p", {}, h("span", { class: "status warning" }, "△ unresolved"), ` ${plural(t.unresolved.length, "name")} in table paths of no known tenant: `,
      h("span", { class: "muted" }, `${t.unresolved.slice(0, 20).join(", ")}${t.unresolved.length > 20 ? ", …" : ""}`)) : null,
    (t.across_tenants || []).length ? h("p", { class: "muted" }, "Across tenants, not a tenant's copy: ", t.across_tenants.map((k, n) => [n ? ", " : "", entryLink(k, short(k))])) : null,
    h("details", { ontoggle: load }, h("summary", {}, "Each tenant"), rows, error, more)];
}

function sourceOf(item) {
  if (!item.document && item.source) return h("span", {}, item.source === "bigquery" ? "BigQuery requires it" : `from ${item.source}`);
  return item.document ? [entryLink(item.document, item.title || short(item.document)), item.section ? [" ", h("code", { class: "muted" }, `#${item.section}`)] : null] : null;
}

function joinColumns(on) {
  return on.map((p, n) => [n ? h("span", { class: "muted" }, " and ") : null, entryLink(p.left, short(p.left)), " = ", entryLink(p.right, short(p.right))]);
}

// What was last measured of a table: how much it holds and how fresh it is. Absent is unknown, never zero.
function bytesText(n) {
  if (n === null || n === undefined) return null;
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let value = n, unit = 0;
  while (value >= 1000 && unit < units.length - 1) { value /= 1000; unit += 1; }
  return `${unit === 0 || value >= 100 ? value.toFixed(0) : value.toFixed(1)} ${units[unit]}`;
}

function measuredLine(m) {
  if (!m) return null;
  return [m.rows !== null && m.rows !== undefined ? `${m.rows.toLocaleString()} rows` : null, bytesText(m.bytes), m.modified ? `modified ${m.modified.slice(0, 10)}` : null].filter(Boolean).join(" · ") || null;
}

function measuredFacts(m) {
  if (!m) return [];
  const physical = m.storage && m.storage.total_physical;
  return [
    ["Rows", m.rows !== null ? m.rows.toLocaleString() : null],
    ["Size", m.bytes !== null ? [bytesText(m.bytes), physical !== undefined && physical !== null ? h("span", { class: "muted" }, ` (${bytesText(physical)} stored)`) : null] : null],
    ["Data last modified", m.modified ? when(m.modified) : null],
    ["Partitions", m.partitions !== null ? m.partitions.toLocaleString() : null],
    ["Expires", m.expires ? [h("span", { class: "status warning" }, "△ the table is deleted"), " ", when(m.expires)] : null],
    ["Measured", [when(m.checked_at), h("span", { class: "muted" }, ` · from ${m.source}`)]],
  ];
}

// The first thing on a table's or column's page: what to know before querying it.
function knownTraps(entry) {
  const traps = entry.traps || [], failing = (entry.joins || []).filter((j) => !j.works);
  if (!traps.length && !failing.length) return null;
  return h("section", { class: "traps", "aria-label": "Known traps" },
    h("h2", {}, `Known traps (${traps.length + failing.length})`),
    h("ul", {}, traps.map((t) => h("li", {},
      h("div", {}, claimBadge("trap", t.severity), " ", h("span", { class: "says" }, t.says), tenantNote(t)),
      h("div", { class: "muted" }, t.on !== entry.key ? [t.on.startsWith("table:") && !t.from_definition ? "About its table " : "About ", entryLink(t.on, t.on.startsWith("table:") || t.from_definition ? undefined : t.on.split(".").pop()), " · "] : null,
        sourceOf(t), t.changed_since ? [" ", h("span", { class: "status warning", title: "Redefined after the page said this" }, "△ redefined since")] : null))),
    failing.map((j) => h("li", {},
      h("div", {}, h("span", { class: "status critical" }, "△ join does not work"), " ", h("span", { class: "says" }, joinColumns(j.on)), tenantNote({ from_definition: j.from_definition })),
      h("div", { class: "muted" }, j.says ? [j.says, " · "] : null, j.match_rate !== null ? `${percent(j.match_rate)} matched · ` : null, sourceOf(j) || `recorded by ${j.recorded_by}`)))));
}

function percent(rate) {
  return `${(rate * 100).toFixed(rate >= 0.9995 || rate < 0.0005 ? 0 : 1)}%`;
}

function joinRows(joins) {
  return table(["Join on", "Outcome", "Matched", "Tenant", "Measured", "", "Source"], joins.map((j) => [
    [joinColumns(j.on), j.says ? h("div", { class: "muted" }, j.says) : null,
      j.query ? h("details", {}, h("summary", { class: "muted" }, "Query"), h("pre", { class: "mono" }, j.query)) : null],
    [j.works ? h("span", { class: "status good" }, "works") : h("span", { class: "status critical" }, "does not work"),
      j.changed_since ? [" ", h("span", { class: "status warning", title: "A column of the join was redefined after it was recorded" }, "△ redefined since")] : null],
    j.match_rate === null || j.match_rate === undefined ? "" : h("span", { title: "The share of the left side's rows that found a match" }, percent(j.match_rate)),
    j.tenant || "", j.measured ? h("span", { class: "nowrap" }, j.measured) : "", [tenantNote({ from_definition: j.from_definition })], sourceOf(j) || (j.recorded_by ? h("span", { class: "muted" }, `${j.recorded_by} · join ${j.id}`) : j.section ? h("code", { class: "muted" }, `#${j.section}`) : "")]));
}

function joinsSection(entry) {
  const joins = entry.joins || [];
  return joins.length ? [h("h2", {}, `Joins (${joins.length})`),
    h("p", { class: "muted" }, "Joins someone measured. A foreign key is exact; these say what a join did, and which do not work."), joinRows(joins)] : null;
}

// Each optional section owns its retries, errors and busy state. The primary entry stays usable.
function deferred(label, work) {
  const box = h("div", { "aria-label": label, role: "region" });
  let request = 0;
  box.show = async (...args) => {
    const current = ++request;
    box.setAttribute("aria-busy", "true");
    fill(box, h("p", { class: "muted" }, `Loading ${label.toLowerCase()}…`));
    try {
      const content = await work(...args);
      if (current !== request) return;
      fill(box, content);
      centerGraphs(box);
    } catch (error) {
      if (current !== request || error.name === "AbortError") return;
      fill(box, h("div", { class: "error", role: "alert" }, `${label} unavailable. ${error.message} `,
        h("button", { type: "button", onclick: () => box.show(...args) }, "Retry")));
    } finally {
      if (current === request) box.removeAttribute("aria-busy");
    }
  };
  box.show();
  return box;
}

function impactLink(project, key, label) {
  return h("a", { href: `${entryHref(key)}?project=${enc(project)}`, title: `Compare with ${short(project)}’s recorded use` }, label);
}

async function projectComparison(api, project, key) {
  const items = await api(`/v1/impact?project=${enc(project)}`);
  const item = items.find((i) => i.key === key && i.kind !== "failing");
  return h("section", { class: "card comparison" },
    h("h2", {}, "Changes since use by ", entryLink(project, short(project))),
    item ? [item.purpose ? h("p", {}, "Used for ", item.purpose) : null,
      item.kind === "retired" ? retiredBadge() : changedBadge(item.severity),
      item.changes.map((c) => h("p", {}, entryLink(c.key, short(c.key).split(".").pop()), " · ", c.change, " · ",
        c.added ? c.removed.map(short).join(", ") : fmt(c.before), " → ", c.added ? c.added.map(short).join(", ") : fmt(c.after)))]
      : h("p", {}, "No outstanding change for this project and entry."));
}

async function changesSection(api, key, since) {
  const box = h("div", {});
  const d = await api(`/v1/entries/${enc(key)}/diff${since ? `?since=${enc(since)}` : ""}`);
  fill(box,
    h("p", { class: "muted" }, d.from ? ["From ", h("code", {}, d.from.revision), " (", when(d.from.at), ") to ", h("code", {}, d.to.revision), " (", when(d.to.at), ")",
      d.severity ? [": the worst change is ", severityBadge(d.severity)] : ": nothing changed"] : "Since it was first registered."),
    d.changes.length ? table(["What", "Change", "Before", "After", ""], d.changes.map((c) => [
      c.key === key ? "this entry" : entryLink(c.key, c.key.split(".").pop()), c.change,
      c.added ? (c.removed.length ? c.removed.map(short).join(", ") : "") : fmt(c.before), c.added ? (c.added.length ? c.added.map(short).join(", ") : "") : fmt(c.after),
      severityBadge(c.severity)])) : null);
  return box;
}

function fmt(value) {
  if (value === null || value === undefined || value === "") return "";
  const text = typeof value === "string" ? value : JSON.stringify(value);
  return text.length > 80 ? h("span", { title: text }, `${text.slice(0, 80)}…`) : text;
}

// Put children in a node as h() takes them: nested lists flattened, and nothing for null (replaceChildren alone writes "null").
function fill(node, ...children) {
  node.replaceChildren(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
}

function copyButton(text, label = "Copy name") {
  const button = h("button", { type: "button", class: "copy", title: text, onclick: async () => {
    try { await navigator.clipboard.writeText(text); button.textContent = "Copied"; } catch { button.textContent = "Could not copy"; }
    setTimeout(() => { button.textContent = label; }, 1500);
  } }, label);
  return button;
}

function facts(pairs) {
  return h("dl", { class: "facts" }, pairs.filter(([, v]) => v !== null && v !== undefined && v !== "").map(([k, v]) => [h("dt", {}, k), h("dd", {}, v)]));
}

function scrollTable(label, content) {
  return h("div", { class: "table-scroll", tabindex: 0, role: "region", "aria-label": label }, content);
}

function table(headers, rows, empty = "Nothing recorded.") {
  if (!rows.length) return h("p", { class: "muted" }, empty);
  return scrollTable(headers.filter(Boolean).join(", "), h("table", {}, h("thead", {}, h("tr", {}, headers.map((x) => h("th", { scope: "col" }, x)))),
    h("tbody", {}, rows.map((cells) => h("tr", {}, cells.map((c) => h("td", {}, c)))))));
}

function showTooltip(event, lines) {
  tooltip.replaceChildren(...lines.map((line, i) => h("div", { class: i === 0 ? "t" : "" }, line)));
  tooltip.hidden = false;
  const x = Math.min(event.clientX + 14, window.innerWidth - tooltip.offsetWidth - 8);
  const y = Math.min(event.clientY + 14, window.innerHeight - tooltip.offsetHeight - 8);
  tooltip.style.left = `${x}px`;
  tooltip.style.top = `${y}px`;
}
const hideTooltip = () => { tooltip.hidden = true; };

function renderPage(...nodes) {
  hideTooltip();
  fill(main, ...nodes);
  centerGraphs(main);
  main.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

function failure(error) {
  return h("div", { class: "error" }, h("strong", {}, error.status === 404 ? "Not found. " : "Could not load this. "), error.message);
}

// ---- the lineage graph ----------------------------------------------------------------------------------------
// Upstream to the left, downstream to the right, one column per hop. Each node names its kind in words beside its
// color, so the color never carries identity alone; the tables under the graph say the same in text.
function centerGraphs(root) {
  requestAnimationFrame(() => {
    if (!root.isConnected) return;
    for (const box of root.querySelectorAll(".graph")) {
      const focus = box.querySelector(".node.focus");
      if (!focus) continue;
      const node = focus.getBoundingClientRect(), area = box.getBoundingClientRect();
      box.scrollLeft += node.left - area.left + (node.width - box.clientWidth) / 2;
      box.scrollTop += node.top - area.top + (node.height - box.clientHeight) / 2;
    }
  });
}

function lineageGraph(lineage) {
  const focus = { ...lineage, depth: 0, side: 0 };
  const nodes = [focus,
    ...(lineage.upstream || []).map((n) => ({ ...n, side: -1 })),
    ...(lineage.downstream || []).map((n) => ({ ...n, side: 1 }))];
  if (nodes.length === 1) return h("p", { class: "muted" }, "No lineage is recorded for this entry.");
  const MAX = 80;
  const shown = nodes.slice(0, MAX);
  const W = 240, H = 46, GX = 64, GY = 12, PAD = 8;
  const columns = new Map();
  for (const n of shown) {
    n.col = n.side * n.depth;
    if (!columns.has(n.col)) columns.set(n.col, []);
    columns.get(n.col).push(n);
  }
  const cols = [...columns.keys()].sort((a, b) => a - b);
  const place = new Map();
  // order each column by where its neighbour toward the focus sits, so edges cross less
  for (const col of [...cols].sort((a, b) => Math.abs(a) - Math.abs(b))) {
    const list = columns.get(col);
    list.sort((a, b) => ((place.get(a.via)?.row ?? 0) - (place.get(b.via)?.row ?? 0)) || a.title.localeCompare(b.title));
    list.forEach((n, row) => place.set(n.key, { row, col }));
  }
  const tallest = Math.max(...[...columns.values()].map((l) => l.length));
  const height = tallest * (H + GY) - GY + PAD * 2;
  const width = cols.length * (W + GX) - GX + PAD * 2;
  const x = (col) => PAD + cols.indexOf(col) * (W + GX);
  const y = (n) => {
    const list = columns.get(n.col);
    const offset = ((tallest - list.length) * (H + GY)) / 2;
    return PAD + offset + place.get(n.key).row * (H + GY);
  };
  const byKey = new Map(shown.map((n) => [n.key, n]));
  const edges = [];
  for (const n of shown) {
    const other = byKey.get(n.via);
    if (!other || n === focus) continue;
    const [from, to] = n.side < 0 ? [n, other] : [other, n];
    const x1 = x(from.col) + W, y1 = y(from) + H / 2, x2 = x(to.col), y2 = y(to) + H / 2, mid = (x1 + x2) / 2;
    edges.push(s("path", { class: `edge${n.changed_since ? " changed" : ""}`, d: `M${x1},${y1} C${mid},${y1} ${mid},${y2} ${x2},${y2}` }));
  }
  const boxes = shown.map((n) => {
    // the last two parts name a table (schema.table) or a column (table.column); the whole name is in the tooltip
    const tail = n.kind === "project" ? n.title : n.title.split(".").slice(-2).join(".");
    const label = tail.length > 34 ? `${tail.slice(0, 33)}…` : tail;
    const tip = [n.title, `${n.kind}${n.layer ? ` · ${n.layer}` : ""}${n.system ? ` · ${n.system}` : ""}${n.dtype ? ` · ${n.dtype}` : ""}`,
      ...(n.description ? [n.description.length > 200 ? `${n.description.slice(0, 200)}…` : n.description] : []),
      ...(n.changed_since ? ["△ redefined after this link was recorded"] : [])];
    const go = () => { location.hash = entryHref(n.key); };
    return s("g", { class: `node${n === focus ? " focus" : ""}`, transform: `translate(${x(n.col)},${y(n)})`, tabindex: 0, role: "link",
      "aria-label": `${n.kind} ${n.title}`, onclick: go, onkeydown: (e) => { if (e.key === "Enter") go(); },
      onmousemove: (e) => showTooltip(e, tip), onmouseleave: hideTooltip },
    s("rect", { class: "box", width: W, height: H, rx: 6 }),
    s("rect", { x: 0, y: 0, width: 5, height: H, rx: 2, fill: `var(--${n.kind})` }),
    s("text", { class: "kindlabel", x: 14, y: 17 }, n.kind.toUpperCase() + (n.layer ? ` · ${n.layer}` : "")),
    s("text", { x: 14, y: 35 }, label));
  });
  const svg = s("svg", { width, height, viewBox: `0 0 ${width} ${height}`, role: "img",
    "aria-label": `Lineage of ${lineage.title}: ${plural((lineage.upstream || []).length, "upstream entry", "upstream entries")}, ${plural((lineage.downstream || []).length, "downstream entry", "downstream entries")}` },
  edges, boxes);
  return h("div", {},
    h("div", { class: "card graph" }, svg),
    h("div", { class: "legend muted" }, kindBadge("table"), kindBadge("column"), kindBadge("project"),
      h("span", {}, "Upstream on the left, downstream on the right. A dashed amber edge: the input was redefined after the link was recorded."),
      nodes.length > MAX ? h("span", {}, `Showing ${MAX} of ${nodes.length}; the lists below have all of them.`) : null));
}

// ---- the lineage explorer: every edge, laid out in columns by steps from the focus -----------------------------
async function explorerPage({ render, api }, key, params) {
  const direction = params.get("direction") || "both", depth = params.get("depth") || "", level = params.get("level") || "column";
  const projects = params.get("projects") === "1";
  const go = (next) => {
    const all = { direction, depth, level, projects: projects ? "1" : "", ...next };
    const q = new URLSearchParams();
    if (all.direction !== "both") q.set("direction", all.direction);
    if (all.depth) q.set("depth", all.depth);
    if (all.level !== "column") q.set("level", all.level);
    if (all.projects) q.set("projects", "1");
    location.hash = `#/lineage/${enc(next.key || key)}${q.toString() ? `?${q}` : ""}`;
  };
  const g = await api(`/v1/entries/${enc(key)}/graph?direction=${direction}${depth ? `&depth=${depth}` : ""}&level=${level}${projects ? "&projects=1" : ""}`);
  const focus = g.nodes.find((n) => n.key === g.focus);
  const controls = h("div", { class: "controls" },
    select("Direction", direction, [["both", "both ways"], ["up", "built from"], ["down", "feeds"]], (v) => go({ direction: v })),
    select("Depth", depth, [["", "all steps"], ["1", "1 step"], ["2", "2 steps"], ["3", "3 steps"], ["5", "5 steps"]], (v) => go({ depth: v })),
    select("Show", level, [["column", "columns"], ["table", "tables"]], (v) => go({ level: v })),
    h("label", {}, h("input", { type: "checkbox", checked: projects, onchange: (e) => go({ projects: e.target.checked ? "1" : "" }) }), " projects that use it"),
    g.nodes.length > 1 && h("input", { type: "search", placeholder: "Highlight…", "aria-label": "Highlight entries whose name contains", oninput: (e) => highlight(e.target.value) }));
  if (g.nodes.length === 1) {
    render(h("h1", {}, "Lineage of ", entryLink(focus.key, focus.title)), controls,
      h("p", { class: "muted" }, g.truncated ? "The graph was truncated. Try a smaller depth." : "No lineage is recorded in this direction and depth."));
    return;
  }

  // columns: upstream to the left of the focus, downstream to the right, projects last
  const dataCols = g.nodes.filter((n) => n.kind !== "project").map((n) => n.side * n.depth);
  const lastCol = Math.max(0, ...dataCols);
  const colOf = (n) => (n.kind === "project" ? lastCol + 1 : n.side * n.depth);
  const byKey = new Map(g.nodes.map((n) => [n.key, n]));
  const columns = new Map();
  for (const n of g.nodes) {
    n.col = colOf(n);
    if (!columns.has(n.col)) columns.set(n.col, []);
    columns.get(n.col).push(n);
  }
  const cols = [...columns.keys()].sort((a, b) => a - b);
  const neighbours = new Map(g.nodes.map((n) => [n.key, []]));
  for (const e of g.edges) {
    neighbours.get(e.from)?.push(e.to);
    neighbours.get(e.to)?.push(e.from);
  }
  // order each column by where its neighbours sit, a few sweeps each way, so edges cross less
  for (const list of columns.values()) list.sort((a, b) => a.title.localeCompare(b.title)).forEach((n, i) => { n.row = i; });
  for (let pass = 0; pass < 6; pass++) {
    const order = pass % 2 ? [...cols].reverse() : cols;
    for (const col of order) {
      const list = columns.get(col);
      const centre = (n) => {
        const near = neighbours.get(n.key).map((k) => byKey.get(k)).filter((m) => m && m.col !== col);
        return near.length ? near.reduce((sum, m) => sum + m.row, 0) / near.length : n.row;
      };
      list.map((n) => [n, centre(n)]).sort((a, b) => a[1] - b[1] || a[0].title.localeCompare(b[0].title)).forEach(([n], i) => { n.row = i; });
    }
  }
  const W = 220, H = 44, GX = 96, GY = 14, PAD = 10;
  const tallest = Math.max(...[...columns.values()].map((l) => l.length));
  const width = cols.length * (W + GX) - GX + PAD * 2, height = tallest * (H + GY) - GY + PAD * 2;
  const x = (n) => PAD + cols.indexOf(n.col) * (W + GX);
  const y = (n) => PAD + ((tallest - columns.get(n.col).length) * (H + GY)) / 2 + n.row * (H + GY);

  const edgeEls = g.edges.filter((e) => byKey.has(e.from) && byKey.has(e.to)).map((e) => {
    const a = byKey.get(e.from), b = byKey.get(e.to);
    const forward = x(a) < x(b);
    const x1 = forward ? x(a) + W : x(a) + W / 2, y1 = forward ? y(a) + H / 2 : y(a) + H;
    const x2 = forward ? x(b) : x(b) + W / 2, y2 = forward ? y(b) + H / 2 : y(b);
    const d = forward ? `M${x1},${y1} C${(x1 + x2) / 2},${y1} ${(x1 + x2) / 2},${y2} ${x2},${y2}` : `M${x1},${y1} C${x1},${y1 + 30} ${x2},${y2 - 30} ${x2},${y2}`;
    const el = s("path", { class: `edge ${e.kind}${e.changed_since ? " changed" : ""}`, d });
    el.append(s("title", {}, `${short(e.from)} → ${short(e.to)}${e.kind === "copy" ? " (a copy of its definition)" : e.kind === "uses" ? " (uses)" : ""}${e.changed_since ? "; redefined since" : ""}`));
    return { e, el };
  });
  const panel = h("div", { class: "card explorer-panel" }, h("p", { class: "muted" }, "Hover an entry to follow its lineage; click it for details."));
  const nodeEls = g.nodes.map((n) => {
    const tail = n.kind === "project" ? n.title : n.title.split(".").slice(-2).join(".");
    const label = tail.length > 30 ? `${tail.slice(0, 29)}…` : tail;
    const el = s("g", { class: `node${n.key === g.focus ? " focus" : ""}${n.retired ? " retired" : ""}`, transform: `translate(${x(n)},${y(n)})`, tabindex: 0,
      role: "button", "aria-label": `${n.kind} ${n.title}`,
      onmouseenter: () => trace(n.key), onmouseleave: () => trace(null), onfocus: () => trace(n.key), onblur: () => trace(null),
      onclick: () => choose(n), onkeydown: (ev) => { if (ev.key === "Enter") choose(n); } },
    s("rect", { class: "box", width: W, height: H, rx: 6 }),
    s("rect", { x: 0, y: 0, width: 5, height: H, rx: 2, fill: `var(--${n.kind})` }),
    s("text", { class: "kindlabel", x: 14, y: 17 }, n.kind.toUpperCase() + (n.layer ? ` · ${n.layer}` : "") + (n.retired ? " · RETIRED" : "")),
    s("text", { x: 14, y: 35 }, label));
    el.append(s("title", {}, n.title));
    return { n, el };
  });

  // what feeds the hovered entry, and what it feeds, stays lit; the rest fades
  const into = new Map(), outOf = new Map();
  for (const { e } of edgeEls) {
    (into.get(e.to) || into.set(e.to, []).get(e.to)).push(e.from);
    (outOf.get(e.from) || outOf.set(e.from, []).get(e.from)).push(e.to);
  }
  const reach = (start, next) => {
    const seen = new Set([start]), stack = [start];
    while (stack.length) for (const k of next.get(stack.pop()) || []) if (!seen.has(k)) { seen.add(k); stack.push(k); }
    return seen;
  };
  function trace(k) {
    const lit = k ? new Set([...reach(k, into), ...reach(k, outOf)]) : null;
    for (const { n, el } of nodeEls) el.classList.toggle("dim", Boolean(lit) && !lit.has(n.key));
    for (const { e, el } of edgeEls) {
      const on = lit && lit.has(e.from) && lit.has(e.to);
      el.classList.toggle("dim", Boolean(lit) && !on);
      el.classList.toggle("lit", Boolean(on));
    }
  }
  function highlight(text) {
    const t = text.trim().toLowerCase();
    for (const { n, el } of nodeEls) el.classList.toggle("match", Boolean(t) && n.title.toLowerCase().includes(t));
  }
  function choose(n) {
    for (const { el, n: m } of nodeEls) el.classList.toggle("selected", m === n);
    const ins = (into.get(n.key) || []).length, outs = (outOf.get(n.key) || []).length;
    panel.replaceChildren(
      h("div", {}, kindBadge(n.kind), n.retired ? [" ", retiredBadge()] : null),
      h("h3", {}, n.title), n.description ? h("p", {}, n.description) : h("p", { class: "muted" }, "No description yet."),
      h("p", { class: "muted" }, [n.layer ? `${n.layer} · ` : "", n.system ? `${n.system} · ` : "", n.dtype ? `${n.dtype} · ` : "",
        `${plural(ins, "input")} here, feeds ${plural(outs, "entry", "entries")} here`]),
      h("div", { class: "actions" }, h("a", { href: entryHref(n.key) }, "Open"),
        n.kind !== "project" && n.key !== g.focus ? h("a", { href: "#", onclick: (ev) => { ev.preventDefault(); go({ key: n.key }); } }, "Explore from here") : null));
  }

  let zoom = 1;
  const svg = s("svg", { width, height, viewBox: `0 0 ${width} ${height}`, role: "group", "aria-label": `Lineage of ${focus.title}` },
    edgeEls.map((x) => x.el), nodeEls.map((x) => x.el));
  const box = h("div", { class: "card graph explorer" }, svg);
  const scale = (z) => { zoom = Math.min(2, Math.max(0.2, z)); svg.setAttribute("width", width * zoom); svg.setAttribute("height", height * zoom); };
  const ups = g.nodes.filter((n) => n.side < 0).length, downs = g.nodes.filter((n) => n.side > 0 && n.kind !== "project").length;
  render(
    h("h1", {}, ["Lineage of ", entryLink(focus.key, focus.title)]),
    h("p", { class: "sub" }, `${plural(ups, "entry", "entries")} upstream, ${plural(downs, "entry", "entries")} downstream, ${plural(g.edges.length, "edge")}.`
      + (g.truncated ? " Only the nearest are shown; narrow it by depth." : "")),
    controls,
    h("div", { class: "controls" }, h("button", { type: "button", onclick: () => scale(zoom / 1.25) }, "−"), h("button", { type: "button", onclick: () => scale(zoom * 1.25) }, "+"),
      h("button", { type: "button", onclick: () => scale(box.clientWidth / width) }, "Fit"), h("span", { class: "muted" }, "Inputs on the left, what they feed on the right.")),
    h("div", { class: "explorer-layout" }, box, panel),
    h("div", { class: "legend muted" }, kindBadge("table"), kindBadge("column"), kindBadge("project"),
      h("span", {}, "dotted: a copy of its definition"),
      h("span", {}, "dashed amber: redefined after the link was recorded")));
  if (width > box.clientWidth) scale(Math.max(0.75, box.clientWidth / width));  // smaller is hard to read: scroll instead
}

function lineageLists(lineage) {
  const row = (n) => [h("span", {}, "".padStart((n.depth - 1) * 2, " "), entryLink(n.key, n.title)), kindBadge(n.kind), String(n.depth),
    n.changed_since ? changedBadge() : ""];
  return h("div", { class: "two" },
    h("div", {}, h("h2", {}, "Built from"), table(["Entry", "Kind", "Hops", ""], (lineage.upstream || []).map(row), "Nothing upstream.")),
    h("div", {}, h("h2", {}, "Feeds"), table(["Entry", "Kind", "Hops", ""], (lineage.downstream || []).map(row), "Nothing downstream.")));
}

// ---- pages ----------------------------------------------------------------------------------------------------
const retiredBadge = () => h("span", { class: "status warning", title: "No longer at its source" }, "retired");

async function glossaryPage({ render, api }) {
  const terms = await api("/v1/glossary");
  const byDomain = new Map();
  for (const t of terms) byDomain.set(t.domain || "", [...(byDomain.get(t.domain || "") || []), t]);
  render(
    h("h1", {}, "Glossary"),
    h("p", { class: "sub" }, "The business's words for its data, what each means, and which tables and columns mean it."),
    terms.length ? [...byDomain].sort(([a], [b]) => (a || "~").localeCompare(b || "~")).map(([domain, list]) => [
      h("h2", {}, domain ? entryLink(domain) : "No domain"),
      table(["Term", "Definition", "Also called", "Meant by", "Status"], list.map((t) => [entryLink(t.key, t.title), t.definition, t.synonyms.join(", "),
        plural(t.meant_by, "entry", "entries"), t.status || ""]))]) : h("p", { class: "muted" }, "No glossary term yet. Add one with odcl term add."));
}

async function overviewPage({ render, api }) {
  const [overview, models, runs] = await Promise.all([api("/v1/overview"), api("/v1/models"), api("/v1/runs?limit=8")]);
  const tile = (value, label, href) => h(href ? "a" : "div", { class: "card tile", href }, h("div", { class: "value" }, value.toLocaleString()), h("div", { class: "label" }, label));
  render(
    h("h1", {}, "Overview"),
    h("p", { class: "sub" }, "What data exists, how it connects, and which projects and models use it."),
    h("div", { class: "grid" },
      tile(overview.counts.table, "tables", "#/tables"), tile(overview.counts.column, "columns", "#/search?kind=column"),
      tile(overview.counts.project, "projects", "#/projects"), tile(models.length, "model versions", "#/models")),
    h("h2", {}, "Changed after a project used it"),
    table(["Project", "Uses", ""], overview.changed_since_used.map((c) => [entryLink(c.project), impactLink(c.project, c.key, short(c.key)), impactLink(c.project, c.key, changedBadge(c.severity))]),
      "Every project uses data as it is defined now."),
    h("h2", {}, "Gone from its source while a project uses it"),
    table(["Project", "Uses", ""], (overview.retired_but_used || []).map((c) => [entryLink(c.project), impactLink(c.project, c.key, short(c.key)), impactLink(c.project, c.key, retiredBadge())]),
      `Nothing a project uses has been retired.${overview.retired ? ` ${plural(overview.retired, "table or column", "tables and columns")} retired in all.` : ""}`),
    h("h2", {}, "Failing a test while a project uses it"),
    table(["Project", "Uses", "Failing", "Test"], (overview.failing_and_used || []).map((c) => [entryLink(c.project), entryLink(c.key),
      c.failing === c.key ? "itself" : entryLink(c.failing, short(c.failing).split(".").pop()), [c.test, " ", qualityBadge(c.status)]]),
      "Nothing a project uses is failing a test, as far as the results recorded say."),
    h("h2", {}, "Redefined after a document described it"),
    table(["Document", "Describes", ""], (overview.changed_since_described || []).map((c) => [entryLink(c.document), entryLink(c.key), changedBadge()]),
      "Every document describes data as it is defined now."),
    h("h2", {}, "Corrected after a model version relied on it"),
    table(["Model version", "Document", ""], (overview.changed_since_relied_on || []).map((c) => [
      h("a", { href: `#/model/${enc(c.model)}/${enc(c.version)}` }, `${c.model} ${c.version}`), entryLink(c.document), changedBadge()]),
      "Every model version relied on its documents as they read now."),
    h("h2", {}, "Recently recorded model versions"),
    table(["Model", "Version", "Trained on", "Recorded"], models.slice(0, 8).map((m) => [entryLink(`project:${m.model}`, m.model),
      h("a", { href: `#/model/${enc(m.model)}/${enc(m.version)}` }, m.version),
      h("a", { href: `#/dataset/${enc(m.dataset_version)}` }, m.dataset_version), when(m.recorded_at)]), "No model version is recorded yet."),
    h("h2", {}, "Recent runs"), runsTable(runs),
    h("p", { class: "muted" }, `Database ${overview.database}`));
}

const PAGE_SIZE = 100;

function browseParams(page, params, fields) {
  const values = {};
  for (const field of fields) if (params.get(field)) values[field] = params.get(field);
  const go = (next) => {
    const query = new URLSearchParams({ ...values, ...next });
    for (const [k, v] of [...query]) if (!v) query.delete(k);
    location.hash = `#/${page}${query.size ? `?${query}` : ""}`;
  };
  return { values, go, copies: h("label", {}, h("input", { type: "checkbox", checked: values.copies === "1",
    onchange: (event) => go({ copies: event.target.checked ? "1" : "" }) }), " Show copies") };
}

// A single extra result tells us whether another page exists without counting every match.
async function browse(api, path, values, noun, draw) {
  const list = h("div"), count = h("span", { class: "muted", "aria-live": "polite" }), error = h("span", { role: "alert" });
  const items = [];
  const load = async () => {
    more.disabled = true;
    more.textContent = "Show more";
    error.textContent = "";
    try {
      const query = new URLSearchParams({ ...values, offset: String(items.length), limit: String(PAGE_SIZE + 1) });
      const rows = await api(`${path}?${query}`);
      const next = rows.length > PAGE_SIZE;
      items.push(...rows.slice(0, PAGE_SIZE));
      fill(list, draw(items));
      count.textContent = (next ? "First " : "") + plural(items.length, noun);
      more.hidden = !next;
    } catch (e) {
      if (e.name !== "AbortError") error.textContent = `Could not load ${noun}s. ${e.message} `;
      more.textContent = "Retry";
    } finally {
      more.disabled = false;
    }
  };
  const more = h("button", { type: "button", onclick: load }, "Show more");
  await load();
  return { count, content: [list, error, more] };
}

async function searchPage({ render, api }, params) {
  const { values, go, copies } = browseParams("search", params, ["q", "kind", "layer", "tenant", "copies", "retired"]);
  const { q = "", kind = "", layer = "", tenant = "" } = values;
  document.getElementById("q").value = q;
  const kindChoice = select("Kind", kind, ["", "table", "column", "project", "document", "term", "domain"].map((k) => [k, k ? `${k}s` : "everything"]), (v) => go({ kind: v }));
  const filter = (label, field, value) => h("label", {}, label, " ", h("input", { type: "search", value, size: 12, onchange: (e) => go({ [field]: e.target.value.trim() }) }));
  const resultsPage = await browse(api, "/v1/search", values, "result", (results) => {
    const corrected = results[0]?.corrected, some = results.length && "matches_only" in results[0];
    return [
      corrected ? h("p", { class: "muted" }, `Nothing found for ${Object.keys(corrected).join(", ")}; showing results for ${Object.values(corrected).join(", ")}.`) : null,
      some ? h("p", { class: "muted" }, "Nothing matches every word; these match some of them.") : null,
      results.length ? h("ul", { class: "results" }, results.map((r) => h("li", {},
        h("div", {}, kindBadge(r.kind), " ", h("a", { class: "title", href: tenant && ["column", "table"].includes(r.kind) ? tenantHref(r.key, tenant) : entryHref(r.key) }, r.title),
          r.layer ? h("span", { class: "muted" }, ` · ${r.layer}`) : null, r.dtype ? h("span", { class: "muted" }, ` · ${r.dtype}`) : null,
          r.used_by ? h("span", { class: "muted" }, ` · used by ${plural(r.used_by, "project")}`) : null, standsNote(r),
          measuredLine(r.measured) ? h("span", { class: "muted" }, ` · ${measuredLine(r.measured)}`) : null, r.retired ? [" ", retiredBadge()] : null,
          r.matches_only?.length ? h("span", { class: "muted" }, ` · only ${r.matches_only.join(", ")}`) : null),
        (r.traps || []).map((t) => h("p", { class: "trap-line" }, claimBadge("trap", t.severity), " ", t.says, tenantNote(t),
          t.on !== r.key ? h("span", { class: "muted" }, ` · about ${t.on.split(".").pop()}`) : null)),
        r.match ? matchLine(r) : r.description ? h("p", {}, plainWords(r)) : null))) : h("p", { class: "muted" }, "Nothing matches any word.")];
  });
  render(h("h1", {}, q ? `Results for “${q}”` : `All ${kind ? `${kind}s` : "entries"}`),
    h("div", { class: "controls" }, resultsPage.count, kindChoice, filter("Layer", "layer", layer), filter("Tenant", "tenant", tenant), copies), resultsPage.content);
}

// Where a document's words are: its section and an excerpt with the words the search matched marked.
function matchLine(r) {
  const { section, heading, excerpt } = r.match;
  return h("p", {}, section ? [heading, " ", h("code", { class: "muted" }, `#${section}`), h("span", { class: "muted" }, " · ")] : null,
    excerpt.split("**").map((part, n) => (n % 2 ? h("mark", {}, part) : part)));
}

async function entryPage({ render, api }, key, params = new URLSearchParams()) {
  const tenant = params.get("tenant") || "";
  const entry = await api(`/v1/entries/${enc(key)}${tenant ? `?tenant=${enc(tenant)}` : ""}`);
  const taken = new Set((entry.from_definition || {}).fields || []);  // what a copy has from its definition
  const fromDefinition = (field, value) => value === null || value === undefined ? null : taken.has(field) ? [value, tenantNote({ from_definition: true })] : value;
  const at = entry.at_tenant;
  remember(entry);
  if (entry.kind === "document") return documentPage(render, entry);
  const isModel = entry.kind === "project" && entry.model_versions.length > 0;
  const parts = [
    h("div", {}, kindBadge(entry.kind), isModel ? [" ", h("span", { class: "badge" }, "model")] : null, entry.retired ? [" ", retiredBadge()] : null),
    h("h1", {}, entry.title),
    entry.retired ? h("div", { class: "missing" }, `△ No longer at its source: ${entry.retired_by || "its importer"} did not find it at its last import. What it was is kept in its history.`) : null,
    entry.description ? h("p", { class: "sub" }, entry.description) : h("p", { class: "sub muted" }, "No description yet."),
    at ? h("div", { class: "missing" }, `Read for tenant ${at.tenant}: what holds for every tenant, and what holds for this one. `,
      at.copy ? ["Its table is ", entryLink(at.copy, at.path), ". "] : at.path ? ["Its table is ", h("code", {}, at.path), ", listed and not registered. "] : null,
      at.rows !== null && at.rows !== undefined ? `${at.rows.toLocaleString()} rows${at.first ? `, ${at.first} to ${at.last || "now"}` : ""}. ` : null,
      at.missing_columns.length ? `It lacks ${at.missing_columns.join(", ")}. ` : null, at.extra_columns.length ? `It adds ${at.extra_columns.join(", ")}. ` : null,
      h("a", { href: entryHref(entry.key) }, "Read for every tenant")) : null,
    knownTraps(entry),
    params.has("project") ? deferred("Project comparison", () => projectComparison(api, params.get("project"), entry.key)) : null,
    h("div", { class: "card", id: "entry-facts" }, facts([
      ["Key", [h("code", {}, entry.key), entry.kind === "table" || entry.kind === "column" ? [" ", copyButton(short(entry.key))] : null]],
      ["Table", entry.table ? entryLink(entry.table) : null],
      ["Type", entry.dtype], ["Definition", entry.definition ? h("code", {}, entry.definition) : null],
      ["Layer", entry.layer], ["System", entry.system], ["Owner", entry.owner], ["Status", entry.status],
      ["Repository", entry.repository],
      ["Tags", (entry.tags || []).join(", ")],
      ["Created by", createdBy(entry.created_by)],
      ["References", (entry.references || []).length ? entry.references.map((d, n) => [n ? ", " : "", entryLink(d.key, d.title), d.changed_since ? [" ", changedBadge()] : ""]) : null],
      ["Foreign keys", (entry.foreign_keys || []).length ? entry.foreign_keys.map((f, n) => [n ? "; " : "", entryLink(f.column, f.column.split(".").pop()), " → ", entryLink(f.references, f.references.replace(/^column:/, ""))]) : null],
      ["Referenced by", (entry.referenced_by || []).length ? entry.referenced_by.map((d, n) => [n ? ", " : "", entryLink(d.key || d.column, (d.title || d.column).replace(/^column:/, ""))]) : null],
      ["Copy of", (entry.copy_of || []).length ? entry.copy_of.map((d, n) => [n ? ", " : "", entryLink(d.key, d.title)]) : null],
      ["Tenant", typeof entry.tenant === "string" ? entry.tenant : null],
      ["Template", entry.template ? "No table of this name exists: one is built per tenant. Its columns are those every copy has." : null],
      ["Copies", (entry.instances || []).length ? [entry.instances.map((p, n) => [n ? ", " : "", h("code", {}, p)]),
        ` match ${(entry.copies || []).length}: `, (entry.copies || []).slice(0, 12).map((d, n) => [n ? ", " : "", entryLink(d.key, d.title)]),
        (entry.copies || []).length > 12 ? h("span", { class: "muted" }, ` and ${(entry.copies.length - 12).toLocaleString()} more`) : null] : null],
      ["Also called", (entry.synonyms || []).join(", ") || null],
      ["Means", (entry.terms || []).length ? entry.terms.map((t, n) => [n ? ", " : "", entryLink(t.key, t.title), tenantNote(t)]) : null],
      ["Domain", (entry.domain || []).length ? entry.domain.map((d) => entryLink(d.key, d.title)) : null],
      ["Personal data", fromDefinition("pii", entry.pii === true ? "yes" : entry.pii === false ? "no" : null)], ["Scrubbing", fromDefinition("scrubbing", entry.scrubbing)],
      ["Data category", fromDefinition("data_category", entry.data_category)], ["Retention", fromDefinition("retention", entry.retention)],
      ...measuredFacts(entry.measured),
      ["Revision", [`${entry.revision} by ${entry.registered_by}, `, when(entry.at)]],
      ["Sources", sources(entry.source)],
    ])),
  ];
  if (entry.kind === "term") {
    parts.push(h("h2", {}, `Meant by (${entry.meant_by.length})`),
      table(["Entry", "Kind", "Description"], entry.meant_by.map((m) => [entryLink(m.key, m.title), kindBadge(m.kind), m.description || ""]),
        "No table or column says it means this yet."));
  } else if (entry.kind === "domain") {
    parts.push(h("h2", {}, `In this domain (${entry.members.length})`),
      table(["Entry", "Kind", "Description"], entry.members.map((m) => [entryLink(m.key, m.title), kindBadge(m.kind), m.description || ""]),
        "Nothing is in this domain yet."));
  } else if (entry.kind === "project") {
    if (isModel) {
      parts.push(h("h2", {}, `Model versions (${entry.model_versions.length})`), modelVersionsTable(entry.model_versions, false));
    }
    parts.push(h("h2", {}, "Uses"),
      isModel ? h("p", { class: "muted" }, "What its newest model version was trained on is recorded here at import, pinned to the definitions that version used.") : null,
      table(["Entry", "Kind", "For", ""], entry.uses.map((u) => [entryLink(u.key, u.title), kindBadge(u.kind), u.purpose || "", u.changed_since ? impactLink(entry.key, u.key, changedBadge(u.severity)) : ""]),
        "This project has recorded no use of data yet."));
  } else {
    parts.push(tenantsSection(api, entry));
    if (entry.system === "bigquery") {
      parts.find((part) => part && part.id === "entry-facts").append(h("div", { class: "console-row" }, consoleLink(gcp.table(entry.kind === "column" ? entry.table : entry.key), "Open in BigQuery")));
    }
    parts.push(h("h2", {}, ["Lineage ", h("a", { class: "aside", href: `#/lineage/${enc(entry.key)}` }, "Explore →")]),
      deferred("Lineage", async () => {
        const lineage = await api(`/v1/entries/${enc(entry.key)}/lineage?direction=both`);
        return [lineageGraph(lineage), lineageLists(lineage)];
      }));
    if (entry.kind === "table") {
      const columns = table(["Column", "Type", "Description"], entry.columns.map((c) => [[entryLink(c.key, c.title.split(".").pop()),
          (entry.traps || []).some((t) => t.on === c.key) ? [" ", h("span", { class: "status warning", title: "A document records a trap about this column" }, "△ trap")] : null],
          c.dtype || "", c.description || ""]),
          "No columns are registered.");
      const none = h("p", { class: "muted", hidden: true }, "No column matches.");
      const narrow = (e) => {  // by name, type or description
        const words = e.target.value.toLowerCase().split(/\s+/).filter(Boolean);
        let shown = 0;
        for (const row of columns.querySelectorAll("tbody tr")) {
          row.hidden = !words.every((w) => row.textContent.toLowerCase().includes(w));
          shown += row.hidden ? 0 : 1;
        }
        none.hidden = shown > 0;
      };
      parts.push(h("h2", {}, `Columns (${entry.columns.length})`),
        entry.columns.length > 8 ? h("div", { class: "controls" }, h("input", { type: "search", placeholder: "Filter columns…", "aria-label": "Filter columns by name, type or description", oninput: narrow })) : null,
        columns, none);
      parts.push(deferred("Privacy proposals", async () => {
        const { proposals } = await api(`/v1/privacy/proposals?table=${enc(entry.key)}&min_confidence=medium`);
        if (!proposals.length) return null;
        return h("details", {}, h("summary", { class: "muted" }, `${plural(proposals.length, "column")} may hold personal data and say nothing about it yet`),
          h("p", { class: "muted" }, "These suggestions use column names, glossary terms and descriptions. Review with odcl privacy propose --write FILE."),
          table(["Column", "Category", "Why", "Confidence"], proposals.map((p) => [entryLink(p.key, p.key.split(".").pop()), p.data_category, p.reason, p.confidence])));
      }));
      if ((entry.retired_columns || []).length) {
        parts.push(h("details", {}, h("summary", { class: "muted" }, `${plural(entry.retired_columns.length, "column")} no longer at the source`),
          table(["Column", "Type", "Description"], entry.retired_columns.map((c) => [entryLink(c.key, c.title.split(".").pop()), c.dtype || "", c.description || ""]))));
      }
    }
    parts.push(h("h2", {}, "Used by"),
      table(["Project", "How", "Through", "For", ""], entry.used_by.map((u) => [entryLink(u.project), u.how, u.through === entry.key ? "this entry" : entryLink(u.through),
        u.purpose || "", u.changed_since ? impactLink(u.project, u.through, changedBadge()) : ""]), "No project depends on this."));
    if (entry.kind === "table" && entry.usage) {
      const u = entry.usage;
      parts.push(h("h2", {}, "Usage"), h("p", {}, u.reads ? [`Read by ${plural(u.reads, "query job")}${u.shapes ? ` through ${plural(u.shapes, "query shape")}` : ""} in the last ${u.window_days} days, last `, when(u.last_read), "."]
          : h("span", { class: "muted" }, `No synced query job read it in the last ${u.window_days} days.`)),
        u.read_with.length ? [h("h3", {}, "Often read with"), table(["Table", "Jobs that read both"], u.read_with.map((r) => [r.key ? entryLink(r.key, r.table) : r.table, String(r.jobs)]))] : null);
    }
    if (entry.kind === "table") parts.push(deferred("Query history", () => historySection(api, entry.key)));
  }
  parts.push(joinsSection(entry), documentedIn(entry));
  if ((entry.quality?.results || []).length) {
    parts.push(h("h2", {}, ["Quality ", qualityBadge(entry.quality.status)]), qualityTable(entry.quality.results, entry.key));
  }
  if (entry.kind === "table" || entry.kind === "column") {
    const changes = deferred("Changes", (since) => changesSection(api, entry.key, since));
    parts.push(h("h2", {}, "What changed"), changes,
      h("h2", {}, "History"), table(["Revision", "By", "When", ""], entry.history.map((r, n) => [h("code", {}, r.revision), r.registered_by, when(r.at),
        n ? h("button", { type: "button", class: "link", onclick: () => changes.show(r.revision) }, "changes since") : ""])));
  } else {
    parts.push(h("h2", {}, "History"), table(["Revision", "By", "When"], entry.history.map((r) => [h("code", {}, r.revision), r.registered_by, when(r.at)])));
  }
  if (Object.keys(entry.source || {}).length) {
    parts.push(h("details", {}, h("summary", { class: "muted" }, "Where this came from, as the importers recorded it"),
      h("div", { class: "card" }, h("pre", { class: "mono" }, JSON.stringify(entry.source, null, 2)))));
  }
  render(...parts);
}

// dbt records {tool: "dbt", ...}; the BigQuery, Dataform and OpenLineage importers each keep their details under their name
function sources(source) {
  const named = Object.keys(source || {}).filter((k) => source[k] && typeof source[k] === "object" && k !== "code");
  const found = [...new Set([...(typeof source?.tool === "string" ? [source.tool] : []), ...named])];
  return found.length ? found.join(", ") : "registered by hand";
}

async function historySection(api, key) {
  const history = await api(`/v1/query-history?table=${enc(short(key))}&since=30d&limit=20`);
  if (!history.jobs.length) return h("p", { class: "muted" }, "No query jobs recorded in the last 30 days.");
  return h("div", {}, h("h2", {}, `Query jobs in the last 30 days (${history.totals.jobs})`),
    table(["Job", "Read or write", "State", "Created"], history.jobs.map((j) => [[h("code", {}, j.job_id), " ", consoleLink(gcp.job(j.project, j.location, j.job_id))], j.roles.join(", "), stateBadge(j.state, j.outcome), when(j.created)])),
    history.more ? h("p", { class: "muted" }, "More jobs than shown.") : null);
}

// ---- documents ------------------------------------------------------------------------------------------------
function documentedIn(entry) {
  const docs = entry.documents || [];
  return h("div", {}, h("h2", {}, `Documented in (${docs.length})`),
    docs.length ? h("ul", { class: "results" }, docs.map((d) => h("li", {},
      h("div", {}, kindBadge("document"), " ", entryLink(d.document, d.title || short(d.document)), d.doc_kind ? h("span", { class: "muted" }, ` · ${d.doc_kind}`) : null,
        d.section ? h("span", { class: "muted" }, " · ", h("code", {}, `#${d.section}`)) : null,
        d.through !== entry.key ? h("span", { class: "muted" }, d.from_definition ? " · about " : d.tenant && d.through.startsWith(entry.kind) ? " · about its copy "
          : entry.kind === "table" && d.through.startsWith("column:") ? " · about its column " : " · about its table ", entryLink(d.through)) : null,
        d.changed_since ? [" ", h("span", { class: "status warning", title: "Redefined after the page described it" }, "△ redefined since the page described it")] : null),
      d.says || d.claim ? h("p", {}, claimBadge(d.claim, d.severity), d.claim ? " " : null, d.says, tenantNote(d)) : null)))
      : h("p", { class: "muted" }, "No document describes this yet."));
}

// ---- Markdown ---------------------------------------------------------------------------------------------------
// A page's Markdown drawn as elements. Nothing in the file is parsed as HTML and no image is fetched: every node is
// made here, and a link goes only to http(s), mailto, a heading of this page or another page in the catalog.
function markdown(source, doc = {}) {
  const anchors = (doc.headings || []).map((x) => x.anchor);
  const repo = doc.key && doc.path && doc.key.endsWith(`/${doc.path}`) ? doc.key.slice(0, -doc.path.length) : null;  // "document:<repo>/"
  const fileUrl = /^https?:\/\//.test(doc.url || "") ? doc.url : null;
  let headingNo = 0;

  const toHeading = (id) => (event) => { event.preventDefault(); document.getElementById(`md-${id}`)?.scrollIntoView({ block: "start" }); };
  function link(target, children) {
    const [path, hash = ""] = target.split("#");
    if (/^(https?:\/\/|mailto:)/i.test(target)) return h("a", { href: target, target: "_blank", rel: "noopener noreferrer" }, children);
    if (/^[a-z][a-z0-9+.-]*:/i.test(target) || target.startsWith("//")) return h("span", {}, children);  // javascript:, data: and the like stay text
    if (!path) return h("a", { href: `#${hash}`, onclick: toHeading(hash) }, children);
    if (repo && !path.startsWith("/")) {
      const parts = doc.path.split("/").slice(0, -1);
      for (const part of path.split("/")) { if (part === "..") parts.pop(); else if (part && part !== ".") parts.push(part); }
      if (/\.md$/i.test(path)) return h("a", { href: entryHref(repo + parts.join("/")) }, children);
    }
    if (fileUrl) { try { return h("a", { href: new URL(target, fileUrl).href, target: "_blank", rel: "noopener noreferrer" }, children); } catch { /* not an address */ } }
    return h("span", {}, children);
  }

  // The first of these that matches earliest wins; code is first so nothing inside it is read as Markdown.
  const INLINE = [
    [/`+/, (m, rest) => { const end = rest.indexOf(m[0], m[0].length); return end < 0 ? null : [h("code", {}, rest.slice(m[0].length, end).replace(/^ (.*) $/, "$1")), end + m[0].length]; }],
    [/\\([\\`*_{}[\]()#+\-.!|<>~])/, (m) => [m[1], m[0].length]],
    [/!\[([^\]]*)\]\(\s*<?((?:[^()\s<>]|\([^()\s]*\))+)>?(?:\s+"[^"]*")?\s*\)/, (m) => [link(m[2], `${m[1] || "image"} (image)`), m[0].length]],
    [/\[((?:[^\[\]]|\[[^\]]*\])+)\]\(\s*<?((?:[^()\s<>]|\([^()\s]*\))+)>?(?:\s+"[^"]*")?\s*\)/, (m) => [link(m[2], inline(m[1])), m[0].length]],
    [/<((?:https?:\/\/|mailto:)[^>\s]+)>/, (m) => [link(m[1], m[1].replace(/^mailto:/, "")), m[0].length]],
    [/\bhttps?:\/\/[^\s<>]*[^\s<>.,;:!?)'"\]]/, (m) => [link(m[0], m[0]), m[0].length]],
    [/(\*\*|__)(?=\S)([\s\S]*?\S)\1/, (m) => [h("strong", {}, inline(m[2])), m[0].length]],
    [/~~(?=\S)([\s\S]*?\S)~~/, (m) => [h("del", {}, inline(m[1])), m[0].length]],
    [/\*(?=\S)([^*]*?\S)\*|(?<![A-Za-z0-9])_(?=\S)([^_]*?\S)_(?![A-Za-z0-9])/, (m) => [h("em", {}, inline(m[1] ?? m[2])), m[0].length]],
    [/<br\s*\/?>| {2,}\n|\\\n/, (m) => [h("br"), m[0].length]],
  ];
  function inline(text) {
    const out = [];
    let rest = text;
    while (rest) {
      let best = null;
      for (const [pattern, make] of INLINE) {
        const m = pattern.exec(rest);
        if (m && (!best || m.index < best.m.index)) best = { m, make };
      }
      if (!best) break;
      const made = best.make(best.m, rest.slice(best.m.index));
      out.push(rest.slice(0, best.m.index) + (made ? "" : best.m[0]));
      if (made) out.push(made[0]);
      rest = rest.slice(best.m.index + (made ? made[1] : best.m[0].length));
    }
    out.push(rest);
    return out.filter((x) => x !== "");
  }

  const cells = (line) => line.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, "|"));
  const DIVIDER = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
  const ITEM = /^(\s*)([-*+]|\d{1,9}[.)])(\s+|$)/;
  const startsBlock = (line) => /^\s{0,3}(```|~~~|#{1,6}\s|>)/.test(line) || /^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line) || ITEM.test(line);

  function blocks(lines) {
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i += 1; continue; }
      const fence = /^\s{0,3}(```+|~~~+)\s*([\w+-]*)/.exec(line);
      if (fence) {
        const code = [];
        for (i += 1; i < lines.length && !new RegExp(`^\\s{0,3}${fence[1]}+\\s*$`).test(lines[i]); i += 1) code.push(lines[i]);
        i += 1;
        out.push(h("pre", { class: "mono" }, h("code", fence[2] ? { "data-language": fence[2] } : {}, code.join("\n"))));
        continue;
      }
      if (/^\s{0,3}<!--/.test(line)) { while (i < lines.length && !lines[i].includes("-->")) i += 1; i += 1; continue; }
      const heading = /^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$/.exec(line);
      if (heading) {  // a page's own headings start under this page's "Page" heading
        const id = anchors[headingNo++];
        out.push(h(`h${Math.min(heading[1].length + 2, 6)}`, { class: `md-h${heading[1].length}`, id: id ? `md-${id}` : null }, inline(heading[2])));
        i += 1; continue;
      }
      if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line)) { out.push(h("hr")); i += 1; continue; }
      if (/^\s{0,3}>/.test(line)) {
        const quoted = [];
        for (; i < lines.length && lines[i].trim() && (/^\s{0,3}>/.test(lines[i]) || !startsBlock(lines[i])); i += 1) quoted.push(lines[i].replace(/^\s{0,3}>\s?/, ""));
        out.push(h("blockquote", {}, blocks(quoted)));
        continue;
      }
      if (line.includes("|") && i + 1 < lines.length && DIVIDER.test(lines[i + 1]) && lines[i + 1].includes("-")) {
        const head = cells(line), align = cells(lines[i + 1]).map((c) => (c.endsWith(":") ? (c.startsWith(":") ? "center" : "right") : null));
        const rows = [];
        for (i += 2; i < lines.length && lines[i].trim() && lines[i].includes("|"); i += 1) rows.push(cells(lines[i]));
        const cell = (tag, text, n) => h(tag, { class: align[n] ? `md-${align[n]}` : null, scope: tag === "th" ? "col" : null }, inline(text || ""));
        out.push(h("div", { class: "md-table" }, h("table", {}, h("thead", {}, h("tr", {}, head.map((c, n) => cell("th", c, n)))),
          h("tbody", {}, rows.map((r) => h("tr", {}, head.map((_, n) => cell("td", r[n], n))))))));
        continue;
      }
      const first = ITEM.exec(line);
      if (first && first[1].length < 4) {
        const ordered = /\d/.test(first[2]), indent = first[1].length, items = [];
        while (i < lines.length) {
          const m = ITEM.exec(lines[i]);
          if (!m || m[1].length !== indent || /\d/.test(m[2]) !== ordered) break;
          const width = m[0].length, body = [lines[i].slice(width)];
          for (i += 1; i < lines.length; i += 1) {  // what is indented under the item, and blank lines between such lines, are its own
            const blank = !lines[i].trim(), deep = /^\s*/.exec(lines[i])[0].length;
            if (blank) { const next = lines.slice(i + 1).find((x) => x.trim()); if (next === undefined || /^\s*/.exec(next)[0].length <= indent) break; body.push(""); continue; }
            if (deep <= indent && startsBlock(lines[i])) break;
            body.push(deep > indent ? lines[i].slice(Math.min(deep, width)) : lines[i]);
          }
          const task = /^\[([ xX])\]\s+/.exec(body[0]);
          if (task) body[0] = body[0].slice(task[0].length);
          const made = blocks(body), only = made.length && made[0].tagName === "P" && !made.slice(1).some((x) => x.tagName === "P");
          items.push(h("li", { class: task ? "md-task" : null }, task ? [h("input", { type: "checkbox", disabled: true, checked: task[1] !== " " }), " "] : null,
            only ? [...made[0].childNodes] : null, made.slice(only ? 1 : 0)));
        }
        out.push(h(ordered ? "ol" : "ul", ordered && parseInt(first[2], 10) !== 1 ? { start: parseInt(first[2], 10) } : {}, items));
        continue;
      }
      const para = [line.replace(/^\s+/, "")];
      for (i += 1; i < lines.length && lines[i].trim() && !startsBlock(lines[i]) && !(lines[i].includes("|") && i + 1 < lines.length && DIVIDER.test(lines[i + 1])); i += 1) para.push(lines[i].replace(/^\s+/, ""));
      out.push(h("p", {}, inline(para.join("\n"))));
    }
    return out;
  }
  return blocks(String(source).replace(/\r\n?/g, "\n").replace(/\t/g, "    ").split("\n"));
}

// A document's description is its first paragraph, which is Markdown: as words alone where it sits among other entries.
const plainWords = (entry) => (entry.kind === "document" && entry.description ? markdown(entry.description).map((b) => b.textContent).join(" ") : entry.description);

function documentPage(render, d) {
  const safeUrl = /^https?:\/\//.test(d.url || "") ? d.url : null;
  const bySection = new Map();
  for (const link of d.describes) {
    const section = link.section || "";
    if (!bySection.has(section)) bySection.set(section, []);
    bySection.get(section).push(link);
  }
  const unresolved = d.unresolved || [];
  render(
    h("div", {}, kindBadge("document"), d.doc_kind ? [" ", h("span", { class: "badge" }, d.doc_kind)] : null, d.retired ? [" ", h("span", { class: "status warning" }, "retired")] : null),
    h("h1", {}, d.title),
    d.description ? markdown(d.description, d).filter((b) => b.tagName === "P").slice(0, 1).map((b) => h("p", { class: "sub" }, [...b.childNodes])) : null,
    h("div", { class: "card" }, facts([
      ["Key", h("code", {}, d.key)], ["Owner", d.owner], ["Kind", d.doc_kind],
      ["File", safeUrl ? h("a", { href: safeUrl, target: "_blank", rel: "noopener noreferrer" }, d.path, " ↗") : d.path],
      ["Commit", d.commit ? h("code", {}, d.commit) : "not recorded"],
      ["Patterns", (d.patterns || []).length ? d.patterns.map((p, n) => [n ? ", " : "", h("code", {}, p)]) : null],
      ["Revision", [`${d.revision} by ${d.registered_by}, `, when(d.at)]],
    ])),
    d.retired ? h("div", { class: "missing" }, "△ This page is gone from its repository. What it described is kept in its history, not as current.") : null,
    h("h2", {}, `Describes (${d.describes.length})`),
    d.describes.length ? [...bySection.entries()].map(([section, links]) => h("div", {},
      h("h3", {}, section ? h("code", {}, `#${section}`) : "The whole page"),
      table(["Entry", "Kind", "Says", ""], links.map((l) => [entryLink(l.key, l.title), kindBadge(l.kind),
        (l.claims || []).length ? l.claims.map((c) => h("div", {}, claimBadge(c.claim, c.severity), " ", c.says || "", tenantNote(c))) : l.says || "",
        l.changed_since ? changedBadge() : ""]))))
      : h("p", { class: "muted" }, d.retired ? "Nothing now." : "Nothing in the catalog yet."),
    (d.joins || []).length ? [h("h2", {}, `Joins (${d.joins.length})`),
      joinRows(d.joins.map((j) => ({ ...j, on: j.on.map(([left, right]) => ({ left, right })) })))] : null,
    unresolved.length ? [h("h2", {}, `Not found (${unresolved.length})`),
      unresolved.map((u) => h("div", { class: "missing" }, "△ ", u.startsWith("section ") ? `names a ${u} that the page has no heading for` : u.startsWith("join ") ? `says a ${u}` : `names ${u}, which the catalog does not have`))] : null,
    d.headings.length ? [h("h2", {}, "Headings"), h("ul", {}, d.headings.map((x) => h("li", { class: `md-level-${Math.min(x.level, 6)}` }, h("a", { href: `#${x.anchor}`, onclick: (e) => { e.preventDefault(); document.getElementById(`md-${x.anchor}`)?.scrollIntoView({ block: "start" }); } }, x.text), " ", h("code", { class: "muted" }, `#${x.anchor}`))))] : null,
    (d.relied_on_by || []).length ? [h("h2", {}, `Relied on by (${d.relied_on_by.length})`),
      table(["Model version", "Revision", "For", ""], d.relied_on_by.map((r) => [h("a", { href: `#/model/${enc(r.model)}/${enc(r.version)}` }, `${r.model} ${r.version}`),
        h("code", {}, r.revision), r.why || "", r.changed_since ? h("span", { class: "status warning", title: "The page was corrected after this version relied on it" }, "△ corrected since") : ""]))] : null,
    h("h2", {}, "Page"), h("div", { class: "card markdown" }, markdown(d.text || "", d)),
    h("h2", {}, "History"), table(["Revision", "By", "When"], d.history.map((r) => [h("code", {}, r.revision), r.registered_by, when(r.at)])));
}

function step(label, what, ...details) {
  return h("li", {}, h("div", { class: "step" }, label), h("div", { class: "what" }, what), details.filter(Boolean).map((d) => h("div", { class: "muted" }, d)));
}

function failingAtTraining(trace) {
  const failing = trace.quality_at_training || [];
  return failing.length ? [h("h2", {}, `Failing a test when it was trained (${failing.length})`),
    qualityTable(failing)] : [];
}

function qualityBadge(status) {
  const cls = { fail: "status critical", error: "status critical", warn: "status warning", pass: "status good" }[status] || "status";
  return h("span", { class: cls }, status);
}

function qualityTable(results, key) {
  return table(["Test", "On", "Status", "Failing", "When", "Source"], results.map((r) => [
    r.kind && r.kind !== r.test ? [r.test, h("span", { class: "muted" }, ` · ${r.kind}`)] : r.test,
    [r.entry === key ? "this entry" : entryLink(r.entry, r.from_definition || r.tenant ? short(r.entry) : short(r.entry).split(".").pop()), tenantNote(r)], qualityBadge(r.status),
    r.failures ? r.failures.toLocaleString() : "", [when(r.observed_at), r.current === null ? h("div", { class: "muted" }, "Definition at test time unknown") : r.current === false ? h("div", { class: "muted" }, "before its latest revision") : null],
    r.source]));
}

function reliedOn(trace) {
  return (trace.relied_on || []).length ? [h("h2", {}, `Relied on (${trace.relied_on.length})`),
    table(["Document", "Revision", "For", ""], trace.relied_on.map((d) => [entryLink(d.document, d.title), h("code", {}, d.revision), d.why || "",
      d.changed_since ? h("span", { class: "status warning", title: "The page was corrected after this version relied on it" }, "△ corrected since") : ""]))] : [];
}

function verificationBanner(data) {
  if (data.checks?.written_again_before_snapshot || data.verification === "conflict") {
    return h("div", { class: "error", role: "alert" }, h("strong", {}, "Conflicting writes. "),
      "The recorded producer cannot be confirmed. Other writers before the snapshot include ", (data.checks.written_by || []).join(", "), ".");
  }
  return data.verification === "incomplete" ? h("div", { class: "missing" }, "Incomplete evidence. Review the missing links below.") : null;
}

function missingList(missing) {
  return [h("h2", {}, missing.length ? `Not established (${missing.length})` : "Not established"),
    missing.length ? missing.map((m) => h("div", { class: "missing" }, "△ ", m)) : h("p", { class: "status good" }, "✓ Every link of this trace is recorded.")];
}

// what a person said created a table or file: a script, a notebook, a query; links only to http(s) addresses
function createdBy(c) {
  if (!c) return null;
  const where = c.path || c.url || c.command || "";
  const safe = /^https?:\/\//.test(c.url || "") ? c.url : null;
  return h("span", {}, h("span", { class: "badge" }, c.kind), " ", safe ? h("a", { href: safe, target: "_blank", rel: "noopener noreferrer" }, where, " ↗") : h("code", {}, where),
    c.commit ? h("span", { class: "muted" }, ` at ${c.commit.slice(0, 12)}`) : null,
    c.uncommitted ? h("span", { class: "status warning", title: "The file had changes not in that commit" }, " △ uncommitted changes") : null,
    c.command && c.command !== where ? h("div", {}, h("code", {}, c.command)) : null, c.note ? h("div", { class: "muted" }, c.note) : null,
    h("div", { class: "muted" }, "as stated; not checked against a run"));
}

function filesSteps(files) {
  const written = files.produced_by;
  const exported = files.exported_from;
  return [
    step("Written by", written ? `${written.pipeline_run.split("/").pop()} / task ${written.task}` : files.created_by ? files.created_by.kind : "not recorded",
      written ? h("span", {}, written.pipeline_run, " ", consoleLink(gcp.pipelineRun(written.pipeline_run)))
        : files.created_by ? createdBy(files.created_by) : "the files were named by URI, not read from a pipeline task's output",
      written?.state ? h("span", {}, stateBadge(written.state, written.outcome)) : null),
    step("Exported from", exported ? entryLink(`table:${exported.table}`, exported.table) : "not recorded",
      exported ? h("span", {}, "table-level lineage only, pinned when the files were recorded",
        exported.changed_since ? [" ", changedBadge()] : null) : null),
    ...(files.exported_by || []).map((j) => {
      const [, project, location, id] = /^(.+):([A-Za-z0-9-]+)\.([\w-]+)$/.exec(j.job) || [];
      return step("Exported by", j.job, h("span", {}, `BigQuery ${j.statement_type} job`, j.rows !== null ? ` · ${plural(j.rows, "row")}` : "",
        j.files !== null ? ` · ${plural(j.files, "file")}` : "", " · ", when(j.created), " ", consoleLink(gcp.job(project, location, id))));
    }),
    ...(files.row_filter ? [step("Row filter", h("code", {}, files.row_filter.expression || "?"),
      files.row_filter.columns.length ? h("span", {}, "filters on ", files.row_filter.columns.map((c, n) => [n ? ", " : "", entryLink(`column:${c}`, c)])) : null)] : [])];
}

function fieldSources(c) {
  const direct = (c.derived_from || []).map((d, n) => [n ? ", " : "", entryLink(`column:${d.column ?? d}`, d.column ?? d), d.changed_since ? [" ", changedBadge()] : ""]);
  return [direct, (c.upstream || []).map((e) => h("div", {}, "Upstream · ", short(e.via), " ← ", entryLink(e.key, short(e.key)), " ", h("code", {}, e.revision)))];
}

function lineageCell(status) {
  return status === "resolved" ? h("span", { class: "status good" }, "✓ resolved")
    : status === "not_claimed" ? h("span", { class: "muted" }, "not claimed") : h("span", { class: "status warning" }, `△ ${status}`);
}

async function modelPage({ render, api }, name, version) {
  const trace = await api(`/v1/models/${enc(name)}/versions/${enc(version)}/trace`);
  const p = trace.produced_by, read = trace.read;
  if (read.kind === "gcs_files") return modelOnFilesPage(render, trace);
  render(
    h("div", {}, kindBadge("project"), h("span", { class: "muted" }, " model version")),
    h("h1", {}, `${trace.model} ${trace.version}`),
    verificationBanner(read),
    h("p", { class: "sub" }, "Training inputs and the definitions pinned when the dataset was built."),
    h("ol", { class: "trace" },
      step("Model artifact", trace.artifact.uri, `generation ${trace.artifact.generation}`, `Manifest SHA-256 ${trace.artifact.sha256}`, `Verification method · ${trace.artifact.verified_by || "unknown"}`, consoleLink(gcp.object(trace.artifact.uri))),
      step("Trained by", `${p.pipeline_run.split("/").pop()} / task ${p.task}`, h("span", {}, p.pipeline_run, " ", consoleLink(gcp.pipelineRun(p.pipeline_run))),
        p.training_commit ? `training code at commit ${p.training_commit}` : "training code commit not recorded",
        p.prediction_cutoff ? `prediction cutoff ${p.prediction_cutoff}` : null),
      step("Read dataset version", h("a", { href: `#/dataset/${enc(read.dataset_version)}` }, read.dataset_version),
        h("span", {}, "a snapshot of ", entryLink(`table:${read.snapshot_of}`), " ", consoleLink(gcp.table(read.snapshot), "Snapshot in BigQuery")))),
    h("h2", {}, `Inputs (${trace.inputs.length})`),
    trace.inputs.map((i) => h("div", { class: "card", style: null },
      h("div", {}, h("strong", {}, i.field), h("span", { class: "muted" }, ` · ${i.role}${i.position !== null ? ` #${i.position}` : ""}`),
        i.lineage !== "resolved" ? h("span", { class: "status warning" }, ` △ lineage ${i.lineage}`) : null),
      h("ol", { class: "trace", style: null },
        step("Expression", h("code", {}, i.expression ?? "?"), i.column ? h("span", {}, "column ", entryLink(`column:${i.column}`)) : null),
        step("Built by", i.produced_by.dataform_invocation ? i.produced_by.dataform_invocation.split("/").pop() : "?",
          i.produced_by.dataform_invocation, i.produced_by.state ? h("span", {}, stateBadge(i.produced_by.state), " ", consoleLink(gcp.invocation(i.produced_by.dataform_invocation))) : null),
        step("Executed as", i.executed_as ? i.executed_as.job_id : "an unknown job",
          i.executed_as ? h("span", {}, `BigQuery job in ${i.executed_as.project}, ${i.executed_as.location} · ${i.executed_as.statement_type} `,
            consoleLink(gcp.job(i.executed_as.project, i.executed_as.location, i.executed_as.job_id))) : null),
        step("Defined in", i.defined_in.file || "?", i.defined_in.commit ? `commit ${i.defined_in.commit}` : "no git commit"),
        step("Direct inputs", i.derived_from.length ? fieldSources(i) : "?")))),
    ...reliedOn(trace), ...failingAtTraining(trace), ...missingList(trace.missing));
}

function modelOnFilesPage(render, trace) {
  const p = trace.produced_by, read = trace.read;
  render(
    h("div", {}, kindBadge("project"), h("span", { class: "muted" }, " model version")),
    h("h1", {}, `${trace.model} ${trace.version}`),
    h("p", { class: "sub" }, read.exported_by
      ? "Trained on files a BigQuery export job wrote. The files prove the exact bytes the trainer read; the job's SELECT is each field's definition."
      : "Trained on files a pipeline exported, not on a BigQuery snapshot. The files prove the exact bytes the trainer read; "
        + "they do not show which build produced them, so no column lineage is claimed below them."),
    h("ol", { class: "trace" },
      step("Model artifact", trace.artifact.uri, `generation ${trace.artifact.generation}`, `Manifest SHA-256 ${trace.artifact.sha256}`, `Verification method · ${trace.artifact.verified_by || "unknown"}`, consoleLink(gcp.object(trace.artifact.uri))),
      step("Trained by", `${p.pipeline_run.split("/").pop()} / task ${p.task}`, h("span", {}, p.pipeline_run, " ", consoleLink(gcp.pipelineRun(p.pipeline_run))),
        p.training_commit ? `training code at commit ${p.training_commit}` : "training code commit not recorded"),
      step("Read files", h("a", { href: `#/dataset/${enc(read.dataset_version)}` }, read.uri), `${plural(read.objects, "object")}, generations pinned`,
        consoleLink(gcp.folder(read.uri))),
      ...filesSteps(read)),
    h("h2", {}, `Inputs (${trace.inputs.length})`),
    table(["Field", "Role", "Type", "Expression", "From", "Lineage"], trace.inputs.map((i) => [h("strong", {}, i.field),
      `${i.role}${i.position !== null ? ` #${i.position}` : ""}`, i.dtype || "?", i.expression ? h("code", {}, i.expression) : "", fieldSources(i),
      lineageCell(i.lineage)])),
    ...reliedOn(trace), ...failingAtTraining(trace), ...missingList(trace.missing));
}

function filesPage(render, d) {
  render(
    h("div", {}, h("span", { class: "kind table" }, "dataset version"), " ", h("span", { class: "badge" }, "files")),
    h("h1", {}, d.reference),
    h("p", { class: "sub" }, "Cloud Storage files a training run read, each pinned to the object generation recorded. " + (d.exported_by
      ? "They are bound to the BigQuery export job that wrote them, whose SELECT defines each field."
      : "Its fields come from the Parquet schema; column lineage below them is not claimed.")),
    h("ol", { class: "trace" }, step("Files", d.uri, `${plural(d.objects.length, "object")}, generations pinned`, consoleLink(gcp.folder(d.uri))), ...filesSteps(d)),
    h("h2", {}, `Fields (${d.columns.length})`),
    table(["Field", "Type", "Expression", "From", "Lineage"], d.columns.map((c) => [c.field, c.dtype || "?", c.expression ? h("code", {}, c.expression) : "",
      fieldSources(c), lineageCell(c.lineage)]), "The fields of these files are not known."),
    h("h2", {}, `Objects (${d.objects.length})`),
    table(["Object", "Generation", "Size"], d.objects.map((o) => [[h("code", {}, o.uri), " ", consoleLink(gcp.object(o.uri))], h("code", {}, o.generation),
      o.size === null ? "?" : `${o.size.toLocaleString()} bytes`])),
    h("h2", {}, "Recorded"), facts([["By", d.recorded_by], ["When", when(d.recorded_at)]]),
    ...missingList(d.missing));
}

async function datasetPage({ render, api }, reference) {
  const d = await api(`/v1/datasets/${enc(reference)}/trace`);
  if (d.kind === "gcs_files") return filesPage(render, d);
  render(
    h("div", {}, h("span", { class: "kind table" }, "dataset version")),
    h("h1", {}, d.reference),
    verificationBanner(d),
    h("p", { class: "sub" }, "A snapshot handed on by a build, with each field pinned to the definition that build used."),
    h("ol", { class: "trace" },
      step("Snapshot of", entryLink(`table:${d.snapshot_of}`), `taken ${d.snapshot_time}`, h("span", {}, consoleLink(gcp.table(d.snapshot), "Snapshot in BigQuery"))),
      step("Produced by", d.produced_by.dataform_invocation ? d.produced_by.dataform_invocation.split("/").pop() : "?", d.produced_by.dataform_invocation,
        h("span", {}, stateBadge(d.produced_by.state, d.produced_by.outcome), " ", when(d.produced_by.started), " → ", when(d.produced_by.ended), " ",
          consoleLink(gcp.invocation(d.produced_by.dataform_invocation)))),
      step("Executed as", d.executed_as ? d.executed_as.job_id : "an unknown job",
        d.executed_as ? h("span", {}, `BigQuery job in ${d.executed_as.project}, ${d.executed_as.location} · ${d.executed_as.statement_type} · ${(d.executed_as.billed_bytes ?? 0).toLocaleString()} bytes billed `,
          consoleLink(gcp.job(d.executed_as.project, d.executed_as.location, d.executed_as.job_id))) : null),
      step("Defined in", d.defined_in.file || "?", d.defined_in.commit ? `commit ${d.defined_in.commit}` : "no git commit")),
    h("h2", {}, `Fields (${d.columns.length})`),
    table(["Field", "Expression", "From", "Lineage"], d.columns.map((c) => [entryLink(`column:${c.column}`, c.field), h("code", {}, c.expression ?? "?"),
      fieldSources(c),
      c.lineage === "resolved" ? h("span", { class: "status good" }, "✓ resolved") : h("span", { class: "status warning" }, `△ ${c.lineage}`)])),
    h("h2", {}, "Checks"),
    facts([["Snapshot copies the target", d.checks.snapshot_copies_target ? "yes" : "no"], ["Taken after the build ended", d.checks.snapshot_after_build ? "yes" : "no"],
      ["Written again before the snapshot", d.checks.written_again_before_snapshot === null ? "unknown: history does not reach it" : d.checks.written_again_before_snapshot ? "yes" : "no"],
      ["Recorded", [`by ${d.recorded_by}, `, when(d.recorded_at)]]]),
    ...missingList(d.missing));
}

function modelVersionsTable(models, withModel = true) {
  return table([...(withModel ? ["Model"] : []), "Version", "Trained on", "Artifact", "Training ended", "Recorded"], models.map((m) => [
    ...(withModel ? [entryLink(`project:${m.model}`, m.model)] : []),
    h("a", { href: `#/model/${enc(m.model)}/${enc(m.version)}` }, m.version),
    h("a", { href: `#/dataset/${enc(m.dataset_version)}` }, m.dataset_version), [h("code", {}, m.artifact), " ", consoleLink(gcp.object(m.artifact))],
    when(m.trained_at), [when(m.recorded_at), ` by ${m.recorded_by}`]]),
  "No model version is recorded yet. Import one with odcl import --vertex-manifest.");
}

async function modelsPage({ render, api }) {
  const models = await api("/v1/models");
  render(h("h1", {}, "Model versions"),
    h("p", { class: "sub" }, "Most recently recorded first. The latest version on each project follows training completion time."),
    modelVersionsTable(models));
}

function select(label, value, options, go) {
  return h("label", { class: "muted" }, `${label} `, h("select", { "aria-label": label, onchange: (e) => go(e.target.value) },
    options.map(([v, t]) => h("option", { value: v, selected: v === value }, t))));
}

async function tablesPage({ render, api }, params) {
  const layer = params.get("layer") || "", system = params.get("system") || "", sort = params.get("sort") || "";
  const copies = params.get("copies") || "", retired = params.get("retired") || "";
  const page = Math.max(1, parseInt(params.get("page") || "1", 10) || 1);
  const asked = new URLSearchParams({ limit: PAGE_SIZE, offset: (page - 1) * PAGE_SIZE });
  for (const [k, v] of [["layer", layer], ["system", system], ["sort", sort], ["copies", copies], ["retired", retired]]) if (v) asked.set(k, v);
  const found = await api(`/v1/tables/page?${asked}`);
  const shown = found.tables, pages = Math.max(1, Math.ceil(found.total / PAGE_SIZE));
  const choices = (values) => [["", "all"], ...values.map((v) => [v, v])];
  const href = (next) => {
    const q = new URLSearchParams({ layer, system, sort, copies, retired, page: "", ...next });  // a new filter or order starts at the first page
    for (const [k, v] of [...q]) if (!v || (k === "page" && v === "1")) q.delete(k);
    return `#/tables${q.toString() ? `?${q}` : ""}`;
  };
  const go = (next) => { location.hash = href(next); };
  const first = (page - 1) * PAGE_SIZE + 1;
  const jump = (e) => { const n = parseInt(e.target.value, 10); if (n >= 1 && n <= pages && n !== page) go({ page: String(n) }); else e.target.value = page; };
  const pager = () => found.total > PAGE_SIZE ? h("div", { class: "controls pager" },
    page > 1 ? h("a", { href: href({ page: String(page - 1) }) }, "← Previous") : h("span", { class: "muted" }, "← Previous"),
    h("label", { class: "muted" }, "Page ", h("input", { type: "number", min: 1, max: pages, value: page, "aria-label": "Page", onchange: jump }), ` of ${pages.toLocaleString()}`),
    page < pages ? h("a", { href: href({ page: String(page + 1) }) }, "Next →") : h("span", { class: "muted" }, "Next →"),
    shown.length ? h("span", { class: "muted" }, `${first.toLocaleString()}–${(first + shown.length - 1).toLocaleString()} of ${found.total.toLocaleString()}`) : null) : null;
  render(h("h1", {}, "Tables"),
    h("p", { class: "sub" }, "Every table the importers and people have registered. A definition stands for its copies in each tenant. Find a table or a column by searching."),
    h("div", { class: "controls" }, select("Layer", layer, choices(found.layers), (v) => go({ layer: v })),
      select("System", system, choices(found.systems), (v) => go({ system: v })),
      select("Order", sort, [["", "by name"], ["reads", "most read first"]], (v) => go({ sort: v })),
      h("label", {}, h("input", { type: "checkbox", checked: copies === "1", onchange: (e) => go({ copies: e.target.checked ? "1" : "" }) }), " Show copies"),
      h("span", { class: "muted" }, plural(found.total, "table"))),
    shown.length ? [pager(), scrollTable("Tables, usage and measurements", h("table", {},
      h("thead", {}, h("tr", {}, ["Table", "Layer", "System", "Columns", "Rows", "Size", "Used by", "Reads (30d)", "Changed"].map((x, i) => h("th", { scope: "col", class: i >= 3 && i <= 7 ? "num" : null }, x)))),
      h("tbody", {}, shown.map((t) => h("tr", {},
        h("td", {}, entryLink(t.key, t.title), standsNote(t), t.description ? h("div", { class: "muted" }, t.description.length > 140 ? `${t.description.slice(0, 140)}…` : t.description) : null),
        h("td", {}, t.layer || ""), h("td", {}, t.system || ""), h("td", { class: "num" }, String(t.columns)),
        h("td", { class: "num", title: t.measured && t.measured.modified ? `Data last modified ${t.measured.modified.slice(0, 10)}` : null }, t.measured && t.measured.rows !== null ? t.measured.rows.toLocaleString() : "—"),
        h("td", { class: "num" }, (t.measured && bytesText(t.measured.bytes)) || "—"),
        h("td", { class: "num" }, t.used_by ? plural(t.used_by, "project") : "—"), h("td", { class: "num" }, t.reads ? t.reads.toLocaleString() : "—"),
        h("td", {}, when(t.changed))))))), pager()]
      : h("p", { class: "muted" }, found.total ? "No table on this page." : layer || system ? "No table matches these filters." : "No table is registered yet."));
}

async function projectsPage({ render, api }) {
  const projects = await api("/v1/projects");
  render(h("h1", {}, "Projects"),
    h("p", { class: "sub" }, "Anything that uses data: a model, an analysis, a dashboard. A project with trained versions is a model."),
    h("div", { class: "controls" }, h("span", { class: "muted" }, plural(projects.length, "project"))),
    projects.length ? h("table", {},
      h("thead", {}, h("tr", {}, ["Project", "Owner", "Uses", "Latest model version", "Changed"].map((x, i) => h("th", { scope: "col", class: i === 2 ? "num" : null }, x)))),
      h("tbody", {}, projects.map((p) => h("tr", {},
        h("td", {}, entryLink(p.key, p.title), p.model_versions ? [" ", h("span", { class: "badge" }, "model")] : null,
          p.description ? h("div", { class: "muted" }, p.description) : null),
        h("td", {}, p.owner || ""),
        h("td", { class: "num" }, plural(p.uses, "entry", "entries"), p.changed_since_used ? h("div", {}, h("span", { class: "status warning", title: "Redefined after the project used it" }, `△ ${p.changed_since_used} changed since`)) : null),
        h("td", {}, p.latest_version ? [h("a", { href: `#/model/${enc(p.title)}/${enc(p.latest_version)}` }, p.latest_version),
          p.model_versions > 1 ? h("span", { class: "muted" }, ` of ${p.model_versions}`) : null] : h("span", { class: "muted" }, "—")),
        h("td", {}, when(p.changed))))))
      : h("p", { class: "muted" }, "No project is registered yet. Register one with odcl add project, or import a model version."));
}

// where a run can be opened: its pipeline run (a Vertex task opens its run), its Dataform invocation, or its BigQuery job
function runConsole(r) {
  if (r.system === "vertex") return gcp.pipelineRun(r.kind === "pipeline_run" ? r.run : r.parent);
  if (r.system === "dataform") return gcp.invocation(r.kind === "invocation" ? r.run : r.parent)
    || (r.bigquery_job && gcp.job(r.bigquery_job.project, r.bigquery_job.location, r.bigquery_job.job_id));
  return null;
}

function runsTable(runs) {
  const keys = (list) => list.map((k, n) => [n ? ", " : "", entryLink(k)]);
  return table(["Run", "System", "State", "Started", "Ended", "Read", "Wrote"], runs.map((r) => [
    [h("span", { title: r.run }, /^projects\//.test(r.job) ? r.job.split("/").pop() : r.job), " ", consoleLink(runConsole(r))],
    r.system, stateBadge(r.state, r.outcome), when(r.started), when(r.ended), keys(r.inputs), keys(r.outputs)]), "No run is recorded yet.");
}

async function runsPage({ render, api }, params) {
  const system = params.get("system") || "";
  const page = await browse(api, "/v1/runs", system ? { system } : {}, "run", runsTable);
  const select = h("select", { "aria-label": "System", onchange: (e) => { location.hash = `#/runs${e.target.value ? `?system=${e.target.value}` : ""}`; } },
    [["", "every system"], ["dataform", "Dataform"], ["vertex", "Vertex AI"], ["openlineage", "OpenLineage"]].map(([v, t]) => h("option", { value: v, selected: v === system }, t)));
  render(h("h1", {}, "Runs"), h("p", { class: "sub" }, "Builds and training runs read from Dataform and Vertex AI, and runs reported over OpenLineage."),
    h("div", { class: "controls" }, select, page.count), page.content);
}

// ---- who is signed in -----------------------------------------------------------------------------------------
async function showAccount() {
  const slot = document.getElementById("account");
  let me = null;
  try { me = (await api("/v1/me")).user; } catch { /* the page says why where it matters */ }
  slot.replaceChildren(me ? h("a", { href: "#/account", title: `${me.name}, ${me.role}` }, me.display_name || me.name) : h("a", { href: "#/account" }, "Sign in"));
}

async function signOut() {
  sessionStorage.removeItem(TOKEN);
  const answer = await api("/auth/logout", { method: "POST" }).catch(() => ({ next: "/" }));
  location.href = answer.next || "/";
}

// whether a subscription's messages get through: failing until one does, with the last error and the next try
function deliveryBadge(delivery) {
  if (!delivery || delivery.status === "ok") return h("span", { class: "status good" }, "✓ ok");
  const next = delivery.next_attempt ? `next try ${delivery.next_attempt}` : "tried again on the next run";
  return h("span", { class: "status critical", title: `${delivery.last_error || "failed"}\nfailing since ${delivery.since} · ${delivery.attempts} tries · ${next}` },
    `✕ failing · ${delivery.attempts} ${delivery.attempts === 1 ? "try" : "tries"}`);
}

// alert subscriptions: an editor's own, or everyone's for an admin; sent by odcl alerts send after imports
async function alertsSection(api, me) {
  const subscriptions = await api("/v1/alerts/subscriptions");
  const message = h("p", { class: "muted", role: "status" });
  const remove = async (id) => {
    try { await api(`/v1/alerts/subscriptions/${enc(id)}/remove`, { method: "POST" }); route(); } catch (error) { message.textContent = error.message; }
  };
  const field = (label, control) => h("label", { class: "field" }, h("span", {}, label), control);
  const scope = h("select", { "aria-label": "About" }, [["project", "one project"], ["owner", "the projects I own"], ["all", "every project"]].map(([v, t]) =>
    h("option", { value: v }, t)));
  const project = h("input", { type: "text", placeholder: "project name", "aria-label": "Project" });
  const channel = h("select", { "aria-label": "Send to" }, [["slack", "Slack incoming webhook"], ["email", "email"], ["webhook", "webhook (JSON)"]].map(([v, t]) =>
    h("option", { value: v }, t)));
  const address = h("input", { type: "text", placeholder: "https://hooks.slack.com/services/…", "aria-label": "Address", size: 40 });
  const severity = h("select", { "aria-label": "At least" }, ["cosmetic", "additive", "semantic", "breaking"].map((v) =>
    h("option", { value: v, selected: v === "semantic" }, v)));
  scope.addEventListener("change", () => { project.hidden = scope.value !== "project"; });
  channel.addEventListener("change", () => {
    address.placeholder = { slack: "https://hooks.slack.com/services/…", email: "you@example.com", webhook: "https://…" }[channel.value];
  });
  const subscribe = async (event) => {
    event.preventDefault();
    const body = { channel: channel.value, address: address.value.trim(), min_severity: severity.value,
                   ...(scope.value === "project" ? { project: project.value.trim() } : scope.value === "owner" ? { owner: me.name } : { all: true }) };
    try { await api("/v1/alerts/subscriptions", { method: "POST", body }); route(); } catch (error) { message.textContent = error.message; }
  };
  const about = (s) => (s.scope === "project" ? entryLink(s.target, short(s.target)) : s.scope === "owner" ? `projects owned by ${s.target}` : "every project");
  return [h("h2", {}, "Alerts"),
    h("p", { class: "muted" }, "Be told when data a project uses changes after it used it, is gone from its source, or fails a data-quality test. ",
      "They are sent when ", h("code", {}, "odcl alerts send"), " runs, usually after the imports."),
    table(["About", "Sent to", "At least", "Delivery", me.role === "admin" ? "By" : null, ""].filter((x) => x !== null), subscriptions.map((s) => [
      about(s), `${s.channel} ${s.address}`, severityBadge(s.min_severity), deliveryBadge(s.delivery), ...(me.role === "admin" ? [s.created_by] : []),
      s.created_by === me.name || me.role === "admin" ? h("button", { type: "button", onclick: () => remove(s.id) }, "Remove") : ""]), "No alerts yet."),
    h("form", { class: "controls subscribe", onsubmit: subscribe }, field("About", scope), project, field("Send to", channel), address,
      field("At least", severity), h("button", { type: "submit" }, "Subscribe")),
    message];
}

async function accountPage({ render, api }) {
  const me = (await api("/v1/me")).user;
  if (!me) {
    render(h("h1", {}, "Account"), h("p", {}, "Not signed in. Reading needs no sign-in here; writing needs an API token, which an admin makes with ",
      h("code", {}, "odcl users token NAME"), "."),
      h("button", { type: "button", onclick: () => { const t = window.prompt("Paste an odcl API token:"); if (t) { sessionStorage.setItem(TOKEN, t.trim()); showAccount(); route(); } } },
        "Sign in with a token"));
    return;
  }
  const shown = h("div"), list = h("div"), message = h("p", { role: "alert" });
  const refresh = async () => {
    const tokens = await api("/v1/me/tokens");
    fill(list, table(["Token", "For", "Made", "Last used", ""], tokens.map((t) => [
      h("code", {}, t.id), t.label || "—", when(t.created_at), when(t.last_used_at),
      h("button", { type: "button", onclick: (event) => update(event, t.id) }, "Revoke")]), "No tokens."));
  };
  const update = async (event, id) => {
    const label = id ? "" : window.prompt("What is this token for? (e.g. laptop, ci)");
    if (label === null) return;
    const button = event.currentTarget;
    button.disabled = true;
    message.textContent = "";
    try {
      if (id) {
        await api(`/v1/me/tokens/${enc(id)}/revoke`, { method: "POST" });
        if (id === shown.dataset.tokenId) fill(shown);
      } else {
        const made = await api("/v1/me/tokens", { method: "POST", body: label.trim() ? { label: label.trim() } : {} });
        shown.dataset.tokenId = made.id;
        fill(shown, h("div", { class: "notice" }, h("p", {}, "Copy your new token now. It is shown only once."), h("pre", {}, made.token),
          h("p", { class: "muted" }, "Use it as ODCL_TOKEN for odcl and odcl mcp --server, or as a bearer token over HTTP.")));
      }
      try { await refresh(); } catch (error) {
        fill(message, "Token updated. Could not refresh the list. ", h("button", { type: "button", onclick: () => refresh().then(() => fill(message)).catch(() => {}) }, "Retry"));
      }
    } catch (error) {
      message.textContent = `Could not ${id ? "revoke" : "create"} token. ${error.message}`;
    } finally {
      button.disabled = false;
    }
  };
  await refresh();
  const parts = [h("h1", {}, me.display_name || me.name),
    h("p", { class: "sub" }, `${me.name} · ${me.role}`, me.email ? ` · ${me.email}` : "", me.single_sign_on ? " · signs in with single sign-on" : ""),
    h("div", { class: "controls" }, h("button", { type: "button", onclick: (event) => update(event) }, "Make an API token"), h("button", { type: "button", onclick: signOut }, "Sign out")),
    message, shown, h("h2", {}, "Your tokens"), list];
  if (me.role !== "reader") parts.push(...await alertsSection(api, me));
  if (me.role === "admin") {
    const everyone = await api("/v1/users");
    const set = async (name, change) => {
      try { await api(`/v1/users/${enc(name)}`, { method: "POST", body: change }); } catch (error) { window.alert(error.message); }
      route();
    };
    parts.push(h("h2", {}, "Users"), table(["User", "Role", "Email", "Last sign-in", "Tokens", ""], everyone.map((u) => [
      [u.display_name || u.name, u.display_name ? h("span", { class: "muted" }, ` ${u.name}`) : ""],
      u.name === me.name ? u.role : h("select", { "aria-label": `Role of ${u.name}`, onchange: (e) => set(u.name, { role: e.target.value }) },
        ["reader", "editor", "importer", "admin"].map((r) => h("option", { value: r, selected: r === u.role }, r))),
      u.email || "—", when(u.last_sign_in_at), u.tokens,
      u.name === me.name ? "" : h("button", { type: "button", onclick: () => set(u.name, { disabled: !u.disabled }) }, u.disabled ? "Enable" : "Disable")]), "No users."));
  }
  render(...parts);
}

// ---- the command palette --------------------------------------------------------------------------------------
// ⌘K (Ctrl K), or / outside a field. Typing searches the catalog; the entry selected shows what it is and the
// questions asked of it most (who uses it, what changed), answered in place. "> " lists commands: the writes the
// HTTP API offers the signed-in user (GET /v1/operations), each with a form built from the fields it takes, so an
// operation added to the table (odcl/operations.py) appears here without a line written for it.
const RECENT = "odcl-recent";
function remember(entry) {
  try {
    const seen = JSON.parse(localStorage.getItem(RECENT) || "[]").filter((r) => r.key !== entry.key);
    localStorage.setItem(RECENT, JSON.stringify([{ key: entry.key, kind: entry.kind, title: entry.title }, ...seen].slice(0, 8)));
  } catch { /* storage is off: there is no recent list */ }
}

const palette = (() => {
  const PREFIX = { t: "table", c: "column", p: "project", d: "document", g: "term" };
  const GROUPS = { table: "Tables", column: "Columns", project: "Projects", document: "Documents", term: "Terms", domain: "Domains" };
  const RANK = ["reader", "editor", "importer", "admin"];
  const PAGES = [["Overview", "#/"], ["Tables", "#/tables"], ["Projects", "#/projects"], ["Glossary", "#/glossary"], ["Model versions", "#/models"],
                 ["Runs", "#/runs"], ["Account, tokens and alerts", "#/account"]];
  const input = h("input", { type: "text", role: "combobox", "aria-expanded": "true", "aria-controls": "palette-list", "aria-autocomplete": "list",
                             "aria-label": "Find data or a command", placeholder: "Find data, or > for commands", autocomplete: "off", spellcheck: "false" });
  const list = h("div", { id: "palette-list", role: "listbox", class: "palette-list", "aria-label": "Results" });
  const pane = h("div", { class: "palette-pane", "aria-live": "polite" });
  const body = h("div", { class: "palette-body" }, list, pane);
  const formBox = h("div", { class: "palette-form", hidden: true });
  const key = (text) => h("kbd", {}, text);
  const foot = h("div", { class: "palette-foot muted" }, h("span", {}, key("↑"), key("↓"), " move"), h("span", {}, key("↵"), " open"), h("span", {}, key("tab"), " actions"),
    h("span", {}, key(">"), " commands"), h("span", {}, key("t:"), key("c:"), key("p:"), " one kind"), h("span", {}, key("esc"), " close"));
  const dialog = h("dialog", { class: "palette", "aria-label": "Command palette" }, h("div", { class: "palette-top" }, input), body, formBox, foot);
  document.body.append(dialog);

  let items = [], selected = 0, seq = 0, me = null, ops = null, timer = null;

  const sentence = (text) => text.charAt(0).toUpperCase() + text.slice(1);
  const label = (name) => sentence(name.replace(/_/g, " "));
  const close = () => { if (dialog.open) dialog.close(); };
  const go = (hash) => { close(); if (location.hash === hash) route(); else location.hash = hash; };

  // the writes this user may run: a field that takes arbitrary JSON has no form, so its operation is left to the API
  function commands() {
    if (!me || !ops) return [];
    return ops.filter((op) => op.method === "POST" && RANK.indexOf(me.role) >= RANK.indexOf(op.role) && op.params.every((p) => p.kind !== "any"));
  }

  function parse(text) {
    if (text.startsWith(">")) return { commands: true, q: text.slice(1).trim() };
    const m = /^([tcpdg]):\s*(.*)$/i.exec(text);
    return m ? { kind: PREFIX[m[1].toLowerCase()], q: m[2].trim() } : { q: text.trim() };
  }

  // A table or column is told from its neighbours by the end of its name, so that comes first and where it is after.
  const named = (r) => {
    const parts = short(r.key).split("."), own = r.kind === "column" ? 2 : 1;
    return r.kind !== "table" && r.kind !== "column" || parts.length <= own ? {} : { text: parts.slice(-own).join("."), where: parts.slice(0, -own).join("."), full: short(r.key) };
  };
  const entryItem = (r, group) => ({ group, kind: r.kind, text: r.kind === "document" || r.kind === "term" || r.kind === "domain" ? r.title : short(r.key), ...named(r),
    mono: r.kind === "table" || r.kind === "column", note: r.retired ? "retired" : r.layer || "", run: () => go(entryHref(r.key)), detail: () => entryPane(r) });
  const commandItem = (op) => ({ group: "Commands", text: sentence(op.help.replace(/ \((admin|importer|editor)\)$/, "")), note: op.role, run: () => openForm(op),
    detail: () => pane.replaceChildren(h("p", { class: "palette-title" }, sentence(op.help)),
      h("p", { class: "muted" }, `Needs ${op.role} or above. You are ${me.name}, ${me.role}.`),
      h("p", { class: "muted" }, "Takes ", op.params.map((p, n) => [n ? ", " : "", p.name.replace(/_/g, " ")]), "."), h("p", { class: "muted mono" }, `${op.method} ${op.path}`)) });

  async function update() {
    const mine = ++seq;
    const { q, kind, commands: only } = parse(input.value);
    const words = q.toLowerCase().split(/\s+/).filter(Boolean);
    const hit = (text) => words.every((w) => text.toLowerCase().includes(w));
    const next = [];
    let problem = null;
    if (!only && (q || kind)) {
      let found = [];
      try { found = await api(`/v1/search?q=${enc(q)}&limit=12${kind ? `&kind=${kind}` : ""}`); } catch (error) { problem = error.message; }
      if (mine !== seq) return;  // a later keystroke already asked
      for (const k of [...new Set(found.map((r) => r.kind))]) next.push(...found.filter((r) => r.kind === k).map((r) => entryItem(r, GROUPS[k] || k)));
    } else if (!only) {
      let recent = [];
      try { recent = JSON.parse(localStorage.getItem(RECENT) || "[]"); } catch { /* none */ }
      next.push(...recent.map((r) => entryItem(r, "Recent")));
    }
    if (!only && !kind) next.push(...PAGES.filter(([name]) => hit(name)).map(([name, hash]) => ({ group: "Go to", text: name, run: () => go(hash),
      detail: () => pane.replaceChildren(h("p", { class: "muted" }, "Opens the page.")) })));
    if (only || (q && !kind)) next.push(...commands().filter((op) => hit(`${op.help} ${op.name}`)).slice(0, only ? 50 : 4).map(commandItem));
    items = next;
    selected = 0;
    draw(problem || (only && !me ? "Sign in to run commands: open Account, or paste an API token when a page asks." : only ? "No command matches." : "Nothing matches every word."));
  }

  function draw(empty) {
    list.replaceChildren();
    let group = null;
    items.forEach((item, n) => {
      if (item.group !== group) list.append(h("div", { class: "palette-group", role: "presentation" }, group = item.group));
      list.append(h("div", { id: `palette-o-${n}`, role: "option", class: "palette-option", "aria-selected": n === selected ? "true" : "false",
        onmousemove: () => { if (selected !== n) select(n); }, onclick: () => item.run() },
        item.kind ? h("span", { class: `kind ${item.kind}`, title: item.kind }) : h("span", { class: "palette-mark muted", "aria-hidden": "true" }, item.group === "Commands" ? "›" : "→"),
        h("span", { class: `palette-text${item.mono ? " mono" : ""}`, title: item.full }, item.text, item.where ? h("span", { class: "muted palette-where" }, ` ${item.where}`) : null), item.note ? h("span", { class: "muted palette-note" }, item.note) : null));
    });
    if (!items.length) { list.append(h("p", { class: "muted palette-empty" }, empty)); pane.replaceChildren(); input.removeAttribute("aria-activedescendant"); return; }
    select(selected, false);
  }

  function select(n, scroll = true) {
    selected = (n + items.length) % items.length;
    list.querySelectorAll("[role=option]").forEach((node, i) => node.setAttribute("aria-selected", i === selected ? "true" : "false"));
    input.setAttribute("aria-activedescendant", `palette-o-${selected}`);
    if (scroll) document.getElementById(`palette-o-${selected}`)?.scrollIntoView({ block: "nearest" });
    items[selected].detail();
  }

  // What the selected entry is, and its questions. The entry itself is read a moment after it is selected, so
  // holding ↓ through a list does not ask for every row.
  function entryPane(r) {
    const mine = selected, at = seq;
    const still = () => at === seq && mine === selected && dialog.open;
    const more = h("div", { class: "palette-more" });
    const lineage = r.kind === "table" || r.kind === "column";
    const use = lineage && commands().find((op) => op.name === "use");
    let entry = null;
    const loaded = new Promise((resolve) => {
      clearTimeout(timer);
      timer = setTimeout(() => api(`/v1/entries/${enc(r.key)}`).then((e) => { entry = e; resolve(e); }, () => resolve(null)), 150);
    });
    const answer = async (work) => {
      more.replaceChildren(h("p", { class: "muted" }, "…"));
      try { const nodes = await work(); if (still()) more.replaceChildren(...[nodes].flat(Infinity).filter(Boolean)); } catch (error) { if (still()) more.replaceChildren(failure(error)); }
    };
    const usedBy = () => answer(async () => {
      const e = await loaded;
      if (!e) return h("p", { class: "muted" }, "Could not read it.");
      return e.used_by.length ? h("ul", { class: "palette-answer" }, e.used_by.slice(0, 12).map((u) => h("li", {}, entryLink(u.project), h("span", { class: "muted" }, ` ${u.how}${u.purpose ? ` · ${u.purpose}` : ""}`),
        u.changed_since ? [" ", impactLink(u.project, u.through, changedBadge())] : null)), e.used_by.length > 12 ? h("li", { class: "muted" }, `and ${e.used_by.length - 12} more`) : null)
        : h("p", { class: "muted" }, "No project depends on this.");
    });
    const changed = () => answer(async () => {
      const d = await api(`/v1/entries/${enc(r.key)}/diff`);
      return [h("p", { class: "muted" }, d.from ? ["Since ", when(d.from.at), d.severity ? [": the worst change is ", severityBadge(d.severity)] : ": nothing changed"] : "Since it was first registered."),
        d.changes.length ? h("ul", { class: "palette-answer" }, d.changes.slice(0, 10).map((c) => h("li", {}, severityBadge(c.severity), " ", c.key === r.key ? "" : `${c.key.split(".").pop()}: `, c.change)),
          d.changes.length > 10 ? h("li", { class: "muted" }, `and ${d.changes.length - 10} more on its page`) : null) : null];
    });
    const copy = h("button", { type: "button", onclick: async () => {
      try { await navigator.clipboard.writeText(short(r.key)); copy.textContent = "Copied"; } catch { copy.textContent = "Could not copy"; }
    } }, "Copy name");
    const facts = h("p", { class: "muted palette-facts" });
    const console_ = h("span", {});
    fill(pane,
      h("div", {}, kindBadge(r.kind), r.retired ? [" ", retiredBadge()] : null),
      h("p", { class: `palette-title${lineage ? " mono" : ""}` }, lineage ? short(r.key) : r.title),
      (r.traps || []).slice(0, 3).map((t) => h("p", { class: "trap-line" }, claimBadge("trap", t.severity), " ", t.says, tenantNote(t))),
      standsNote(r) ? h("p", { class: "muted" }, standsNote(r)) : null,
      r.description ? h("p", { class: "palette-description" }, plainWords(r)) : null, facts,
      h("div", { class: "palette-actions" },
        h("a", { href: entryHref(r.key) }, "Open"), lineage ? h("a", { href: `#/lineage/${enc(r.key)}` }, "Explore lineage") : null,
        lineage ? h("button", { type: "button", onclick: usedBy }, "Used by") : null,
        r.kind !== "document" ? h("button", { type: "button", onclick: changed }, "What changed") : null, copy,
        use ? h("button", { type: "button", onclick: () => openForm(use, { keys: [short(r.key)] }) }, "Record a use…") : null, console_),
      more);
    loaded.then((e) => {
      if (!e || !still()) return;
      if (!r.description && e.description) facts.before(h("p", { class: "palette-description" }, plainWords(e)));
      const said = [e.layer, e.dtype, e.owner ? `owner ${e.owner}` : null, lineage && e.used_by.length ? `used by ${plural(e.used_by.length, "project")}` : null,
                    e.kind === "project" ? `uses ${plural(e.uses.length, "entry", "entries")}` : null].filter(Boolean);
      facts.replaceChildren(said.join(" · "), said.length ? " · " : "", "revised ", when(e.at));
      const url = e.system === "bigquery" && e.kind === "table" ? gcp.table(e.key) : null;
      if (url) console_.replaceChildren(consoleLink(url, "BigQuery"));
    });
  }

  // A command's form: one control for each field the operation takes, sent as the API takes it.
  function openForm(op, given = {}) {
    const here = /^#\/entry\/(.+)$/.exec(location.hash.split("?")[0]);
    const current = here ? decodeURIComponent(here[1]) : "";
    const guess = (p) => {
      if (given[p.name] !== undefined) return given[p.name];
      if (!current) return p.default;
      if (p.name === "key" && kindOf(current) !== "project") return short(current);
      if ((p.name === "name" || p.name === "project") && kindOf(current) === "project" && /project|alerts/.test(op.path)) return short(current);
      return p.default;
    };
    const controls = op.params.map((p) => {
      const value = guess(p);
      let control;
      if (p.choices) control = h("select", {}, p.required ? null : h("option", { value: "" }, "—"), p.choices.map((c) => h("option", { value: c, selected: c === value }, c)));
      else if (p.kind === "bool") control = h("select", {}, h("option", { value: "" }, "—"), h("option", { value: "true", selected: value === true }, "yes"), h("option", { value: "false" }, "no"));
      else if (p.kind === "list") { control = h("textarea", { rows: 2, placeholder: "One on each line" }); control.value = [value || []].flat().join("\n"); }
      else { control = h("input", { type: p.kind === "int" ? "number" : "text", autocomplete: "off" }); control.value = value ?? ""; }
      if (p.required) control.required = true;
      return { p, control, row: h("label", { class: "field" }, h("span", {}, label(p.name), p.required ? "" : h("span", { class: "muted" }, " (optional)")), control,
        p.help ? h("small", { class: "muted" }, sentence(p.help)) : null) };
    });
    const said = h("div", { role: "alert" });
    const send = h("button", { type: "submit", class: "primary" }, `Run as ${me.name}`);
    const back = () => { formBox.hidden = true; formBox.replaceChildren(); body.hidden = false; foot.hidden = false; input.disabled = false; input.focus(); };
    const form = h("form", { onsubmit: async (event) => {
      event.preventDefault();
      let path = op.path;
      const sent = {};
      for (const { p, control } of controls) {
        const raw = control.value.trim();
        const value = p.kind === "list" ? raw.split(/[\n,]/).map((x) => x.trim()).filter(Boolean) : p.kind === "int" && raw ? Number(raw) : p.kind === "bool" && raw ? raw === "true" : raw;
        if (p.in === "path") path = path.replace(`{${p.name}}`, enc(value));
        else if (raw) sent[p.name] = value;
      }
      send.disabled = true;
      try {
        const result = await api(path, { method: "POST", body: sent });
        formBox.replaceChildren(h("p", { class: "palette-title" }, "Done: ", op.help), h("pre", { class: "palette-result" }, JSON.stringify(result, null, 2)),
          h("div", { class: "palette-actions" }, result?.key ? h("a", { href: entryHref(result.key) }, "Open it") : null, h("button", { type: "button", onclick: back }, "Another command"),
            h("button", { type: "button", onclick: close }, "Close")));
        formBox.querySelector("a, button").focus();
        route();  // the page behind may show what just changed
      } catch (error) {
        said.replaceChildren(h("div", { class: "error" }, h("strong", {}, "Not done. "), error.message));
        said.scrollIntoView({ block: "nearest" });
        send.disabled = false;
      }
    } }, h("p", { class: "palette-title" }, sentence(op.help)), controls.map((c) => c.row), said,
      h("div", { class: "palette-actions" }, send, h("button", { type: "button", onclick: back }, "Back")));
    body.hidden = true; foot.hidden = true; input.disabled = true;
    formBox.replaceChildren(form);
    formBox.hidden = false;
    (controls.find((c) => !c.control.value) || controls[0])?.control.focus();
    formBox.back = back;
  }

  input.addEventListener("input", update);
  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") { event.preventDefault(); if (items.length) select(selected + (event.key === "ArrowDown" ? 1 : -1)); }
    else if (event.key === "Enter" && items[selected]) { event.preventDefault(); items[selected].run(); }
  });
  dialog.addEventListener("cancel", (event) => { if (!formBox.hidden) { event.preventDefault(); formBox.back(); } });  // esc leaves a form before it leaves the palette
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) close();  // the backdrop
    else if (event.target.closest("a[href^='#']")) close();
  });

  async function open(text = "") {
    if (dialog.open) return;
    if (!formBox.hidden) formBox.back();
    input.value = text;
    dialog.showModal();
    input.focus();
    update();
    try { me = (await api("/v1/me")).user; } catch { me = null; }
    if (me && !ops) ops = await api("/v1/operations").catch(() => null);
    if (dialog.open && formBox.hidden) update();
  }

  document.addEventListener("keydown", (event) => {
    const typing = event.target instanceof HTMLElement && (event.target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName));
    if ((event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "k") { event.preventDefault(); if (dialog.open) close(); else open(); }
    else if (event.key === "/" && !typing && !event.metaKey && !event.ctrlKey && !dialog.open) { event.preventDefault(); open(); }
  });
  return { open };
})();

// ---- routing --------------------------------------------------------------------------------------------------
const SITE = document.title;

let navigation;
async function route() {
  navigation?.abort();
  document.body.classList.remove("loading");
  navigation = new AbortController();
  const { signal } = navigation;
  const render = (...nodes) => { if (!signal.aborted) renderPage(...nodes); };
  const view = { render, api: (path, options = {}) => api(path, options.method === "POST" ? options : { ...options, signal }) };
  const menu = document.getElementById("menu");
  menu.setAttribute("aria-expanded", "false");
  document.querySelector(".top nav").classList.remove("open");
  const [path, query] = (location.hash.slice(1) || "/").split("?");
  const params = new URLSearchParams(query || "");
  let parts;
  try {
    parts = path.split("/").filter(Boolean).map(decodeURIComponent);
  } catch {
    main.removeAttribute("aria-busy");
    render(failure(new Error("The page address is malformed.")));
    return;
  }
  const pages = {
    "": () => overviewPage(view),
    search: () => searchPage(view, params),
    entry: () => entryPage(view, parts[1], params),
    lineage: () => explorerPage(view, parts[1], params),
    model: () => modelPage(view, parts[1], parts[2]),
    dataset: () => datasetPage(view, parts.slice(1).join("/")),
    models: () => modelsPage(view),
    tables: () => tablesPage(view, params),
    projects: () => projectsPage(view),
    glossary: () => glossaryPage(view),
    runs: () => runsPage(view, params),
    account: () => accountPage(view),
  };
  const section = { "": "#/", models: "#/models", model: "#/models", tables: "#/tables", projects: "#/projects", glossary: "#/glossary", runs: "#/runs" }[parts[0] || ""];
  for (const link of document.querySelectorAll(".top nav a")) {
    if (link.getAttribute("href") === section) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  const page = Object.hasOwn(pages, parts[0] || "") ? pages[parts[0] || ""] : null;
  const box = document.getElementById("q");
  if (parts[0] !== "search" && document.activeElement !== box) box.value = "";  // what an earlier page searched for is not this page's
  main.setAttribute("aria-busy", "true");
  const slow = setTimeout(() => { if (!signal.aborted) document.body.classList.add("loading"); }, 150);  // only a page that takes a moment says it is loading
  try {
    if (!page) throw Object.assign(new Error(`There is no page at ${path}`), { status: 404 });
    await page();
  } catch (error) {
    render(failure(error));
  } finally {
    clearTimeout(slow);
    if (!signal.aborted) {
      document.body.classList.remove("loading");
      main.removeAttribute("aria-busy");
      const heading = main.querySelector("h1");
      document.title = heading ? `${heading.textContent} · ${SITE}` : SITE;
    }
  }
}

document.getElementById("menu").addEventListener("click", (event) => {
  const open = document.querySelector(".top nav").classList.toggle("open");
  event.currentTarget.setAttribute("aria-expanded", String(open));
});
document.getElementById("search").addEventListener("submit", (event) => {
  event.preventDefault();
  const params = new URLSearchParams(location.hash.startsWith("#/search?") ? location.hash.split("?")[1] : "");
  params.set("q", document.getElementById("q").value.trim());
  location.hash = `#/search?${params}`;
});
{
  const opener = document.getElementById("palette-open");
  opener.textContent = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘K" : "Ctrl K";
  opener.setAttribute("aria-label", `${opener.textContent} Open the command palette`);
  opener.addEventListener("click", () => palette.open());
}
window.addEventListener("hashchange", route);
showAccount();
route();
