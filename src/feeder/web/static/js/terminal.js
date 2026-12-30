// Browser terminal: scrollback + `feeder>` prompt with history and tab completion.
// All text is inserted via textContent; never innerHTML.

const HISTORY_KEY = "feeder.history";
const COLLAPSED_KEY = "feeder.terminal.collapsed";
const INFO_KEY = "feeder.terminal.showInfo";
const HISTORY_MAX = 200;
const SCROLLBACK_MAX = 1000;
const PROMPT = "feeder>";
const CONFIRM_PROMPT = "[y/N]>";

function lsGet(key) {
  try { return localStorage.getItem(key); } catch { return null; }
}
function lsSet(key, value) {
  try { localStorage.setItem(key, value); } catch { /* storage unavailable */ }
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function loadHistory() {
  try {
    const data = JSON.parse(lsGet(HISTORY_KEY) || "[]");
    if (Array.isArray(data)) {
      return data.filter((s) => typeof s === "string" && s).slice(-HISTORY_MAX);
    }
  } catch { /* corrupt value */ }
  return [];
}

function commonPrefix(items) {
  let prefix = items[0];
  for (const s of items) {
    let i = 0;
    while (i < prefix.length && i < s.length && prefix[i] === s[i]) i++;
    prefix = prefix.slice(0, i);
  }
  return prefix;
}

function levelClass(level) {
  return ["ok", "warn", "error"].includes(level) ? `lvl-${level}` : "";
}

export class Terminal {
  constructor(root, { execute }) {
    this.root = root;
    this.execute = execute;
    this.completions = [];
    this.history = loadHistory();
    this.confirming = false; // the last output asked a y/N question
    this.histIndex = this.history.length; // == length means "the draft"
    this.draft = "";
    this.tabPending = null;
    this.busy = 0;
    this.showInfo = lsGet(INFO_KEY) === "1";

    this._build();
    this._setCollapsed(lsGet(COLLAPSED_KEY) === "1");
  }

  // ---- public API ----

  setCompletions(list) {
    this.completions = Array.isArray(list) ? list.filter((s) => typeof s === "string") : [];
  }

  run(line) {
    return this._submit(String(line));
  }

  printSystem(text, level = "info") {
    this._append(this._lineNode(`* ${text}`, `sys ${levelClass(level)}`));
  }

  printEvent(entry, { history = false } = {}) {
    if (!entry) return;
    const level = entry.level || "info";
    const important = level === "warn" || level === "error";
    if (!important && !this.showInfo) return;

    const ts = String(entry.ts || "");
    const m = /(\d{2}:\d{2}:\d{2})/.exec(ts.includes("T") ? ts.slice(ts.indexOf("T")) : ts);
    const time = m ? m[1] : ts;
    let text = `${time} ${entry.source || "?"}: ${entry.message ?? ""}`;
    if (entry.actor) text += ` (by ${entry.actor})`;

    let cls = `event ev-${level}`;
    if (history) cls += " history";
    if (important) cls += ` ${levelClass(level)}`;
    this._append(this._lineNode(text, cls));
  }

  clear() {
    this.log.textContent = "";
  }

  // ---- DOM ----

  _build() {
    const root = this.root;
    root.textContent = "";

    const header = el("div", "term-header");
    header.appendChild(el("span", "term-title", "Terminal"));

    const label = el("label", "term-opt");
    this.infoBox = el("input");
    this.infoBox.type = "checkbox";
    this.infoBox.checked = this.showInfo;
    this.infoBox.addEventListener("change", () => {
      this.showInfo = this.infoBox.checked;
      lsSet(INFO_KEY, this.showInfo ? "1" : "0");
    });
    label.append(this.infoBox, el("span", "", "show info events"));
    header.appendChild(label);

    const clearBtn = el("button", "btn term-btn", "Clear");
    clearBtn.type = "button";
    clearBtn.addEventListener("click", () => { this.clear(); this.input.focus({ preventScroll: true }); });
    this.toggleBtn = el("button", "btn term-btn", "Hide");
    this.toggleBtn.type = "button";
    this.toggleBtn.addEventListener("click", () => {
      this._setCollapsed(!this.root.classList.contains("collapsed"));
    });
    header.append(clearBtn, this.toggleBtn);

    this.log = el("div", "term-log");
    this.log.setAttribute("role", "log");
    this.log.setAttribute("aria-live", "polite");
    this.log.addEventListener("click", () => {
      const sel = window.getSelection && window.getSelection();
      if (sel && sel.toString() !== "") return;
      this.input.focus({ preventScroll: true });
    });

    const form = el("div", "term-input-row");
    this.prompt = el("span", "term-prompt", PROMPT);
    this.prompt.setAttribute("aria-hidden", "true");
    this.input = el("input", "term-input");
    this.input.type = "text";
    this.input.setAttribute("aria-label", "Command line");
    this.input.autocomplete = "off";
    this.input.autocapitalize = "off";
    this.input.spellcheck = false;
    this.input.setAttribute("autocorrect", "off");
    this.input.addEventListener("keydown", (e) => this._onKey(e));
    this.input.addEventListener("input", () => { this.tabPending = null; });
    form.append(this.prompt, this.input);

    this.body = el("div", "term-body");
    this.body.append(this.log, form);
    root.append(header, this.body);
  }

  _setCollapsed(collapsed) {
    this.root.classList.toggle("collapsed", collapsed);
    this.toggleBtn.textContent = collapsed ? "Show" : "Hide";
    this.toggleBtn.setAttribute("aria-expanded", String(!collapsed));
    lsSet(COLLAPSED_KEY, collapsed ? "1" : "0");
    if (!collapsed) this._scrollToBottom();
  }

  _lineNode(text, className) {
    return el("div", `term-line ${className || ""}`.trim(), text);
  }

  // A console output line; `spans` (when present) colours parts of it, e.g. commands.
  _outputNode(line) {
    const spans = Array.isArray(line.spans) ? line.spans : [];
    if (!spans.length) return this._lineNode(String(line.text ?? ""), levelClass(line.level));
    const node = el("div", `term-line ${levelClass(line.level)}`.trim());
    for (const span of spans) {
      node.append(el("span", span.style === "cmd" ? "tok-cmd" : "", String(span.text ?? "")));
    }
    return node;
  }

  _scrollToBottom() {
    this.log.scrollTop = this.log.scrollHeight;
  }

  _append(node) {
    const log = this.log;
    const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 8;
    log.appendChild(node);
    while (log.childNodes.length > SCROLLBACK_MAX) log.removeChild(log.firstChild);
    if (atBottom) this._scrollToBottom();
  }

  // ---- input handling ----

  _onKey(e) {
    if (e.key !== "Tab") this.tabPending = null;

    if (e.key === "Enter") {
      e.preventDefault();
      const line = this.input.value;
      this.input.value = "";
      this._submit(line);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      this._historyStep(-1);
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      this._historyStep(1);
    } else if (e.key === "Tab" && !e.shiftKey) {
      e.preventDefault();
      this._complete();
    } else if (e.key === "Escape") {
      e.preventDefault();
      this.input.value = "";
      this.histIndex = this.history.length;
      this.draft = "";
    } else if ((e.ctrlKey || e.metaKey) && (e.key === "l" || e.key === "L")) {
      e.preventDefault();
      this.clear();
    }
  }

  _historyStep(dir) {
    if (!this.history.length) return;
    if (this.histIndex === this.history.length) this.draft = this.input.value;
    const next = this.histIndex + dir;
    if (next < 0 || next > this.history.length) return;
    this.histIndex = next;
    this.input.value = next === this.history.length ? this.draft : this.history[next];
    const end = this.input.value.length;
    this.input.setSelectionRange(end, end);
  }

  _complete() {
    const value = this.input.value.replace(/^\s+/, "");
    if (!value) return;
    const matches = this.completions.filter((c) => c.startsWith(value));
    if (!matches.length) return;

    const prefix = commonPrefix(matches);
    if (prefix.length > value.length) {
      this.input.value = prefix;
      this.tabPending = null;
      return;
    }
    if (matches.length > 1) {
      if (this.tabPending === value) {
        const node = el("div", "term-line candidates");
        matches.forEach((m, i) => {
          if (i > 0) node.append(document.createTextNode("   "));
          node.append(el("span", "tok-cmd", m));
        });
        this._append(node);
        this.tabPending = null;
      } else {
        this.tabPending = value;
      }
    }
  }

  _remember(line) {
    if (this.history[this.history.length - 1] !== line) {
      this.history.push(line);
      if (this.history.length > HISTORY_MAX) {
        this.history.splice(0, this.history.length - HISTORY_MAX);
      }
      lsSet(HISTORY_KEY, JSON.stringify(this.history));
    }
  }

  _setConfirming(on) {
    this.confirming = on;
    this.prompt.textContent = on ? CONFIRM_PROMPT : PROMPT;
    this.root.classList.toggle("confirming", on);
  }

  async _submit(raw) {
    const line = raw.trim();
    this.histIndex = this.history.length;
    this.draft = "";
    this.tabPending = null;

    // Answering a y/N question: an empty line means "no" and is sent too; answers stay out
    // of the history so that ArrowUp never brings back a stray "y".
    const answering = this.confirming;
    this._setConfirming(false);

    const echo = el("div", "term-line echo");
    const shown = answering ? CONFIRM_PROMPT : PROMPT;
    echo.append(el("span", "echo-prompt", shown), document.createTextNode(` ${raw}`));
    this._append(echo);
    if (!line && !answering) return;
    if (!answering) this._remember(line);
    // After adding the line: ArrowUp must start from the line just run, not the one before it.
    this.histIndex = this.history.length;

    this.busy++;
    this.root.classList.add("busy");
    try {
      const result = await this.execute(line);
      if (result && result.clear) this.clear();
      const lines = (result && result.lines) || [];
      for (const l of lines) this._append(this._outputNode(l));
      if (result && result.confirm) this._setConfirming(true);
    } catch (err) {
      const msg = err && err.message ? err.message : String(err);
      this._append(this._lineNode(msg, "lvl-error"));
    } finally {
      this.busy--;
      if (this.busy <= 0) {
        this.busy = 0;
        this.root.classList.remove("busy");
      }
    }
  }
}
