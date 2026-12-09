// Slate WebSocket state store & REST API client.

export class SlateStore {
  constructor() {
    this.ws = null;
    this.wsOpen = false;
    this.everConnected = false;
    this._reconnectTimer = null;
    this.session = { id: "", title: "Slate" };
    this.device = { connected: false, name: "", width: 1860, height: 2480, shadow: true, events: 0, battery: null, charging: false };
    this.tool = { tool: "pen", color: 0, width: 2.8 };
    this.view = {
      theme: "slate",
      template: "blank",
      rotation: 0,
      dualBoard: false,
      eraserMode: "stroke",
      shapeAssist: false,
      stageHoverDot: true,
      chalkifySlides: false,
      crop: { top: 0, bottom: 0, left: 0, right: 0 },
    };
    this.pageIndex = 0;
    this.pageCount = 1;
    this.pinnedPageIndex = null;
    this.leftPageIndex = null;
    this.page = { id: 1, strokes: [], backdrop: null, bookmark: null, layers: [], aspect: null, canUndo: false, canRedo: false };
    this.prevPage = null;
    this.pages = [this.page];
    this.activeStroke = null;
    this.hover = null;
    this.laserStrokes = [];
    this.activeLaser = null;
    this.kindleCtl = null;
    this.shutdownByUser = false;
    this._unloading = false;
    this._superseded = false;
    this._tabId = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;

    this._listeners = new Map();

    // Immediately drop WebSocket on tab close / BFCache navigation (prevents Firefox lingering sockets)
    const closeOnUnload = () => {
      this._unloading = true;
      clearTimeout(this._reconnectTimer);
      if (this.ws) {
        try { this.ws.close(1000, "pagehide"); } catch {}
        this.ws = null;
        this.wsOpen = false;
      }
    };
    window.addEventListener("pagehide", closeOnUnload);
    window.addEventListener("beforeunload", closeOnUnload);

    // Deduplicate Presenter Studio tabs across ALL browser windows/Spaces (not /stage)
    // so forgotten background/other-window tabs never hold the local server alive after
    // you close your active Slate tab.
    const isStudioTab = location.pathname === "/" || location.pathname === "/index.html";
    if (typeof BroadcastChannel !== "undefined") {
      try {
        this._tabChannel = new BroadcastChannel("slate-studio-tabs");
        this._tabChannel.onmessage = (ev) => {
          const d = ev.data;
          if (!d || d.id === this._tabId) return;
          if (d.type === "slate_shutdown") {
            this.shutdownByUser = true;
            clearTimeout(this._reconnectTimer);
            if (this.ws) {
              try { this.ws.close(1000, "shutdown"); } catch {}
              this.ws = null;
              this.wsOpen = false;
            }
            this.emit("status");
            return;
          }
          if (isStudioTab && d.type === "studio_active") {
            this._superseded = true;
            clearTimeout(this._reconnectTimer);
            if (this.ws) {
              try { this.ws.close(1000, "superseded"); } catch {}
              this.ws = null;
              this.wsOpen = false;
              this.emit("status");
            }
          }
        };
        if (isStudioTab) {
          this._tabChannel.postMessage({ type: "studio_active", id: this._tabId });
        }
      } catch {}
    }

    const resumeIfActive = () => {
      if (document.hidden || this._unloading || this.shutdownByUser) return;
      const wasSuperseded = this._superseded;
      this._superseded = false;
      if (isStudioTab && this._tabChannel && (wasSuperseded || !this.wsOpen)) {
        try { this._tabChannel.postMessage({ type: "studio_active", id: this._tabId }); } catch {}
      }
      if (!this.wsOpen) {
        this._retryDelay = 400;
        this._scheduleProbeReconnect();
      }
    };
    document.addEventListener("visibilitychange", resumeIfActive);
    window.addEventListener("focus", resumeIfActive);
  }

  on(event, fn) {
    if (!this._listeners.has(event)) this._listeners.set(event, new Set());
    this._listeners.get(event).add(fn);
    return () => this._listeners.get(event).delete(fn);
  }

  emit(event, detail) {
    const set = this._listeners.get(event);
    if (!set) return;
    for (const fn of set) fn(detail);
  }

