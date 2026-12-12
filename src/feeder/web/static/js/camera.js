// Camera view: MJPEG stream with overlay, snapshot and fullscreen buttons.

const STREAM_URL = "/stream.mjpg";
const SNAPSHOT_URL = "/snapshot.jpg";
const BACKOFF_S = [1, 2, 5, 10];

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function setText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

function pad(n) {
  return String(n).padStart(2, "0");
}

function snapshotName(d = new Date()) {
  return (
    `feeder-${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}` +
    `-${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}.jpg`
  );
}

export class CameraView {
  constructor(root, { onGallery, onStats } = {}) {
    this.root = root;
    this._onGallery = onGallery;
    this._onStats = onStats;
    this._loaded = false;
    this._failed = false;
    this._streaming = false; // src is currently set
    this._retry = 0;
    this._retryTimer = null;
    this._camState = undefined;
    this._errTimer = null;
    this._build();
    document.addEventListener("visibilitychange", () => this._onVisibility());
    // Browsers differ in firing "load" for multipart MJPEG: also treat the first decoded
    // frame (naturalWidth > 0) as loaded, so the overlay never hides a live picture.
    this._poll = setInterval(() => this._checkLoaded(), 500);
    this._startStream();
  }

  // Reconnect the stream now, e.g. after the server came back (a dropped MJPEG
  // connection does not always fire "error").
  restart() {
    this._retry = 0;
    this._failed = false;
    this._startStream();
  }

  _checkLoaded() {
    if (this._streaming && !this._loaded && this.img.naturalWidth > 0) this._onLoad();
  }

  _build() {
    this.root.textContent = "";
    this.root.classList.add("camera-root");

    this.frame = el("div", "frame");
    this.img = el("img", "stream");
    this.img.alt = "Camera stream";
    this.img.decoding = "async";
    this.img.addEventListener("load", () => this._onLoad());
    this.img.addEventListener("error", () => this._onError());
    this.overlay = el("div", "overlay", "Connecting to camera...");
    this.frame.append(this.img, this.overlay);

    this.toolbar = el("div", "toolbar");
    this.snapBtn = el("button", "btn", "Snapshot");
    this.snapBtn.type = "button";
    this.snapBtn.addEventListener("click", () => this._snapshot());
    this.fsBtn = el("button", "btn", "Fullscreen");
    this.fsBtn.type = "button";
    this.fsBtn.addEventListener("click", () => this._toggleFullscreen());
    this.galleryBtn = el("button", "btn", "Captures");
    this.galleryBtn.type = "button";
    this.galleryBtn.addEventListener("click", () => this._onGallery && this._onGallery("all"));
    this.galleryBtn.hidden = !this._onGallery;
    this.birdsBtn = el("button", "btn", "Birds");
    this.birdsBtn.type = "button";
    this.birdsBtn.addEventListener("click", () => this._onGallery && this._onGallery("birds"));
    this.birdsBtn.hidden = !this._onGallery;
    this.statsBtn = el("button", "btn", "Stats");
    this.statsBtn.type = "button";
    this.statsBtn.addEventListener("click", () => this._onStats && this._onStats());
    this.statsBtn.hidden = !this._onStats;
    this.info = el("span", "info muted");
    this.msg = el("span", "msg lvl-error");
    this.msg.hidden = true;
    this.toolbar.append(this.snapBtn, this.fsBtn, this.galleryBtn, this.birdsBtn, this.statsBtn, this.msg, this.info);

    this.root.append(this.frame, this.toolbar);

    if (!this._fsSupported()) this.fsBtn.hidden = true;
    const onFs = () => setText(this.fsBtn, this._fsElement() ? "Exit fullscreen" : "Fullscreen");
    document.addEventListener("fullscreenchange", onFs);
    document.addEventListener("webkitfullscreenchange", onFs);
  }

  // ---- state from the server ----

