// Stats view: full-screen overlay with bird-visit figures and two small column charts
// (visits per day, time of day), built from DOM elements only (no chart library).

const API_URL = "/api/stats";
const RANGES = [7, 14, 30];
const DEFAULT_DAYS = 14;
const WD2 = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"];
const WD3 = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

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

function plural(n, word) {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

function parseDate(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d);
}

function shortDay(iso) {
  const d = parseDate(iso);
  return `${WD2[d.getDay()]} ${pad(d.getDate())}`;
}

function dayTip(row) {
  const d = parseDate(row.date);
  const when = `${WD3[d.getDay()]} ${pad(d.getDate())}.${pad(d.getMonth() + 1)}`;
  return `${when} — ${plural(row.visits, "visit")} · ${plural(row.photos, "photo")}`;
}

function hourTip(row) {
  return `${pad(row.hour)}:00–${pad(row.hour)}:59 — ${plural(row.visits, "visit")}`;
}

// Clean integer step so that the top tick >= max with at most 3 intervals (min 2).
function niceScale(max) {
  let step = 1;
  for (let mag = 1; ; mag *= 10) {
    const found = [1, 2, 5].map((k) => k * mag).find((s) => Math.ceil(max / s) <= 3);
    if (found) {
      step = found;
      break;
    }
  }
  const n = Math.max(2, Math.ceil(max / step));
  return { step, top: step * n, n };
}

function feedFraction(text) {
  const m = /^(\d{1,2}):(\d{2})$/.exec(String(text));
  if (!m) return null;
  const f = (Number(m[1]) + Number(m[2]) / 60) / 24;
  return f >= 0 && f <= 1 ? f : null;
}

export class Stats {
  constructor() {
    this.root = null;
    this._days = DEFAULT_DAYS;
    this._table = false;
    this._data = null;
    this._seq = 0;
    this._onResize = () => requestAnimationFrame(() => this._stackFeedLabels());
    this._onKey = (e) => {
      if (e.key === "Escape") {
        this.close();
        e.preventDefault();
      }
    };
  }

  open() {
    if (!this.root) this._build();
    if (!this.root.hidden) return;
    this.root.hidden = false;
    document.body.classList.add("stats-open");
    document.addEventListener("keydown", this._onKey);
    window.addEventListener("resize", this._onResize);
    this._load();
    this.closeBtn.focus();
  }

  close() {
    if (!this.root || this.root.hidden) return;
    this._seq += 1; // drop any response still in flight
    this.root.hidden = true;
    document.body.classList.remove("stats-open");
    document.removeEventListener("keydown", this._onKey);
    window.removeEventListener("resize", this._onResize);
  }

  _build() {
    this.root = el("div", "stats");
    this.root.hidden = true;
    this.root.setAttribute("role", "dialog");
    this.root.setAttribute("aria-label", "Bird visits");

    const header = el("div", "stats-header");
    header.append(el("h2", "stats-title", "Bird visits"));
    this.rangeBtns = new Map();
    const ranges = el("div", "stats-ranges");
    for (const days of RANGES) {
      const b = button(String(days), () => this._setDays(days), "btn stats-range");
      b.setAttribute("aria-label", `${days} days`);
      this.rangeBtns.set(days, b);
      ranges.append(b);
    }
    this.tableBtn = button("Table", () => this._toggleTable(), "btn stats-table-btn");
    this.closeBtn = button("Close", () => this.close());
    header.append(ranges, this.tableBtn, this.closeBtn);

    this.msg = el("div", "stats-msg lvl-error");
    this.msg.hidden = true;
    this.content = el("div", "stats-content");
    const body = el("div", "stats-body");
    body.append(this.msg, this.content);

    this.root.append(header, body);
    document.body.append(this.root);
    this._syncButtons();
  }

