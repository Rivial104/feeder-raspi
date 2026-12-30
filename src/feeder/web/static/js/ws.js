// WebSocket client for /ws with automatic reconnect. Protocol: src/feeder/web/ws.py.
//
// Events (CustomEvent, data in `detail`):
//   "connection"  {state: "connecting" | "open" | "closed"}
//   "hello"       {state, events, commands}
//   "state"       full state object
//   "event"       one log entry {ts, level, source, message, actor}
//   "error"       message string from the server

const BACKOFF_S = [0.5, 1, 2, 5, 10];
const COMMAND_TIMEOUT_MS = 10000;

export function defaultUrl(loc = window.location) {
  const scheme = loc.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${loc.host}/ws`;
}

export class FeederSocket extends EventTarget {
  constructor(url = defaultUrl()) {
    super();
    this.url = url;
    this.ws = null;
    this.state = "connecting";
    this.nextId = 1;
    this.pending = new Map(); // id -> {resolve, reject, timer}
    this.attempt = 0;
  }

  connect() {
    this._setState("connecting");
    const ws = new WebSocket(this.url);
    this.ws = ws;
    ws.onopen = () => {
      this.attempt = 0;
      this._setState("open");
    };
    ws.onmessage = (msg) => this._onMessage(msg.data);
    ws.onclose = () => {
      if (this.ws !== ws) return;
      this._setState("closed");
      this._failPending("connection lost");
      const delay = BACKOFF_S[Math.min(this.attempt, BACKOFF_S.length - 1)];
      this.attempt += 1;
      setTimeout(() => this.connect(), delay * 1000);
    };
  }

  get connected() {
    return this.state === "open";
  }

  // Run a console line; resolves with {lines: [{level, text}], clear, confirm}.
  // confirm: the output ends with a y/N question that the next line answers.
  execute(line) {
    if (!this.connected) {
      return Promise.reject(new Error("not connected to the feeder"));
    }
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error("no answer from the feeder"));
      }, COMMAND_TIMEOUT_MS);
      this.pending.set(id, { resolve, reject, timer });
      this.ws.send(JSON.stringify({ type: "console", id, line }));
    });
  }

  _onMessage(raw) {
    let msg;
    try {
      msg = JSON.parse(raw);
    } catch {
      return;
    }
    switch (msg.type) {
      case "hello":
        this._emit("hello", msg);
        break;
      case "state":
        this._emit("state", msg.data);
        break;
      case "event":
        this._emit("event", msg.data);
        break;
      case "console": {
        const entry = this.pending.get(msg.id);
        if (!entry) return;
        this.pending.delete(msg.id);
        clearTimeout(entry.timer);
        entry.resolve({
          lines: msg.lines || [],
          clear: Boolean(msg.clear),
          confirm: Boolean(msg.confirm),
        });
        break;
      }
      case "error":
        this._emit("error", msg.message);
        break;
      default:
        break;
    }
  }

  _failPending(reason) {
    for (const { reject, timer } of this.pending.values()) {
      clearTimeout(timer);
      reject(new Error(reason));
    }
    this.pending.clear();
  }

  _setState(state) {
    this.state = state;
    this._emit("connection", { state });
  }

  _emit(type, detail) {
    this.dispatchEvent(new CustomEvent(type, { detail }));
  }
}
