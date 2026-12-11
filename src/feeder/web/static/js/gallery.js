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
];

const ANIMALS = new Set([
  "bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe",
]);

function labelClass(label) {
  if (label === "bird") return "det-bird";
  return ANIMALS.has(label) ? "det-animal" : "det-other";
}

function best(detections) {
  let top = null;
  for (const d of detections || []) if (!top || d.score > top.score) top = d;
  return top;
}

// Photo inside an exactly-sized box (aspect ratio of the capture) plus overlay boxes.
function photoFrame(item, src, className, detections, withTags) {
  const frame = el("span", `gallery-frame ${className}`);
  const ratio = (item.width || 16) / (item.height || 9);
  frame.style.aspectRatio = String(ratio);
  frame.style.setProperty("--ar", String(ratio));
  const img = el("img", "gallery-img");
  img.src = src;
  frame.append(img);
  for (const d of detections) {
    const [x0, y0, x1, y1] = d.box;
    const box = el("span", `gallery-box ${labelClass(d.label)}`);
    box.style.left = `${x0 * 100}%`;
    box.style.top = `${y0 * 100}%`;
    box.style.width = `${(x1 - x0) * 100}%`;
    box.style.height = `${(y1 - y0) * 100}%`;
    if (withTags) box.append(el("span", "gallery-tag", `${d.label} ${Math.round(d.score * 100)}%`));
    frame.append(box);
  }
  return { frame, img };
}

export class Gallery {
  constructor() {
    this.root = null;
    this._items = [];
    this._viewing = -1;
    this._lastDay = null;
    this._loading = false;
    this._done = false;
    this._paused = false;
    this._filter = "all";
    this._onKey = (e) => this._keydown(e);
  }

  open({ filter = "all" } = {}) {
    if (!this.root) this._build();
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
      const tab = button(label, () => this._setFilter(key), "btn gallery-tab");
      this.tabBtns.set(key, tab);
      this.tabs.append(tab);
    }
    this.stats = el("span", "gallery-stats muted");
    this.detNote = el("span", "gallery-note muted");
    this.detNote.hidden = true;
    this.pauseBtn = button("Pause", () => this._togglePause());
    this.pauseBtn.disabled = true;
    this.closeBtn = button("Close", () => this.close());
    header.append(this.tabs, this.stats, this.pauseBtn, this.closeBtn, this.detNote);

    this.msg = el("div", "gallery-msg lvl-error");
    this.msg.hidden = true;
    this.grid = el("div", "gallery-grid");
    this.empty = el("div", "gallery-empty muted", "No captures yet");
    this.empty.hidden = true;
    this.moreBtn = button("Load more", () => this._loadMore());
    this.moreBtn.hidden = true;
    const body = el("div", "gallery-body");
    body.append(this.msg, this.grid, this.empty, this.moreBtn);

    this._buildViewer();
    this.root.append(header, body, this.viewer);
    document.body.append(this.root);
  }

  _buildViewer() {
    this.viewer = el("div", "gallery-viewer");
    this.viewer.hidden = true;
    const bar = el("div", "gallery-viewer-bar");
    this.prevBtn = button("Prev", () => this._step(-1));
    this.nextBtn = button("Next", () => this._step(1));
    this.caption = el("span", "gallery-caption");
    this.download = el("a", "btn", "Download");
    const back = button("Back", () => this._closeViewer());
    bar.append(back, this.prevBtn, this.nextBtn, this.caption, this.download);
    this.stage = el("div", "gallery-stage");
    this.viewer.append(bar, this.stage);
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
    const names = { birds: "Birds", animals: "Animals" };
    this.title.textContent = this._filter === "birds" ? "Birds" : "Captures";
    this.root.setAttribute("aria-label", this.title.textContent);
    this.empty.textContent = names[this._filter] ? `No ${names[this._filter].toLowerCase()} yet` : "No captures yet";
  }

  // ---- data ----

  async _fetch(before) {
    let url = `${API_URL}?limit=${PAGE}&filter=${encodeURIComponent(this._filter)}`;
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

  _renderStats(data) {
    const s = data.stats;
    this.stats.textContent =
      `${s.count} photos · ${s.today} today · ${formatSize(s.bytes)} of ${formatSize(s.max_bytes)}`;
    const birds = s.labels && s.labels.bird;
    if (birds) this.stats.textContent += ` · ${birds} with birds`;
    if (s.pending > 0) this.stats.textContent += ` · tagging ${s.pending}…`;
    const det = data.detector;
    const off = det && det.ready === false;
    this.detNote.hidden = !off;
    if (off) this.detNote.textContent = `detector off: ${det.error || "disabled"}`;
    this._setPaused(data.paused);
  }

  _setPaused(paused) {
    this._paused = !!paused;
    this.pauseBtn.textContent = this._paused ? "Resume" : "Pause";
    this.pauseBtn.disabled = false;
  }

  async _reload() {
    this._reloadSeq = (this._reloadSeq || 0) + 1;
    this._items = [];
    this._lastDay = null;
    this._done = false;
    this.grid.textContent = "";
    this.moreBtn.hidden = true;
    this.empty.hidden = true;
    this._showError("");
    this._loading = false;
    await this._loadMore();
  }

  async _loadMore() {
    if (this._loading || this._done) return;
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
      if (seq !== this._reloadSeq) return;
      this._loading = false;
      this.moreBtn.disabled = false;
      this.moreBtn.hidden = this._done || this._items.length === 0;
      this.empty.hidden = this._items.length > 0 || !this.msg.hidden;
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
      const top = best(item.detections);
      const { frame, img } = photoFrame(item, item.thumb_url, "gallery-thumb", top ? [top] : [], true);
      img.loading = "lazy";
      img.decoding = "async";
      img.alt = `Capture at ${clock(item.time)}`;
      cell.append(frame, el("span", "gallery-time", clock(item.time)));
      if (!item.analyzed) cell.append(el("span", "gallery-pending", "…"));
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

  // ---- viewer ----

  _view(index) {
    const item = this._items[index];
    if (!item) return;
    this._viewing = index;
    this.stage.textContent = "";
    this.stage.append(photoFrame(item, item.url, "gallery-photo", item.detections || [], true).frame);
    this.caption.textContent =
      `${dayLabel(item.time)} ${clock(item.time)} · event ${item.event_id} · score ${item.score}`;
    this.download.href = item.url;
    this.download.download = `feeder-${item.id}.jpg`;
    this.prevBtn.disabled = index <= 0;
    this.nextBtn.disabled = index >= this._items.length - 1 && this._done;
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
    if (this.viewer.hidden) return false;
    this.viewer.hidden = true;
    this.stage.textContent = "";
    this._viewing = -1;
    return true;
  }

  _keydown(e) {
    if (e.key === "Escape") {
      if (!this._closeViewer()) this.close();
    } else if (this._viewing >= 0 && e.key === "ArrowLeft") {
      this._step(-1);
    } else if (this._viewing >= 0 && e.key === "ArrowRight") {
      this._step(1);
    } else {
      return;
    }
    e.preventDefault();
  }
}