  _syncButtons() {
    for (const [days, b] of this.rangeBtns) {
      const on = days === this._days;
      b.classList.toggle("active", on);
      b.setAttribute("aria-pressed", String(on));
    }
    this.tableBtn.classList.toggle("active", this._table);
    this.tableBtn.setAttribute("aria-pressed", String(this._table));
  }

  _setDays(days) {
    if (days === this._days) return;
    this._days = DEFAULT_DAYS;
    this._syncButtons();
    this._load();
  }

  _toggleTable() {
    this._table = !this._table;
    this._syncButtons();
    if (this._data) this._render();
  }

  async _load() {
    const seq = ++this._seq;
    this.msg.hidden = true;
    try {
      const r = await fetch(`${API_URL}?days=${this._days}&label=bird`, { cache: "no-store" });
      if (seq !== this._seq) return;
      if (!r.ok) {
        this._fail(
          r.status === 503
            ? "Captures are disabled in the configuration"
            : `Could not load stats (HTTP ${r.status})`,
        );
        return;
      }
      const data = await r.json();
      if (seq !== this._seq) return;
      this._data = data;
      this._render();
    } catch (err) {
      if (seq !== this._seq) return;
      this._fail("Could not load stats: network error");
    }
  }

  _fail(text) {
    this._data = null;
    this.content.replaceChildren();
    this.msg.textContent = text;
    this.msg.hidden = false;
  }

  _render() {
    const d = this._data;
    this.msg.hidden = true;
    const out = [this._tiles(d)];
    if (!d.total_visits) {
      out.push(
        el(
          "div",
          "stats-empty muted",
          "No bird visits yet. Photos with birds appear after the detector tags them.",
        ),
      );
    } else if (this._table) {
      out.push(this._tables(d));
    } else {
      out.push(
        this._section(
          "Visits per day",
          this._chart({
            rows: d.daily,
            tip: dayTip,
            xLabel: (row, i, n) => {
              const step = n > 14 ? 5 : n > 7 ? 2 : 1;
              return (n - 1 - i) % step === 0 ? shortDay(row.date) : "";
            },
            cls: "stats-daily",
          }),
        ),
        this._section(
          "Time of day",
          this._chart({
            rows: d.hourly,
            tip: hourTip,
            xLabel: (row) => (row.hour % 3 === 0 ? String(row.hour) : ""),
            feed: d.feed_times || [],
            cls: "stats-hourly",
          }),
        ),
      );
    }
    this.content.replaceChildren(...out);
    this._stackFeedLabels();
  }

  // Feed labels that would overlap (close feed times, narrow phone) go to a second row.
  _stackFeedLabels() {
    const labels = [...this.content.querySelectorAll(".stats-feed-label")];
    labels.forEach((label) => label.classList.remove("row2"));
    const placed = labels
      .map((label) => ({ label, rect: label.getBoundingClientRect() }))
      .sort((a, b) => a.rect.left - b.rect.left);
    const rowEnd = [-Infinity, -Infinity];
    for (const { label, rect } of placed) {
      const row = rect.left >= rowEnd[0] + 6 ? 0 : 1;
      if (row === 1) label.classList.add("row2");
      rowEnd[row] = rect.right;
    }
  }

  _tiles(d) {
    const tiles = el("div", "stats-tiles");
    const busiest = d.busiest_hour == null ? "—" : `${pad(d.busiest_hour)}:00`;
    const items = [
      [String(d.total_visits), `visits in ${d.days} days`],
      [String(d.today), "today"],
      [busiest, "busiest hour"],
    ];
    for (const [value, caption] of items) {
      const tile = el("div", "stats-tile");
      tile.append(el("div", "stats-tile-value", value), el("div", "stats-tile-label", caption));
      tiles.append(tile);
    }
    return tiles;
  }

  _section(title, chart) {
    const s = el("section", "stats-section");
    s.append(el("h3", "stats-section-title", title), chart);
    return s;
  }