  send(obj) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(obj));
    }
  }

  connect() {
    clearTimeout(this._reconnectTimer);
    if (this.ws && (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws`);
    this.ws = ws;
    ws.onopen = () => {
      this._retryDelay = 800;
      this.wsOpen = true;
      this.everConnected = true;
      this.emit("status");
    };
    ws.onclose = () => {
      if (this.ws !== ws) return;
      this.ws = null;
      this.wsOpen = false;
      this.emit("status");
      this._scheduleProbeReconnect();
    };
    ws.onerror = () => {
      // Let onclose drive the HTTP-probe reconnect cleanly
    };
    ws.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      this._handle(msg);
    };
  }

  // Probe plain HTTP /health before opening a WebSocket on reconnect.
  // Avoids Firefox's per-origin failed-WebSocket penalty (network.websocket.delay-failed-reconnects),
  // which otherwise stalls ALL tabs to 127.0.0.1:9877 in "Connecting..." for 10-60s!
  _scheduleProbeReconnect() {
    clearTimeout(this._reconnectTimer);
    if (this.shutdownByUser || this._unloading || this._superseded) return;
    const base = this._retryDelay || 800;
    const delay = document.hidden ? Math.max(base, 3000) : base;
    this._retryDelay = Math.min(4000, Math.round(base * 1.4));
    this._reconnectTimer = setTimeout(async () => {
      try {
        const ctrl = new AbortController();
        const t = setTimeout(() => ctrl.abort(), 1500);
        const r = await fetch("/health", { cache: "no-store", signal: ctrl.signal });
        clearTimeout(t);
        if (r.ok) {
          this.connect();
          return;
        }
      } catch {}
      this._scheduleProbeReconnect();
    }, delay);
  }

  _syncCurrentIntoPages() {
    if (this.pages[this.pageIndex]) {
      this.pages[this.pageIndex] = this.page;
    }
  }

  _handle(msg) {
    switch (msg.type) {
      case "snapshot":
        this.session = msg.session || this.session;
        this.device = msg.device || this.device;
        this.tool = msg.tool || this.tool;
        this.view = { ...this.view, ...(msg.view || {}) };
        this.pageIndex = msg.pageIndex || 0;
        this.pageCount = msg.pageCount || 1;
        this.pinnedPageIndex = msg.pinnedPageIndex ?? null;
        this.leftPageIndex = msg.leftPageIndex ?? null;
        this.page = msg.page;
        this.prevPage = msg.prevPage || null;
        this.pages = msg.pages || [this.page];
        this.activeStroke = msg.activeStroke || null;
        this.laserStrokes = [];
        this.activeLaser = null;
        if (msg.kindleCtl) this.kindleCtl = msg.kindleCtl;
        this.emit("snapshot");
        break;
      case "kindle_ctl":
        this.kindleCtl = msg.ctl;
        this.emit("kindle_ctl", msg.ctl);
        break;
      case "log_line":
        this.emit("log_line", msg.entry);
        break;
      case "device":
        this.device = msg.device;
        this.emit("device");
        break;
      case "tool":
        this.tool = msg.tool;
        this.emit("tool");
        break;
      case "view":
        this.view = { ...this.view, ...(msg.view || {}) };
        this.emit("view");
        break;
      case "stroke_start":
        this.activeStroke = msg.stroke;
        if (typeof msg.pageAspect === "number" && msg.pageAspect > 0) {
          this.page.aspect = msg.pageAspect;
          this._syncCurrentIntoPages();
        }
        this.hover = null;
        if (this.activeLaser) {
          this.activeLaser.releasedAt = performance.now();
          this.activeLaser = null;
        }
        this.emit("stroke_start", msg.stroke);
        break;
      case "stroke_pt":
        if (this.activeStroke && this.activeStroke.id === msg.id) {
          this.activeStroke.points.push(msg.pt);
          this.emit("stroke_pt", this.activeStroke);
        }
        break;
      case "stroke_end": {
        let finished = null;
        if (this.activeStroke && this.activeStroke.id === msg.id) {
          finished = this.activeStroke;
          this.page.strokes.push(finished);
          this.activeStroke = null;
          this._syncCurrentIntoPages();
        }
        if (typeof msg.pageAspect === "number" && msg.pageAspect > 0) {
          this.page.aspect = msg.pageAspect;
          this._syncCurrentIntoPages();
        }
        this.page.canUndo = !!msg.canUndo;
        this.page.canRedo = !!msg.canRedo;
        this.emit("stroke_end", finished);
        break;
      }
      case "erase_strokes": {
        const drop = new Set(msg.ids || []);
        this.page.strokes = this.page.strokes.filter(s => !drop.has(s.id));
        this._syncCurrentIntoPages();
        this.emit("ink_dirty");
        break;
      }
      case "strokes_replaced":
        this.page.strokes = msg.strokes || [];
        this._syncCurrentIntoPages();
        this.emit("ink_dirty");
        break;
      case "history":
        if (typeof msg.pageAspect === "number" && msg.pageAspect > 0) {
          this.page.aspect = msg.pageAspect;
          this._syncCurrentIntoPages();
        }
        this.page.canUndo = !!msg.canUndo;
        this.page.canRedo = !!msg.canRedo;
        this.emit("history");
        break;
      case "page_state":
        this.pageIndex = msg.pageIndex;
        this.pageCount = msg.pageCount;
        this.pinnedPageIndex = msg.pinnedPageIndex ?? null;
        this.leftPageIndex = msg.leftPageIndex ?? null;
        this.page = msg.page;
        this.prevPage = msg.prevPage || null;
        if (msg.pages) this.pages = msg.pages;
        this.activeStroke = null;
        this.laserStrokes = [];
        this.activeLaser = null;
        this.emit("page_state", { slideDir: msg.slideDir || 0, reason: msg.reason || "" });
        break;
      case "hover": {
        const now = performance.now();
        this.hover = { x: msg.x, y: msg.y, eraser: !!msg.eraser, laser: !!msg.laser, ts: now };
        if (msg.laser && msg.laserDraw) {
          if (msg.laserPhase === "start" || !this.activeLaser) {
            const st = { points: [[msg.x, msg.y]], releasedAt: null };
            this.laserStrokes.push(st);
            if (this.laserStrokes.length > 12) this.laserStrokes.shift();
            this.activeLaser = st;
          } else {
            const pts = this.activeLaser.points;
            const last = pts[pts.length - 1];
            const dx = msg.x - last[0];
            const dy = msg.y - last[1];
            if (dx * dx + dy * dy >= 0.0000035 && pts.length < 8192) {
              pts.push([msg.x, msg.y]);
            }
          }
        } else if (!msg.laser && this.activeLaser) {
          this.activeLaser.releasedAt = now;
          this.activeLaser = null;
        }
        break;
      }
      case "laser_end":
        if (this.activeLaser) {
          this.activeLaser.releasedAt = performance.now();
          this.activeLaser = null;
        }
        break;
      case "hover_leave":
        this.hover = null;
        if (this.activeLaser) {
          this.activeLaser.releasedAt = performance.now();
          this.activeLaser = null;
        }
        break;
    }
  }

  // REST helpers
  async listSessions() {
    const r = await fetch("/api/sessions");
    return r.json();
  }
  async createSession(title = "") {
    const r = await fetch("/api/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
    return r.json();
  }
  async loadSession(id) {
    const r = await fetch(`/api/sessions/${encodeURIComponent(id)}/load`, { method: "POST" });
    return r.json();
  }
  async renameSession(id, title) {
    const r = await fetch(`/api/sessions/${encodeURIComponent(id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
    return r.json();
  }
  async deleteSession(id) {
    const r = await fetch(`/api/sessions/${encodeURIComponent(id)}`, { method: "DELETE" });
    return r.json();
  }
  async uploadSlide(file) {
    const r = await fetch("/api/upload-slide", {
      method: "POST",
      headers: { "X-Filename": file.name || "slide.png" },
      body: file,
    });
    return r.json();
  }
  async uploadPdf(file) {
    const r = await fetch("/api/upload-pdf", {
      method: "POST",
      headers: { "X-Filename": file.name || "slides.pdf" },
      body: file,
    });
    return r.json();
  }
  async uploadLayer(blob, filename = "snippet.png") {
    const r = await fetch("/api/upload-layer", {
      method: "POST",
      headers: { "X-Filename": filename },
      body: blob,
    });
    return r.json();
  }
  async discoverKindle() {
    const r = await fetch("/api/kindle/discover", { method: "POST" });
    return r.json();
  }
  async saveKindleConfig(cfg) {
    const r = await fetch("/api/kindle/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(cfg),
    });
    return r.json();
  }
  async connectKindle(cfg = null) {
    const r = await fetch("/api/kindle/connect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: cfg ? JSON.stringify(cfg) : "{}",
    });
    return r.json();
  }
  async disconnectKindle() {
    const r = await fetch("/api/kindle/disconnect", { method: "POST" });
    return r.json();
  }
  async updateSlate() {
    const r = await fetch("/api/kindle/update", { method: "POST" });
    return r.json();
  }
  async fetchLogs() {
    const r = await fetch("/api/logs");
    return r.json();
  }
  async shutdownServer() {
    this.shutdownByUser = true;
    clearTimeout(this._reconnectTimer);
    if (this._tabChannel) {
      try { this._tabChannel.postMessage({ type: "slate_shutdown", id: this._tabId }); } catch {}
    }
    try {
      await fetch("/api/shutdown", { method: "POST" });
    } catch {}
    if (this.ws) {
      try { this.ws.close(1000, "shutdown"); } catch {}
      this.ws = null;
      this.wsOpen = false;
    }
    this.emit("status");
  }
}
