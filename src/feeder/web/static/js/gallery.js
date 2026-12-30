// Captures gallery: full-screen overlay with a thumbnail grid and a photo viewer.

const API_URL = "/api/captures";
const PAGE = 30;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(label, onClick, className = "btn") {
  const b = el("button", className, label);
  b.type = "button";
  b.addEventListener("click", onClick);
  return b;
}

function pad(n) {
  return String(n).padStart(2, "0");
}

function clock(iso) {
  const d = new Date(iso);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function dayLabel(iso) {
  const d = new Date(iso);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function formatSize(bytes) {
  const mb = bytes / (1024 * 1024);
  return mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${Math.round(mb)} MB`;
}

const FILTERS = [
  ["all", "All"],
  ["animals", "Animals"],
  ["birds", "Birds"],
  ["unlabeled", "Unlabeled"],
  ["species", "Species"],
  ["best", "★ Best"],
];

const ANIMALS = new Set([
  "bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe",
]);

const RECENT_KEY = "feeder.recentSpecies";
const MAX_RECENT = 5;
const ROW_COLORS = ["#3fb950", "#58a6ff", "#d29922", "#db61a2", "#a371f7", "#39c5cf"];
const ADVANCE_MS = 400;

const MAX_RESULTS = 30;

// Case- and diacritics-insensitive form; per character so lengths stay aligned for highlighting.
function norm(text) {
  return Array.from(text, (c) => c.toLowerCase().normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "").replace(/\u0142/g, "l")).join("");
}

function speciesText(sp) {
  return sp.latin ? `${sp.name} (${sp.latin})` : sp.name;
}

// Matching species for a query, best first; empty query: common ones, then the two catch-alls.
function searchSpecies(list, query) {
  const q = norm(query.trim());
  if (!q) {
    const common = list.filter((sp) => sp.common && sp.id !== "other_bird" && sp.id !== "not_a_bird");
    const tail = ["other_bird", "not_a_bird"].map((id) => list.find((sp) => sp.id === id)).filter(Boolean);
    return { items: common, tail };
  }
  const hits = [];
  list.forEach((sp, idx) => {
    const name = norm(sp.name);
    const latin = norm(sp.latin || "");
    let rank;
    if (name.startsWith(q)) rank = 0;
    else if (name.split(/[\s-]+/).some((w) => w.startsWith(q))) rank = 1;
    else if (latin.startsWith(q)) rank = 2;
    else if (name.includes(q) || latin.includes(q)) rank = 3;
    else return;
    hits.push({ sp, rank, idx });
  });
  hits.sort((a, b) => a.rank - b.rank
    || (b.sp.common ? 1 : 0) - (a.sp.common ? 1 : 0) || a.idx - b.idx);
  return { items: hits.slice(0, MAX_RESULTS).map((h) => h.sp), tail: [] };
}

// Appends text to node with the first match of the query in bold (text nodes only).
function appendHighlighted(node, text, query) {
  const q = norm(query.trim());
  const n = norm(text);
  const at = q && n.length === text.length ? n.indexOf(q) : -1;
  if (at < 0) {
    node.append(document.createTextNode(text));
    return;
  }
  node.append(
    document.createTextNode(text.slice(0, at)),
    el("b", "", text.slice(at, at + q.length)),
    document.createTextNode(text.slice(at + q.length)),
  );
}

function plural(n, word) {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

function labelClass(label) {
  if (label === "bird") return "det-bird";
  return ANIMALS.has(label) ? "det-animal" : "det-other";
}

function best(detections) {
  let top = null;
  for (const d of detections || []) if (!top || d.score > top.score) top = d;
  return top;
}

function sameBox(a, b) {
  if (!a || !b || a.length !== 4 || b.length !== 4) return false;
  return a.every((v, i) => Math.abs(v - b[i]) < 0.02);
}

// One row per "bird" detection (detection order) plus rows for labels matching no detection.
function buildRows(item) {
  const labels = (item.labels || []).slice();
  const rows = [];
  for (const d of item.detections || []) {
    if (d.label !== "bird") continue;
    const at = labels.findIndex((l) => sameBox(l.box, d.box));
    const species = at >= 0 ? labels.splice(at, 1)[0].species : "";
    rows.push({ box: d.box, score: d.score, species });
  }
  for (const l of labels) rows.push({ box: l.box, score: null, species: l.species });
  return rows;
}

function rowsDone(rows) {
  return rows.length > 0 && rows.every((r) => r.species);
}

function loadRecent() {
  try {
    const list = JSON.parse(localStorage.getItem(RECENT_KEY) || "[]");
    return Array.isArray(list) ? list.filter((x) => typeof x === "string") : [];
  } catch (err) {
    return [];
  }
}

function saveRecent(list) {
  try {
    localStorage.setItem(RECENT_KEY, JSON.stringify(list));
  } catch (err) {
    // storage unavailable (private mode): quick picks just are not remembered
  }
}

// Zoom on a bird: the box plus half its width/height of margin on every side, shifted (not
// shrunk) to stay inside the photo.
const ZOOM_MARGIN = 0.5;
const MIN_ZOOM = 0.05; // smallest crop side, as a fraction of the photo

function zoomCrop(box) {
  const span = (a, b) => {
    const size = Math.min(1, Math.max(MIN_ZOOM, (b - a) * (1 + 2 * ZOOM_MARGIN)));
    const lo = Math.min(Math.max((a + b) / 2 - size / 2, 0), 1 - size);
    return [lo, lo + size];
  };
  const [x0, x1] = span(box[0], box[2]);
  const [y0, y1] = span(box[1], box[3]);
  return [x0, y0, x1, y1];
}

// Photo inside an exactly-sized box (aspect ratio of the capture, or of crop) plus overlay marks.
// mark: { box, cls, tag, num, color, active }
// crop: [x0, y0, x1, y1] (0..1): only that part of the photo, scaled up to fill the frame.
function photoFrame(item, src, className, marks, crop = null) {
  const frame = el("span", `gallery-frame ${className}${crop ? " cropped" : ""}`);
  const [cx0, cy0, cx1, cy1] = crop || [0, 0, 1, 1];
  const cw = cx1 - cx0;
  const ch = cy1 - cy0;
  const ratio = ((item.width || 16) * cw) / ((item.height || 9) * ch);
  frame.style.aspectRatio = String(ratio);
  frame.style.setProperty("--ar", String(ratio));
  const canvas = el("span", "gallery-canvas");
  canvas.style.left = `${(-cx0 / cw) * 100}%`;
  canvas.style.top = `${(-cy0 / ch) * 100}%`;
  canvas.style.width = `${100 / cw}%`;
  canvas.style.height = `${100 / ch}%`;
  const img = el("img", "gallery-img");
  img.src = src;
  canvas.append(img);
  frame.append(canvas);
  for (const m of marks) {
    const [x0, y0, x1, y1] = m.box;
    const box = el("span", `gallery-box ${m.cls}${m.active ? " active" : ""}`);
    box.style.left = `${x0 * 100}%`;
    box.style.top = `${y0 * 100}%`;
    box.style.width = `${(x1 - x0) * 100}%`;
    box.style.height = `${(y1 - y0) * 100}%`;
    if (m.color) box.style.setProperty("--c", m.color);
    if (m.num) box.append(el("span", "gallery-num", String(m.num)));
    if (m.tag) box.append(el("span", "gallery-tag", m.tag));
    canvas.append(box);
  }
  return { frame, img };
}

export class Gallery {
  constructor() {
    this.root = null;
    this._items = [];
    this._cells = new Map();
    this._viewing = -1;
    this._lastDay = null;
    this._loading = false;
    this._done = false;
    this._paused = false;
    this._filter = "all";
    this._speciesSel = ""; // species tab: the species whose photos are shown
    this._species = [];
    this._speciesById = new Map();
    this._labelStats = null;
    this._statsData = null;
    this._rows = [];
    this._labelMode = false;
    this._hideBoxes = false; // viewer: boxes off to see the bird; kept until the viewer closes
    this._zoom = null; // viewer: zoom on the active bird; null = default (on while labelling)
    this._active = 0; // viewer: index of the bird row being labelled
    this._rowEls = [];
    this._advanceTimer = 0;
    this._saveChain = Promise.resolve();
    this._favChain = Promise.resolve();
    this._wasDone = false; // viewer: every bird of the photo had a species when it was opened
    this._closePicker = null;
    this._recent = loadRecent();
    this._onKey = (e) => this._keydown(e);
  }

  open({ filter = "all" } = {}) {
    if (!this.root) this._build();
    this._loadSpecies();
    this._refreshLabelStats();
    if (!this.root.hidden) {
      this._setFilter(filter);
      return;
    }
    this._filter = filter;
    this._syncFilter();
    this.root.hidden = false;
    document.body.classList.add("gallery-open");
    document.addEventListener("keydown", this._onKey);
    this._reload();
    this.closeBtn.focus();
  }

  close() {
    if (!this.root || this.root.hidden) return;
    this._labelMode = false;
    this._closeViewer();
    this.root.hidden = true;
    document.body.classList.remove("gallery-open");
    document.removeEventListener("keydown", this._onKey);
  }

  _build() {
    this.root = el("div", "gallery");
    this.root.hidden = true;
    this.root.setAttribute("role", "dialog");
    this.root.setAttribute("aria-label", "Captures");

    const header = el("div", "gallery-header");
    this.title = el("h2", "gallery-title", "Captures");
    header.append(this.title);
    this.tabs = el("div", "gallery-tabs");
    this.tabBtns = new Map();
    for (const [key, label] of FILTERS) {
      const tab = button(label, () => {
        this._labelMode = false;
        this._setFilter(key);
      }, "btn gallery-tab");
      this.tabBtns.set(key, tab);
      this.tabs.append(tab);
    }
    this.stats = el("span", "gallery-stats muted");
    this.detNote = el("span", "gallery-note muted");
    this.detNote.hidden = true;
    this.labelBtn = button("Label birds", () => this._startLabeling());
    this.exportBtn = button("Export", () => this._export());
    this.pauseBtn = button("Pause", () => this._togglePause());
    this.pauseBtn.disabled = true;
    this.closeBtn = button("Close", () => this.close());
    header.append(
      this.tabs, this.stats, this.labelBtn, this.exportBtn, this.pauseBtn, this.closeBtn, this.detNote,
    );

    this.msg = el("div", "gallery-msg lvl-error");
    this.msg.hidden = true;
    this.info = el("div", "gallery-info");
    this.info.hidden = true;
    this.grid = el("div", "gallery-grid");
    this.empty = el("div", "gallery-empty muted", "No captures yet");
    this.empty.hidden = true;
    this.moreBtn = button("Load more", () => this._loadMore());
    this.moreBtn.hidden = true;
    this._buildSpeciesView();
    const body = el("div", "gallery-body");
    body.append(this.msg, this.info, this.speciesView, this.grid, this.empty, this.moreBtn);

    this._buildViewer();
    this.root.append(header, body, this.viewer);
    document.body.append(this.root);
  }

  // Species tab: photo count per labelled species (list with bars), then a species picker whose
  // photos fill the grid below.
  _buildSpeciesView() {
    this.speciesView = el("section", "gallery-sp");
    this.speciesView.hidden = true;
    this.speciesSummary = el("div", "gallery-sp-summary muted");
    this.speciesChart = el("div", "gallery-sp-chart");
    this.speciesChart.setAttribute("role", "list");
    this.speciesChart.setAttribute("aria-label", "Photos per species");
    const pick = el("label", "gallery-sp-pick");
    pick.append(el("span", "", "Species"));
    this.speciesSelect = el("select", "gallery-sp-select");
    this.speciesSelect.addEventListener("change", () => this._selectSpecies(this.speciesSelect.value));
    pick.append(this.speciesSelect);
    this.speciesView.append(this.speciesSummary, this.speciesChart, pick);
  }

  _speciesCounts() {
    const st = this._labelStats;
    if (!st) return null;
    const photos = st.photos_per_species || st.per_species || {};
    const birds = st.per_species || {};
    return Object.entries(photos)
      .map(([id, n]) => ({ id, photos: n, birds: birds[id] || n }))
      .sort((a, b) => b.photos - a.photos || this._speciesName(a.id).localeCompare(this._speciesName(b.id)));
  }

  _renderSpeciesView() {
    if (!this.speciesView || this._filter !== "species") return;
    const rows = this._speciesCounts();
    this.speciesChart.textContent = "";
    this.speciesSelect.textContent = "";
    if (rows === null) {
      this.speciesSummary.textContent = "loading";
      return;
    }
    const total = this._labelStats.labeled_captures || 0;
    this.speciesSummary.textContent = rows.length
      ? `${rows.length} species | ${plural(total, "labeled photo")}`
      : "no labeled birds yet, use <Label birds> to tag species on photos";
    const max = rows.reduce((m, r) => Math.max(m, r.photos), 0) || 1;
    for (const r of rows) {
      const sp = this._speciesById.get(r.id);
      const item = button("", () => this._selectSpecies(r.id), "gallery-sp-row");
      item.setAttribute("role", "listitem");
      item.setAttribute("aria-pressed", String(r.id === this._speciesSel));
      item.classList.toggle("active", r.id === this._speciesSel);
      item.title = `${this._speciesDisplay(r.id)} | ${plural(r.photos, "photo")}`
        + (r.birds !== r.photos ? ` | ${plural(r.birds, "bird")}` : "");
      const name = el("span", "gallery-sp-name", sp ? sp.name : r.id);
      if (sp && sp.latin) name.append(el("span", "gallery-latin muted", ` (${sp.latin})`));
      const track = el("span", "gallery-sp-track");
      const bar = el("span", "gallery-sp-bar");
      bar.style.width = `${(r.photos / max) * 100}%`;
      track.append(bar);
      item.append(name, track, el("span", "gallery-sp-count", String(r.photos)));
      this.speciesChart.append(item);
    }
    const none = el("option", "", rows.length ? "<select species>" : "<no species yet>");
    none.value = "";
    this.speciesSelect.append(none);
    const ids = new Set(rows.map((r) => r.id));
    if (this._speciesSel && !ids.has(this._speciesSel)) {
      rows.push({ id: this._speciesSel, photos: 0 }); // labels removed meanwhile: keep it selectable
    }
    for (const r of rows) {
      const o = el("option", "", `${this._speciesName(r.id)} (${r.photos})`);
      o.value = r.id;
      this.speciesSelect.append(o);
    }
    this.speciesSelect.value = this._speciesSel;
    this.speciesSelect.disabled = rows.length === 0;
  }

  _selectSpecies(id) {
    if (id === this._speciesSel) return;
    this._speciesSel = id;
    this._closeViewer();
    this._syncFilter();
    this._renderSpeciesView();
    this._reload();
  }

  _buildViewer() {
    this.viewer = el("div", "gallery-viewer");
    this.viewer.hidden = true;
    const bar = el("div", "gallery-viewer-bar");
    this.prevBtn = button("Prev", () => this._step(-1));
    this.nextBtn = button("Next", () => this._step(1));
    this.caption = el("span", "gallery-caption");
    this.progress = el("span", "gallery-progress");
    this.favMsg = el("span", "gallery-fav-msg lvl-error");
    this.skipBtn = button("Skip", () => this._advance());
    this.boxesBtn = button("Hide boxes", () => this._toggleBoxes());
    this.boxesBtn.title = "Show or hide the boxes (B, or tap the photo)";
    this.zoomBtn = button("Zoom", () => this._toggleZoom());
    this.zoomBtn.title = "Zoom in on the bird being labelled, or show the whole photo (Z)";
    this.download = el("a", "btn", "Download");
    const back = button("Back", () => this._closeViewer());
    bar.append(
      back, this.prevBtn, this.nextBtn, this.skipBtn, this.zoomBtn, this.boxesBtn, this.caption, this.progress,
      this.favMsg, this.download,
    );
    this.stage = el("div", "gallery-stage");
    this.stage.addEventListener("click", (e) => {
      if (!this.boxesBtn.hidden && e.target.closest(".gallery-photo")) this._toggleBoxes();
    });
    this.panel = el("div", "gallery-panel");
    this.viewer.append(bar, this.stage, this.panel);
  }

  _setFilter(filter) {
    if (filter === this._filter) return;
    this._closeViewer();
    this._filter = filter;
    this._syncFilter();
    this._reload();
  }

  _syncFilter() {
    for (const [key, tab] of this.tabBtns) {
      tab.classList.toggle("active", key === this._filter);
      tab.setAttribute("aria-pressed", String(key === this._filter));
    }
    const names = { birds: "Birds", animals: "Animals", unlabeled: "Unlabeled" };
    const titles = { birds: "Birds", species: "Species", best: "Best" };
    this.title.textContent = titles[this._filter] || "Captures";
    this.root.setAttribute("aria-label", this.title.textContent);
    if (this._filter === "species") {
      this.empty.textContent = this._speciesSel
        ? `no photos of <${this._speciesName(this._speciesSel)}>`
        : "select a species to list its photos";
    } else if (this._filter === "best") {
      this.empty.textContent = "No favourites yet: open a photo and tap ☆ in its top left corner";
    } else {
      this.empty.textContent = this._filter === "unlabeled"
        ? "No birds to label"
        : names[this._filter] ? `No ${names[this._filter].toLowerCase()} yet` : "No captures yet";
    }
    this.speciesView.hidden = this._filter !== "species";
    this._renderSpeciesView();
  }

  // ---- species and labels ----

  async _loadSpecies() {
    if (this._species.length) return;
    try {
      const resp = await fetch("/api/species");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      this._species = data.species || [];
      this._speciesById = new Map(this._species.map((sp) => [sp.id, sp]));
      if (this._viewing >= 0) this._renderPanel();
      this._refreshTiles();
      this._syncFilter();
    } catch (err) {
      this._showError(`Could not load species list: ${err && err.message ? err.message : err}`);
    }
  }

  async _refreshLabelStats() {
    try {
      const resp = await fetch("/api/labels");
      if (!resp.ok) return;
      this._labelStats = await resp.json();
      this._paintStats();
      this._paintProgress();
      this._renderSpeciesView();
    } catch (err) {
      // the stats line simply stays without the label part
    }
  }

  _speciesName(id) {
    const sp = this._speciesById.get(id);
    return sp ? sp.name : id;
  }

  _remember(id) {
    if (!id) return;
    this._recent = [id, ...this._recent.filter((x) => x !== id)].slice(0, MAX_RECENT);
    saveRecent(this._recent);
  }

  _quickPicks() {
    return this._recent.filter((id) => this._speciesById.has(id)).slice(0, MAX_RECENT);
  }

  // ---- data ----

  async _fetch(before) {
    let url = `${API_URL}?limit=${PAGE}&filter=${encodeURIComponent(this._filter)}`;
    if (this._filter === "species") url += `&species=${encodeURIComponent(this._speciesSel)}`;
    if (before !== undefined) url += `&before=${before}`;
    const resp = await fetch(url);
    if (resp.status === 503) throw new Error("Captures are disabled in the configuration");
    if (!resp.ok) throw new Error(`Could not load captures (HTTP ${resp.status})`);
    return resp.json();
  }

  _showError(text) {
    this.msg.textContent = text;
    this.msg.hidden = !text;
  }

  _showInfo(text) {
    this.info.textContent = text;
    this.info.hidden = !text;
  }

  _renderStats(data) {
    this._statsData = data;
    this._paintStats();
    const det = data.detector;
    const off = det && det.ready === false;
    this.detNote.hidden = !off;
    if (off) this.detNote.textContent = `detector off: ${det.error || "disabled"}`;
    this._setPaused(data.paused);
  }

  _paintStats() {
    const data = this._statsData;
    if (!data) return;
    const s = data.stats;
    let text = `${s.count} photos | ${s.today} today | ${formatSize(s.bytes)} / ${formatSize(s.max_bytes)}`;
    const birds = s.labels && s.labels.bird;
    if (birds) text += ` | ${birds} with birds`;
    if (this._labelStats) {
      text += ` | ${this._labelStats.labeled_captures} labeled | ${this._labelStats.unlabeled_birds} to label`;
    }
    if (s.favorites > 0) text += ` | ${s.favorites} best`;
    if (s.pending > 0) text += ` | tagging ${s.pending}`;
    this.stats.textContent = text;
  }

  _setPaused(paused) {
    this._paused = !!paused;
    this.pauseBtn.textContent = this._paused ? "Resume" : "Pause";
    this.pauseBtn.disabled = false;
  }

  async _reload() {
    this._reloadSeq = (this._reloadSeq || 0) + 1;
    this._items = [];
    this._cells = new Map();
    this._lastDay = null;
    this._done = false;
    this.grid.textContent = "";
    this.moreBtn.hidden = true;
    this.empty.hidden = true;
    this._showError("");
    this._showInfo("");
    this._loading = false;
    await this._loadMore();
  }

  async _loadMore() {
    if (this._loading || this._done) return;
    if (this._filter === "species" && !this._speciesSel) {
      this._done = true; // nothing to show until a species is chosen
      this.empty.hidden = !this.msg.hidden;
      return;
    }
    this._loading = true;
    this.moreBtn.disabled = true;
    const seq = this._reloadSeq;
    try {
      const last = this._items[this._items.length - 1];
      const data = await this._fetch(last ? last.id : undefined);
      if (seq !== this._reloadSeq) return; // filter changed meanwhile
      this._showError("");
      this._renderStats(data);
      this._append(data.captures);
      this._done = data.captures.length < PAGE;
    } catch (err) {
      this._showError(err && err.message ? err.message : String(err));
    } finally {
      if (seq === this._reloadSeq) {
        this._loading = false;
        this.moreBtn.disabled = false;
        this.moreBtn.hidden = this._done || this._items.length === 0;
        this.empty.hidden = this._items.length > 0 || !this.msg.hidden || !this.info.hidden;
      }
    }
  }

  // The mark shown on a tile: the label matching the best detection, else the first label,
  // else the best detection itself.
  _tileMark(item) {
    const top = best(item.detections);
    const labels = item.labels || [];
    if (labels.length) {
      const chosen = this._filter === "species" && labels.find((l) => l.species === this._speciesSel);
      const match = top && labels.find((l) => sameBox(l.box, top.box));
      const lab = chosen || match || labels[0];
      return { box: lab.box, cls: "det-bird", tag: this._speciesName(lab.species) };
    }
    if (!top) return null;
    return {
      box: top.box, cls: labelClass(top.label), tag: `${top.label} ${Math.round(top.score * 100)}%`,
    };
  }

  _fillCell(cell, item) {
    cell.textContent = "";
    const mark = this._tileMark(item);
    const { frame, img } = photoFrame(item, item.thumb_url, "gallery-thumb", mark ? [mark] : []);
    img.loading = "lazy";
    img.decoding = "async";
    img.alt = `Capture at ${clock(item.time)}`;
    cell.append(frame, el("span", "gallery-time", clock(item.time)));
    if (!item.analyzed) cell.append(el("span", "gallery-pending", "pending"));
    if ((item.labels || []).length) cell.append(el("span", "gallery-check", "labeled"));
    if (item.favorite) {
      const star = el("span", "gallery-fav-mark", "★");
      star.title = "in Best";
      cell.append(star);
    }
  }

  _refreshTiles() {
    for (const item of this._items) {
      const cell = this._cells.get(item.id);
      if (cell) this._fillCell(cell, item);
    }
  }

  _append(captures) {
    for (const item of captures) {
      const day = dayLabel(item.time);
      if (day !== this._lastDay) {
        this._lastDay = day;
        this.grid.append(el("h3", "gallery-day", day));
      }
      const index = this._items.length;
      this._items.push(item);
      const cell = el("button", "gallery-cell");
      cell.type = "button";
      this._fillCell(cell, item);
      this._cells.set(item.id, cell);
      cell.addEventListener("click", () => this._view(index));
      this.grid.append(cell);
    }
  }

  async _togglePause() {
    this.pauseBtn.disabled = true;
    try {
      const resp = await fetch(`${API_URL}/${this._paused ? "resume" : "pause"}`, {
        method: "POST",
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      this._setPaused((await resp.json()).paused);
      this._showError("");
    } catch (err) {
      this._showError(`Could not change capture state: ${err && err.message ? err.message : err}`);
      this.pauseBtn.disabled = false;
    }
  }

  // ---- labelling mode and export ----

  async _startLabeling() {
    this._labelMode = true;
    this._closeViewer();
    this._filter = "unlabeled";
    this._syncFilter();
    await this._reload();
    if (!this._labelMode) return;
    if (this._items.length) this._view(0);
    else if (this.msg.hidden) this._showInfo("All birds are labelled");
  }

  async _export() {
    this._showError("");
    try {
      const resp = await fetch("/api/labels");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      this._labelStats = data;
      this._paintStats();
      if (!(data.labeled_captures > 0)) {
        this._showInfo("No labels yet");
        return;
      }
    } catch (err) {
      this._showError(`Could not export: ${err && err.message ? err.message : err}`);
      return;
    }
    this._showInfo("");
    const link = el("a");
    link.href = "/api/dataset.zip";
    link.download = "feeder-dataset.zip";
    document.body.append(link);
    link.click();
    link.remove();
  }

  // ---- viewer ----

  _viewMarks(item) {
    const marks = [];
    for (const d of item.detections || []) {
      if (d.label === "bird") continue;
      marks.push({
        box: d.box, cls: labelClass(d.label), tag: `${d.label} ${Math.round(d.score * 100)}%`,
      });
    }
    this._rows.forEach((row, i) => {
      marks.push({
        box: row.box,
        cls: "det-bird",
        active: this._rows.length > 1 && i === this._active,
        num: i + 1,
        color: ROW_COLORS[i % ROW_COLORS.length],
        tag: row.species
          ? this._speciesName(row.species)
          : `bird${row.score === null ? "" : ` ${Math.round(row.score * 100)}%`}`,
      });
    });
    return marks;
  }

  _renderPhoto() {
    const item = this._items[this._viewing];
    if (!item) return;
    const marks = this._viewMarks(item);
    const row = this._zoomOn() ? this._rows[this._active] : null;
    const crop = row ? zoomCrop(row.box) : null;
    this.stage.textContent = "";
    const { frame } = photoFrame(item, item.url, "gallery-photo", marks, crop);
    this.favBtn = el("button", "gallery-fav");
    this.favBtn.type = "button";
    this.favBtn.addEventListener("click", (e) => {
      e.stopPropagation(); // not a tap on the photo (that toggles the boxes)
      this._toggleFavorite();
    });
    frame.append(this.favBtn);
    this._paintFavorite(item);
    this.stage.append(frame);
    this.zoomBtn.hidden = this._rows.length === 0;
    this.zoomBtn.textContent = crop ? "Whole photo" : "Zoom";
    this.zoomBtn.setAttribute("aria-pressed", String(!!crop));
    this.boxesBtn.hidden = marks.length === 0;
    this.stage.classList.toggle("has-boxes", marks.length > 0);
    this._paintBoxes();
  }

  _paintFavorite(item) {
    if (!this.favBtn) return;
    const on = !!item.favorite;
    this.favBtn.textContent = on ? "★" : "☆";
    this.favBtn.classList.toggle("on", on);
    this.favBtn.setAttribute("aria-pressed", String(on));
    this.favBtn.title = on ? "Remove from Best (F)" : "Add to Best (F)";
    this.favBtn.setAttribute("aria-label", this.favBtn.title);
  }

  // Star in the photo's top left corner: adds it to / removes it from the Best tab.
  _toggleFavorite() {
    const item = this._items[this._viewing];
    if (!item) return;
    const want = !item.favorite;
    const was = !!item.favorite;
    item.favorite = want; // at once; put back if saving fails
    this._paintFavorite(item);
    this.favMsg.textContent = "";
    const cell = this._cells.get(item.id);
    if (cell) this._fillCell(cell, item);
    this._favChain = this._favChain.then(async () => {
      try {
        const resp = await fetch(`${API_URL}/${item.id}/favorite`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ favorite: want }),
        });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const updated = await resp.json();
        item.favorite = !!updated.favorite;
        if (this._statsData && was !== item.favorite) {
          const s = this._statsData.stats;
          s.favorites = Math.max(0, (s.favorites || 0) + (item.favorite ? 1 : -1));
          this._paintStats();
        }
      } catch (err) {
        item.favorite = was;
        if (this._items[this._viewing] === item) {
          this.favMsg.textContent = `Best not saved: ${err && err.message ? err.message : err}`;
        }
      }
      if (this._items[this._viewing] === item) this._paintFavorite(item);
      const c = this._cells.get(item.id);
      if (c) this._fillCell(c, item);
    });
  }

  _zoomOn() {
    if (!this._rows.length) return false;
    return this._zoom === null ? this._labelMode : this._zoom;
  }

  _toggleZoom() {
    this._zoom = !this._zoomOn();
    this._renderPhoto();
  }

  // Makes bird row i the one being labelled (zoom, highlighted box and row).
  _select(i) {
    if (i === this._active || !this._rows[i]) return;
    this._active = i;
    this._paintActive();
    this._renderPhoto();
  }

  _paintActive() {
    const many = this._rows.length > 1;
    this._rowEls.forEach((wrap, i) => wrap.classList.toggle("active", many && i === this._active));
  }

  // Next bird without a species after row i (wrapping), or i when every bird has one.
  _nextUnlabeled(i) {
    const n = this._rows.length;
    for (let k = 1; k < n; k++) {
      const j = (i + k) % n;
      if (!this._rows[j].species) return j;
    }
    return i;
  }

  _toggleBoxes() {
    this._hideBoxes = !this._hideBoxes;
    this._paintBoxes();
  }

  _paintBoxes() {
    this.stage.classList.toggle("no-boxes", this._hideBoxes);
    this.boxesBtn.textContent = this._hideBoxes ? "Show boxes" : "Hide boxes";
    this.boxesBtn.setAttribute("aria-pressed", String(this._hideBoxes));
  }

  _renderPanel() {
    if (this._closePicker) this._closePicker();
    this.panel.textContent = "";
    this.panel.hidden = this._rows.length === 0;
    this._rowEls = this._rows.map((row, i) => this._buildRow(row, i));
    this.panel.append(...this._rowEls);
    this._paintActive();
    this.status = el("div", "gallery-save muted");
    this.panel.append(this.status);
  }

  _buildRow(row, i) {
    const wrap = el("div", "gallery-row");
    // pointerdown, not click: a quick pick then labels this row and moves on from it
    wrap.addEventListener("pointerdown", () => this._select(i));
    const head = el("div", "gallery-row-head");
    const swatch = el("span", "gallery-swatch", String(i + 1));
    swatch.style.background = ROW_COLORS[i % ROW_COLORS.length];
    head.append(
      swatch,
      el("span", "gallery-score muted", row.score === null ? "label" : `bird ${Math.round(row.score * 100)}%`),
    );
    head.append(this._buildPicker(row, i));
    wrap.append(head);

    const picks = el("div", "gallery-picks");
    this._quickPicks().forEach((id, n) => {
      const b = button(`${n + 1} ${this._speciesName(id)}`, () => this._setSpecies(row, id),
        "btn gallery-pick");
      b.title = this._speciesDisplay(id);
      picks.append(b);
    });
    wrap.append(picks);
    return wrap;
  }

  _speciesDisplay(id) {
    if (!id) return "";
    const sp = this._speciesById.get(id);
    return sp ? speciesText(sp) : id;
  }

  // Type-to-search species picker. The dropdown is position:fixed (so the scrolling panel does not
  // clip it) and opens upwards when there is more room above, which is the usual case on a phone
  // because the panel sits at the bottom of the screen.
  _buildPicker(row, i) {
    const input = el("input", "gallery-species");
    input.type = "text";
    input.placeholder = "search species (bogatka, parus)";
    input.setAttribute("aria-label", `Species of bird ${i + 1}`);
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    input.autocomplete = "off";
    input.autocapitalize = "off";
    input.spellcheck = false;
    input.value = this._speciesDisplay(row.species);

    const list = el("div", "gallery-dropdown");
    list.setAttribute("role", "listbox");
    list.hidden = true;
    let shown = [];
    let active = 0;
    let typed = false;
    let isOpen = false;

    const place = () => {
      const vv = window.visualViewport;
      const top = vv ? vv.offsetTop : 0;
      const bottom = top + (vv ? vv.height : window.innerHeight);
      const r = input.getBoundingClientRect();
      const below = bottom - r.bottom - 6;
      const above = r.top - top - 6;
      const cap = Math.max(120, Math.round((vv ? vv.height : window.innerHeight) * 0.4));
      const up = below < Math.min(cap, 220) && above > below;
      const room = Math.max(80, up ? above : below);
      list.style.maxHeight = `${Math.min(cap, room)}px`;
      list.style.left = `${Math.max(4, r.left)}px`;
      list.style.width = `${Math.min(r.width, window.innerWidth - 8)}px`;
      const h = list.offsetHeight;
      list.style.top = `${up ? Math.max(top + 2, r.top - h - 4) : r.bottom + 4}px`;
    };

    const highlight = (n, scroll) => {
      active = n;
      Array.from(list.querySelectorAll(".gallery-option")).forEach((o, k) => {
        o.classList.toggle("active", k === n);
        if (k === n && scroll) o.scrollIntoView({ block: "nearest" });
      });
    };

    const pick = (sp) => {
      close();
      input.blur();
      this._setSpecies(row, sp.id);
    };

    const render = () => {
      const query = typed ? input.value : "";
      const { items, tail } = searchSpecies(this._species, query);
      shown = items.concat(tail);
      list.textContent = "";
      const addOption = (sp) => {
        const o = el("div", "gallery-option");
        o.setAttribute("role", "option");
        appendHighlighted(o, sp.name, query);
        if (sp.latin) {
          const lat = el("span", "gallery-latin muted");
          lat.append(document.createTextNode(" ("));
          appendHighlighted(lat, sp.latin, query);
          lat.append(document.createTextNode(")"));
          o.append(lat);
        }
        o.addEventListener("pointerdown", (e) => e.preventDefault()); // keep input focus
        o.addEventListener("click", () => pick(sp));
        list.append(o);
      };
      items.forEach(addOption);
      if (tail.length) list.append(el("div", "gallery-divider"));
      tail.forEach(addOption);
      if (!shown.length) list.append(el("div", "gallery-nomatch muted", "No match"));
      const first = shown.findIndex((sp) => sp.id === row.species);
      active = typed || first < 0 ? 0 : first;
      highlight(active, !typed);
      place();
    };

    const onOutside = (e) => {
      if (e.target !== input && !list.contains(e.target)) close();
    };
    const onMove = (e) => {
      if (e.target instanceof Node && list.contains(e.target)) return;
      place();
    };

    const open = () => {
      if (isOpen) return;
      isOpen = true;
      this._closePicker = close;
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
      this.root.append(list);
      document.addEventListener("pointerdown", onOutside, true);
      window.addEventListener("resize", onMove);
      if (window.visualViewport) window.visualViewport.addEventListener("resize", onMove);
      this.panel.addEventListener("scroll", onMove);
      render();
    };

    function close() {
      if (!isOpen) return;
      isOpen = false;
      list.hidden = true;
      list.remove();
      input.setAttribute("aria-expanded", "false");
      document.removeEventListener("pointerdown", onOutside, true);
      window.removeEventListener("resize", onMove);
      if (window.visualViewport) window.visualViewport.removeEventListener("resize", onMove);
      panel.removeEventListener("scroll", onMove);
      typed = false;
      input.value = self._speciesDisplay(row.species);
      if (self._closePicker === close) self._closePicker = null;
    }
    const panel = this.panel;
    const self = this;

    input.addEventListener("focus", () => {
      self._select(i);
      open();
      input.select();
    });
    input.addEventListener("click", open);
    input.addEventListener("input", () => {
      typed = true;
      open();
      render();
    });
    input.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        if (isOpen) {
          e.stopPropagation();
          e.preventDefault();
          close();
        }
      } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (!isOpen) {
          open();
          return;
        }
        if (shown.length) {
          highlight((active + (e.key === "ArrowDown" ? 1 : shown.length - 1)) % shown.length, true);
        }
      } else if (e.key === "Enter") {
        e.preventDefault();
        if (isOpen && shown[active]) pick(shown[active]);
      } else if (e.key === "Tab") {
        close();
      }
    });
    input.addEventListener("blur", () => setTimeout(() => {
      if (document.activeElement !== input) close();
    }, 0));
    row.input = input;
    return input;
  }

  // Labels one bird; the next bird without a species becomes the active one (the photo moves on
  // only once every bird has one, see _save).
  _setSpecies(row, species) {
    row.species = species;
    if (row.input) row.input.value = this._speciesDisplay(species);
    this._remember(species);
    const i = this._rows.indexOf(row);
    if (i === this._active) this._active = this._nextUnlabeled(i);
    this._paintActive();
    this._renderPhoto();
    this._save();
  }

  _save() {
    const item = this._items[this._viewing];
    if (!item) return;
    const rows = this._rows;
    // Move on to the next photo to label once this one is done: always while labelling, and
    // from any tab when the photo still had a bird to label (not when correcting a label).
    const moveOn = this._labelMode || !this._wasDone;
    const labels = rows.filter((r) => r.species).map((r) => ({ box: r.box, species: r.species }));
    this._setStatus("saving", false);
    this._saveChain = this._saveChain.then(async () => {
      try {
        const resp = await fetch(`${API_URL}/${item.id}/labels`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ labels }),
        });
        if (!resp.ok) {
          let detail = "";
          try {
            const body = await resp.json();
            if (typeof body.detail === "string") detail = `: ${body.detail}`;
          } catch (err) {
            // no JSON body
          }
          throw new Error(`HTTP ${resp.status}${detail}`);
        }
        const updated = await resp.json();
        item.labels = updated.labels || [];
        const cell = this._cells.get(item.id);
        if (cell) this._fillCell(cell, item);
        if (this._rows === rows) this._setStatus("saved", false);
        this._refreshLabelStats();
        if (moveOn && this._rows === rows && rowsDone(rows)) this._scheduleAdvance(rows);
      } catch (err) {
        if (this._rows === rows) {
          this._setStatus(`Not saved: ${err && err.message ? err.message : err}`, true);
        }
      }
    });
  }

  _setStatus(text, isError) {
    if (!this.status) return;
    this.status.textContent = text;
    this.status.classList.toggle("lvl-error", isError);
  }

  _scheduleAdvance(rows) {
    clearTimeout(this._advanceTimer);
    this._advanceTimer = setTimeout(() => {
      if (this._rows === rows && this._viewing >= 0) this._advance();
    }, ADVANCE_MS);
  }

  _paintProgress() {
    const n = this._labelStats ? this._labelStats.unlabeled_birds : null;
    this.progress.textContent = this._labelMode && n !== null ? `${n} to label` : "";
    this.skipBtn.hidden = !this._labelMode;
  }

  _isDone(item) {
    return rowsDone(buildRows(item));
  }

  // Next photo (older) that still has a bird without a species; loads more pages as needed,
  // then wraps to the newer photos above the current one (opened from the middle of a tab).
  async _advance() {
    clearTimeout(this._advanceTimer);
    const seq = this._reloadSeq;
    let i = this._viewing + 1;
    while (this._viewing >= 0 && seq === this._reloadSeq) {
      if (i >= this._items.length) {
        const before = this._items.length;
        await this._loadMore();
        if (this._items.length === before) break;
        continue;
      }
      if (!this._isDone(this._items[i])) {
        this._view(i);
        return;
      }
      i += 1;
    }
    if (this._viewing < 0 || seq !== this._reloadSeq) return;
    for (let j = 0; j < this._viewing; j++) {
      if (!this._isDone(this._items[j])) {
        this._view(j);
        return;
      }
    }
    this._closeViewer();
    this._showInfo(this._labelMode ? "All birds are labelled" : "All birds in this tab are labelled");
    this.empty.hidden = true;
  }

  _view(index) {
    const item = this._items[index];
    if (!item) return;
    clearTimeout(this._advanceTimer);
    this._viewing = index;
    this._rows = buildRows(item);
    this._wasDone = rowsDone(this._rows);
    this._active = Math.max(0, this._rows.findIndex((r) => !r.species));
    if (this.favMsg) this.favMsg.textContent = "";
    this._renderPhoto();
    this._renderPanel();
    this._showInfo("");
    this.caption.textContent =
      `${dayLabel(item.time)} ${clock(item.time)} | event ${item.event_id} | score ${item.score}`;
    this.download.href = item.url;
    this.download.download = `feeder-${item.id}.jpg`;
    this.prevBtn.disabled = index <= 0;
    this.nextBtn.disabled = index >= this._items.length - 1 && this._done;
    this._paintProgress();
    this.viewer.hidden = false;
  }

  // delta 1 = next (older photo), -1 = previous (newer photo)
  async _step(delta) {
    const target = this._viewing + delta;
    if (target < 0) return;
    if (target >= this._items.length) {
      await this._loadMore();
      if (target >= this._items.length) return;
    }
    this._view(target);
  }

  _closeViewer() {
    clearTimeout(this._advanceTimer);
    if (this.viewer.hidden) return false;
    this.viewer.hidden = true;
    this.stage.textContent = "";
    this.favBtn = null;
    this.panel.textContent = "";
    if (this._closePicker) this._closePicker();
    this._rows = [];
    this.status = null;
    this._viewing = -1;
    this._hideBoxes = false;
    this._zoom = null;
    this._active = 0;
    this._rowEls = [];
    return true;
  }

  _keydown(e) {
    const typing = e.target && e.target.tagName === "INPUT";
    if (typing && e.key !== "Escape") return;
    if (e.key === "Escape") {
      if (!this._closeViewer()) this.close();
    } else if (this._viewing >= 0 && e.key === "ArrowLeft") {
      this._step(-1);
    } else if (this._viewing >= 0 && e.key === "ArrowRight") {
      this._step(1);
    } else if (this._viewing >= 0 && !e.ctrlKey && !e.metaKey && !e.altKey
      && e.target.tagName !== "SELECT" && /^[1-5]$/.test(e.key)) {
      const id = this._quickPicks()[Number(e.key) - 1];
      const current = this._rows[this._active];
      const row = current && !current.species ? current : this._rows.find((r) => !r.species);
      if (id && row) this._setSpecies(row, id);
    } else if (this._viewing >= 0 && !e.ctrlKey && !e.metaKey && !e.altKey
      && e.target.tagName !== "SELECT" && e.key === "s") {
      this._advance();
    } else if (this._viewing >= 0 && !e.ctrlKey && !e.metaKey && !e.altKey && e.key === "f") {
      this._toggleFavorite();
    } else if (this._viewing >= 0 && !e.ctrlKey && !e.metaKey && !e.altKey && e.key === "b"
      && !this.boxesBtn.hidden) {
      this._toggleBoxes();
    } else if (this._viewing >= 0 && !e.ctrlKey && !e.metaKey && !e.altKey && e.key === "z"
      && !this.zoomBtn.hidden) {
      this._toggleZoom();
    } else {
      return;
    }
    e.preventDefault();
  }
}