  _chart({ rows, tip, xLabel, feed = [], cls }) {
    const n = rows.length;
    const max = Math.max(1, ...rows.map((r) => r.visits));
    const scale = niceScale(max);
    const tallest = rows.findIndex((r) => r.visits === max);

    const chart = el("div", `stats-chart ${cls}`);
    const plot = el("div", "stats-plot");

    for (let i = 0; i <= scale.n; i++) {
      const pos = `${((i * scale.step) / scale.top) * 100}%`;
      const line = el("div", "stats-grid");
      line.style.bottom = pos;
      const tick = el("span", "stats-ytick", String(i * scale.step));
      tick.style.bottom = pos;
      plot.append(line, tick);
    }

    const cols = el("div", "stats-cols");
    const tooltip = el("div", "stats-tip");
    tooltip.hidden = true;
    tooltip.setAttribute("role", "tooltip");
    let current = null;
    const show = (slot, i, text) => {
      if (current) current.classList.remove("hot");
      current = slot;
      slot.classList.add("hot");
      tooltip.textContent = text;
      tooltip.hidden = false;
      const f = (i + 0.5) / n;
      tooltip.style.left = `${f * 100}%`;
      tooltip.style.transform =
        f < 0.25 ? "translateX(-12px)" : f > 0.75 ? "translateX(calc(-100% + 12px))" : "translateX(-50%)";
    };
    const hide = (slot) => {
      if (current !== slot) return;
      slot.classList.remove("hot");
      current = null;
      tooltip.hidden = true;
    };

    rows.forEach((row, i) => {
      const text = tip(row);
      const slot = el("div", "stats-slot");
      slot.tabIndex = 0;
      slot.setAttribute("aria-label", text);
      if (row.visits > 0) {
        const bar = el("div", "stats-bar");
        bar.style.height = `${(row.visits / scale.top) * 100}%`;
        if (i === tallest) bar.append(el("span", "stats-value", String(row.visits)));
        slot.append(bar);
      }
      slot.addEventListener("mouseenter", () => show(slot, i, text));
      slot.addEventListener("mouseleave", () => hide(slot));
      slot.addEventListener("focus", () => show(slot, i, text));
      slot.addEventListener("blur", () => hide(slot));
      slot.addEventListener("click", () => show(slot, i, text));
      cols.append(slot);
    });
    plot.append(cols);

    for (const time of feed) {
      const f = feedFraction(time);
      if (f === null) continue;
      const mark = el("div", "stats-feed");
      mark.style.left = `${f * 100}%`;
      const label = el("span", "stats-feed-label", `feed ${time}`);
      if (f > 0.7) label.classList.add("end");
      mark.append(label);
      plot.append(mark);
    }
    plot.append(tooltip);

    const xaxis = el("div", "stats-xaxis");
    rows.forEach((row, i) => {
      const slot = el("div", "stats-xslot");
      const text = xLabel(row, i, n);
      if (text) slot.append(el("span", "stats-xlabel", text));
      xaxis.append(slot);
    });

    chart.append(plot, xaxis);
    return chart;
  }

  _tables(d) {
    const wrap = el("div", "stats-tables");
    const make = (title, heads, rows) => {
      const s = el("section", "stats-section");
      s.append(el("h3", "stats-section-title", title));
      const table = el("table", "stats-data");
      const tr = el("tr");
      for (const h of heads) tr.append(el("th", "", h));
      const thead = el("thead");
      thead.append(tr);
      table.append(thead);
      const tbody = el("tbody");
      for (const cells of rows) {
        const r = el("tr");
        for (const c of cells) r.append(el("td", "", String(c)));
        tbody.append(r);
      }
      table.append(tbody);
      s.append(table);
      return s;
    };
    wrap.append(
      make(
        "Visits per day",
        ["Date", "Visits", "Photos"],
        d.daily.map((r) => [r.date, r.visits, r.photos]),
      ),
      make(
        "Time of day",
        ["Hour", "Visits"],
        d.hourly.map((r) => [`${pad(r.hour)}:00`, r.visits]),
      ),
    );
    return wrap;
  }
}