  update(cameraState) {
    this._camState = cameraState;
    const cs = cameraState;
    if (cs && cs.enabled !== false) {
      const parts = [];
      if (typeof cs.fps === "number") parts.push(`${Math.round(cs.fps)} fps`);
      if (Array.isArray(cs.lores_size) && cs.lores_size.length === 2) {
        parts.push(`${cs.lores_size[0]}×${cs.lores_size[1]}`);
      }
      if (typeof cs.viewers === "number") {
        parts.push(`${cs.viewers} ${cs.viewers === 1 ? "viewer" : "viewers"}`);
      }
      setText(this.info, parts.join(" · "));
    } else {
      setText(this.info, "");
    }
    const unavailable = cs && (cs.enabled === false || cs.running === false);
    this.snapBtn.disabled = !!unavailable;
    this._renderOverlay();
    // Camera came back after being unavailable: try the stream now.
    if (!unavailable && this._failed && !this._retryTimer && !document.hidden) {
      this._retry = 0;
      this._startStream();
    }
  }

  _renderOverlay() {
    const cs = this._camState;
    let text = null;
    if (cs && cs.enabled === false) {
      text = "Camera disabled";
    } else if (cs && cs.running === false) {
      text = cs.last_error ? `Camera not running\n${cs.last_error}` : "Camera not running";
    } else if (this._failed) {
      text = "Camera stream lost, retrying...";
    } else if (!this._loaded) {
      text = document.hidden ? "Paused" : "Connecting to camera...";
    }
    if (text === null) {
      this.overlay.hidden = true;
    } else {
      this.overlay.hidden = false;
      setText(this.overlay, text);
    }
  }

  // ---- stream handling ----

  _startStream() {
    clearTimeout(this._retryTimer);
    this._retryTimer = null;
    if (document.hidden) return;
    const cs = this._camState;
    if (cs && cs.enabled === false) return; // nothing to connect to
    this._loaded = false;
    this._streaming = true;
    this.img.src = `${STREAM_URL}?t=${Date.now()}`;
    this._renderOverlay();
  }

  _stopStream() {
    clearTimeout(this._retryTimer);
    this._retryTimer = null;
    this._streaming = false;
    this._loaded = false;
    this.img.removeAttribute("src");
  }

  _onLoad() {
    if (!this._streaming) return;
    this._loaded = true;
    this._failed = false;
    this._retry = 0;
    this._renderOverlay();
  }

  _onError() {
    if (!this._streaming) return; // error from removing src
    this._loaded = false;
    this._failed = true;
    this._renderOverlay();
    if (this._retryTimer) return;
    const delay = BACKOFF_S[Math.min(this._retry, BACKOFF_S.length - 1)] * 1000;
    this._retry++;
    this._retryTimer = setTimeout(() => {
      this._retryTimer = null;
      this._startStream();
    }, delay);
  }

  _onVisibility() {
    if (document.hidden) {
      this._stopStream();
      this._renderOverlay();
    } else {
      this._retry = 0;
      this._failed = false;
      this._startStream();
    }
  }

  // ---- toolbar actions ----

  _flash(text) {
    setText(this.msg, text);
    this.msg.hidden = false;
    clearTimeout(this._errTimer);
    this._errTimer = setTimeout(() => {
      this.msg.hidden = true;
    }, 4000);
  }

  async _snapshot() {
    this.snapBtn.disabled = true;
    try {
      const resp = await fetch(`${SNAPSHOT_URL}?t=${Date.now()}`, { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = snapshotName();
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    } catch (err) {
      this._flash(`Snapshot failed: ${err && err.message ? err.message : err}`);
    } finally {
      const cs = this._camState;
      this.snapBtn.disabled = !!(cs && (cs.enabled === false || cs.running === false));
    }
  }

  _fsElement() {
    return document.fullscreenElement || document.webkitFullscreenElement || null;
  }

  _fsSupported() {
    return !!(this.frame.requestFullscreen || this.frame.webkitRequestFullscreen);
  }

  _toggleFullscreen() {
    try {
      if (this._fsElement()) {
        const exit = document.exitFullscreen || document.webkitExitFullscreen;
        const p = exit && exit.call(document);
        if (p && p.catch) p.catch(() => {});
      } else {
        const req = this.frame.requestFullscreen || this.frame.webkitRequestFullscreen;
        const p = req.call(this.frame);
        if (p && p.catch) p.catch((e) => this._flash(`Fullscreen failed: ${e.message || e}`));
      }
    } catch (e) {
      this._flash(`Fullscreen failed: ${e.message || e}`);
    }
  }
}
