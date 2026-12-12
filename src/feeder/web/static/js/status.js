// Status panel: state badge, schedule, portion, sensors, sync, link, actions.
// The DOM is built once; render() only updates text, classes and styles.

const MAX_MM = 300;
const SENSOR_COUNT = 4;
const CHIP_COUNT = 3;

const BADGES = {
  WAITING: { text: "WAITING", cls: "st-waiting" },
  FEEDING: { text: "FEEDING", cls: "st-feeding" },
  UNJAMMING: { text: "UNJAMMING", cls: "st-unjam" },
  NO_HB: { text: "NO HEARTBEAT", cls: "st-nohb" },
  EMPTY: { text: "EMPTY", cls: "st-empty" },
};

const SYNC_FIELDS = [
  ["feed_times", "feed times"],
  ["revolution", "portion"],
  ["time", "clock"],
];

const SYNC_TEXT = {
  unknown: ["unknown", "warn"],
  mismatch: ["out of sync", "warn"],
  pending: ["pending", "warn"],
  rejected: ["rejected", "error"],
  waiting_ntp: ["waiting for NTP", "warn"],
  guard: ["guard window", "warn"],
};

const LINK_CLS = {
  connected: "lvl-ok",
  stale: "lvl-warn",
  disconnected: "lvl-error",
};

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function section(title) {
  const sec = el("section", "sec");
  sec.append(el("h3", "sec-title", title));
  return sec;
}

function setText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

function setCls(node, base, extra) {
  const value = extra ? `${base} ${extra}` : base;
  if (node.className !== value) node.className = value;
}

function formatIn(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h > 0) return `${h}h ${String(m).padStart(2, "0")}m`;
  if (m > 0) return `${m}m ${String(s % 60).padStart(2, "0")}s`;
  return `${s}s`;
}

function timesList(value) {
  return Array.isArray(value) ? value.map((t) => String(t).slice(0, 5)) : [];
}

export class StatusPanel {
  constructor(root, { onAction } = {}) {
    this.root = root;
    this.onAction = onAction || (() => {});
    this._nextIn = null; // seconds until the next feeding at _renderedAt
    this._nextTime = null;
    this._ageS = null; // last status age at _renderedAt
    this._renderedAt = performance.now();
    this._linkState = null;
    this._build();
    this._timer = setInterval(() => this._tick(), 1000);
  }

  _build() {
    const root = this.root;
    root.textContent = "";
    root.classList.add("status-root");

    // STATE
    const stateSec = section("State");
    this.badge = el("div", "badge st-nodata", "no data");
    stateSec.append(this.badge);

    // SCHEDULE
    const schedSec = section("Schedule");
    const chips = el("div", "chips");
    this.chips = [];
    for (let i = 0; i < CHIP_COUNT; i++) {
      const chip = el("span", "chip", "--:--");
      this.chips.push(chip);
      chips.append(chip);
    }
    this.desired = el("div", "desired lvl-warn");
    this.desired.hidden = true;
    this.next = el("div", "next muted", "next --");
    schedSec.append(chips, this.desired, this.next);

    // PORTION
    const portionSec = section("Portion");
    this.portion = el("div", "portion", "--");
    portionSec.append(this.portion);

    // SENSORS
    const sensorSec = section("Sensors");
    const sensors = el("div", "sensors");
    this.bars = [];
    for (let i = 0; i < SENSOR_COUNT; i++) {
      const row = el("div", "sensor");
      const track = el("div", "bar-track");
      const fill = el("div", "bar-fill");
      track.append(fill);
      const value = el("span", "bar-value", "--");
      row.append(el("span", "bar-label muted", String(i + 1)), track, value);
      sensors.append(row);
      this.bars.push({ fill, value });
    }
    sensorSec.append(sensors);

    // SYNC
    const syncSec = section("Sync");
    this.sync = el("div", "sync muted", "--");
    syncSec.append(this.sync);

    // LINK
    const linkSec = section("Link");
    this.linkState = el("div", "link-state", "--");
    this.linkAge = el("div", "link-age muted");
    this.counters = el("div", "counters muted");
    linkSec.append(this.linkState, this.linkAge, this.counters);

    // ACTIONS
    const actions = el("div", "actions");
    this.feedBtn = el("button", "btn primary", "FEED");
    this.feedBtn.type = "button";
    this.feedBtn.disabled = true;
    this.stopBtn = el("button", "btn danger", "STOP");
    this.stopBtn.type = "button";
    this.feedBtn.addEventListener("click", () => this.onAction("feed"));
    this.stopBtn.addEventListener("click", () => this.onAction("stop"));
    actions.append(this.feedBtn, this.stopBtn);

    root.append(stateSec, schedSec, portionSec, sensorSec, syncSec, linkSec, actions);
  }

