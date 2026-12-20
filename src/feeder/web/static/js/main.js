// Wires the page together: socket -> components, component actions -> console commands.
import { CameraView } from "./camera.js";
import { Gallery } from "./gallery.js";
import { Stats } from "./stats.js";
import { StatusPanel } from "./status.js";
import { Terminal } from "./terminal.js";
import { FeederSocket } from "./ws.js";

const socket = new FeederSocket();

const terminal = new Terminal(document.getElementById("terminal"), {
  execute: (line) => socket.execute(line),
});

const status = new StatusPanel(document.getElementById("status"), {
  onAction: (action) => {
    if (action === "feed") {
      if (window.confirm("Dispense one extra portion now?")) terminal.run("cmd spin");
    } else if (action === "stop") {
      terminal.run("cmd stop");
    }
  },
});

const gallery = new Gallery();
const stats = new Stats();
const camera = new CameraView(document.getElementById("camera"), {
  onStats: () => stats.open(),
  onGallery: (filter) => gallery.open({ filter }),
});

const conn = document.getElementById("conn");
const connText = document.getElementById("conn-text");
const clocks = document.getElementById("clocks");

function render(state) {
  status.render(state);
  camera.update(state.camera);
  renderHeader(state);
}

function renderHeader(state) {
  const link = state.link?.state ?? "disconnected";
  if (socket.connected) {
    conn.dataset.state = link === "connected" ? "open" : "stale";
    connText.textContent = `STM ${link}`;
  }
  const stm = state.stm?.time ?? "--:--:--";
  const pi = state.clock?.raspi ?? "--:--:--";
  const ntp = state.clock?.ntp_synchronized;
  clocks.textContent = "";
  clocks.append(`STM ${stm} | Pi ${pi} | `);
  const ntpEl = document.createElement("span");
  ntpEl.textContent = ntp ? "NTP ok" : "NTP no sync";
  if (!ntp) ntpEl.className = "warn";
  clocks.append(ntpEl);
}

socket.addEventListener("connection", (e) => {
  const { state } = e.detail;
  conn.dataset.state = state;
  connText.textContent = state === "open" ? "connected" : state;
  if (state === "closed") terminal.printSystem("connection lost, reconnecting...", "error");
});

let helloSeen = false;

socket.addEventListener("hello", (e) => {
  const { state, events, commands } = e.detail;
  if (helloSeen) camera.restart(); // reconnected: the server may have restarted
  helloSeen = true;
  terminal.setCompletions(commands);
  terminal.printSystem("connected to the feeder; type `help` for commands", "ok");
  for (const entry of events) terminal.printEvent(entry, { history: true });
  render(state);
});

socket.addEventListener("state", (e) => render(e.detail));
socket.addEventListener("event", (e) => terminal.printEvent(e.detail));
socket.addEventListener("error", (e) => terminal.printSystem(`server: ${e.detail}`, "error"));

socket.connect();