  render(state) {
    if (!state) return;
    const now = performance.now();
    this._renderedAt = now;
    const stm = state.stm || null;
    this._renderState(stm);
    this._renderSchedule(stm, state.config, state.next_feeding);
    this._renderPortion(stm);
    this._renderSensors(stm);
    this._renderSync(state.sync);
    this._renderLink(state.link);
  }

  _renderState(stm) {
    const info = stm ? BADGES[stm.logic_state] : null;
    if (!stm) {
      setCls(this.badge, "badge", "st-nodata");
      setText(this.badge, "no data");
    } else if (info) {
      setCls(this.badge, "badge", info.cls);
      setText(this.badge, info.text);
    } else {
      setCls(this.badge, "badge", "st-nodata");
      setText(this.badge, String(stm.logic_state));
    }
  }

  _renderSchedule(stm, config, next) {
    const actual = stm ? timesList(stm.feed_times) : [];
    for (let i = 0; i < this.chips.length; i++) {
      setText(this.chips[i], actual[i] ?? "--:--");
    }
    const desired = timesList(config && config.feed_times);
    const differs =
      stm && desired.length > 0 && desired.join(",") !== actual.join(",");
    if (differs) {
      setText(this.desired, `desired: ${desired.join(" ")}`);
      this.desired.hidden = false;
    } else {
      this.desired.hidden = true;
    }
    if (next && typeof next.in_s === "number") {
      this._nextIn = next.in_s;
      this._nextTime = next.time;
    } else {
      this._nextIn = null;
      this._nextTime = null;
    }
    this._renderNext();
  }

  _renderNext() {
    if (this._nextIn === null) {
      setText(this.next, "next --");
      return;
    }
    const elapsed = (performance.now() - this._renderedAt) / 1000;
    setText(this.next, `next ${this._nextTime} in ${formatIn(this._nextIn - elapsed)}`);
  }

  _renderPortion(stm) {
    const rev = stm ? stm.revolution : null;
    setText(this.portion, typeof rev === "number" ? `${rev} seq` : "--");
  }

  _renderSensors(stm) {
    const mm = stm && Array.isArray(stm.sensors_mm) ? stm.sensors_mm : [];
    for (let i = 0; i < this.bars.length; i++) {
      const v = mm[i];
      const bar = this.bars[i];
      if (typeof v === "number" && Number.isFinite(v)) {
        const pct = Math.min(100, Math.max(0, (v / MAX_MM) * 100));
        bar.fill.style.width = `${pct.toFixed(1)}%`;
        setText(bar.value, `${Math.round(v)} mm`);
      } else {
        bar.fill.style.width = "0%";
        setText(bar.value, "--");
      }
    }
  }

  _renderSync(sync) {
    if (!sync) {
      setCls(this.sync, "sync", "muted");
      setText(this.sync, "--");
      return;
    }
    const parts = [];
    let worst = "warn";
    for (const [key, label] of SYNC_FIELDS) {
      const value = sync[key];
      if (value === undefined || value === "ok") continue;
      const [text, level] = SYNC_TEXT[value] || [String(value), "warn"];
      parts.push(`${label}: ${text}`);
      if (level === "error") worst = "error";
    }
    if (parts.length === 0) {
      setCls(this.sync, "sync", "lvl-ok");
      setText(this.sync, "in sync");
    } else {
      setCls(this.sync, "sync", worst === "error" ? "lvl-error" : "lvl-warn");
      setText(this.sync, parts.join("\n"));
    }
  }

  _renderLink(link) {
    const state = link ? link.state : null;
    this._linkState = state;
    setCls(this.linkState, "link-state", (state && LINK_CLS[state]) || "muted");
    setText(this.linkState, state || "--");
    this.feedBtn.disabled = state !== "connected";
    this._ageS = link && typeof link.last_status_age_s === "number" ? link.last_status_age_s : null;
    this._renderAge();

    const counters = [];
    if (link) {
      if (link.retries) counters.push(`retries ${link.retries}`);
      if (link.timeouts) counters.push(`timeouts ${link.timeouts}`);
      if (link.crc_errors) counters.push(`CRC errors ${link.crc_errors}`);
    }
    setText(this.counters, counters.join(" · "));
    this.counters.hidden = counters.length === 0;
  }

  _renderAge() {
    if (this._ageS === null) {
      setText(this.linkAge, "no status received yet");
      return;
    }
    const elapsed = (performance.now() - this._renderedAt) / 1000;
    setText(this.linkAge, `last status ${(this._ageS + elapsed).toFixed(1)} s ago`);
  }

  _tick() {
    this._renderNext();
    if (this._ageS !== null) this._renderAge();
  }
}
