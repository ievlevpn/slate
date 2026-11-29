// Slate BoardView: renders Single & Dual-Board Sliding Blackboards,
// per-page slide backdrops, safe-margin crop guides, and 60 FPS laser/hover FX.

import {
  boardToNorm,
  drawStroke,
  getTheme,
  normToBoard,
  recognizeShape,
  renderPageBackground,
} from "./ink_engine.js";

export class BoardView {
  constructor(store, opts = {}) {
    this.store = store;
    this.isStage = !!opts.isStage;
    this.onToast = opts.onToast || (() => {});

    this.wrapEl = document.getElementById("boards-wrap");
    this.refPaneEl = document.getElementById("ref-pane");
    this.livePaneEl = document.getElementById("live-pane");
    this.refTagEl = document.getElementById("ref-tag");
    this.liveTagEl = document.getElementById("live-tag");

    this.ref = {
      bg: document.getElementById("ref-bg"),
      ink: document.getElementById("ref-ink"),
    };
    this.ref.bgCtx = this.ref.bg.getContext("2d");
    this.ref.inkCtx = this.ref.ink.getContext("2d");

    this.live = {
      bg: document.getElementById("live-bg"),
      ink: document.getElementById("live-ink"),
      fx: document.getElementById("live-fx"),
    };
    this.live.bgCtx = this.live.bg.getContext("2d");
    this.live.inkCtx = this.live.ink.getContext("2d");
    this.live.fxCtx = this.live.fx.getContext("2d");

    this.boardW = 800;
    this.boardH = 600;
    this.dpr = Math.min(window.devicePixelRatio || 1, 2.5);
    this.presentation = this.isStage;
    this._imageCache = new Map();
    this._localDown = false;
    this._laserKeyHeld = false;
    this._lastRenderedStrokeLen = 0;

    this._bindEvents();
    this._bindStore();
    this.resize();
    requestAnimationFrame((t) => this._renderFx(t));
  }

  effectiveAspect() {
    const dw = Math.max(1, this.store.device.width || 1860);
    const dh = Math.max(1, this.store.device.height || 2480);
    const rot = this.store.view.rotation || 0;
    return (rot % 2 === 1) ? (dh / dw) : (dw / dh);
  }

  isDualVisible() {
    return !!this.store.view.dualBoard;
  }

  _getBackdropImage(url) {
    if (!url) return null;
    if (this._imageCache.has(url)) return this._imageCache.get(url);
    const img = new Image();
    img.crossOrigin = "anonymous";
    img.onload = () => {
      this.renderBackgrounds();
    };
    img.src = url;
    this._imageCache.set(url, img);
    return img;
  }

  resize() {
    this.dpr = Math.min(window.devicePixelRatio || 1, 2.5);
    const dual = this.isDualVisible();
    document.body.classList.toggle("dual-active", dual);
    this.refPaneEl.classList.toggle("hidden", !dual);

    const padX = (this.presentation || this.isStage) ? 0 : 44;
    const padY = (this.presentation || this.isStage) ? 0 : 138;
    const gap = dual ? ((this.presentation || this.isStage) ? 2 : 12) : 0;

    const availW = Math.max(260, window.innerWidth - padX - gap);
    const availH = Math.max(240, window.innerHeight - padY);
    const aspect = this.effectiveAspect();

    let singleW = dual ? availW / 2 : availW;
    let singleH = singleW / aspect;
    if (singleH > availH) {
      singleH = availH;
      singleW = singleH * aspect;
    }

    this.boardW = Math.max(160, Math.round(singleW));
    this.boardH = Math.max(160, Math.round(singleH));

    for (const pane of [this.refPaneEl, this.livePaneEl]) {
      pane.style.width = `${this.boardW}px`;
      pane.style.height = `${this.boardH}px`;
    }

    const canvases = [this.ref.bg, this.ref.ink, this.live.bg, this.live.ink, this.live.fx];
    for (const c of canvases) {
      c.width = Math.round(this.boardW * this.dpr);
      c.height = Math.round(this.boardH * this.dpr);
    }
    for (const ctx of [this.ref.bgCtx, this.ref.inkCtx, this.live.bgCtx, this.live.inkCtx, this.live.fxCtx]) {
      ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    }

    this.renderAll();
  }

  renderBackgrounds() {
    const { theme, template } = this.store.view;
    const liveImg = this._getBackdropImage(this.store.page?.backdrop);
    renderPageBackground(this.live.bgCtx, this.boardW, this.boardH, theme, template, liveImg);

    if (this.isDualVisible()) {
      const refPage = this.store.prevPage;
      const refImg = this._getBackdropImage(refPage?.backdrop);
      renderPageBackground(this.ref.bgCtx, this.boardW, this.boardH, theme, template, refImg);
      if (this.refTagEl) {
        this.refTagEl.textContent = refPage
          ? `Previous · Page ${this.store.pageIndex}`
          : "Previous · Blank";
      }
    }
    if (this.liveTagEl) {
      this.liveTagEl.textContent = `Live · Page ${this.store.pageIndex + 1}`;
    }
  }

  renderInk() {
    const rot = this.store.view.rotation || 0;
    const theme = this.store.view.theme;

    const drawLayered = (ctx, strokes, active) => {
      // Pass 1: Highlighters always underneath ink (natural paper/chalk feel)
      for (const s of strokes) {
        if (s.tool === "highlighter") drawStroke(ctx, s, rot, this.boardW, this.boardH, theme);
      }
      if (active && active.tool === "highlighter") {
        drawStroke(ctx, active, rot, this.boardW, this.boardH, theme);
      }
      // Pass 2: Pen, Marker, Pencil crisply on top
      for (const s of strokes) {
        if (s.tool !== "highlighter") drawStroke(ctx, s, rot, this.boardW, this.boardH, theme);
      }
      if (active && active.tool !== "highlighter") {
        drawStroke(ctx, active, rot, this.boardW, this.boardH, theme);
      }
    };

    // Live board
    this.live.inkCtx.clearRect(0, 0, this.boardW, this.boardH);
    drawLayered(this.live.inkCtx, this.store.page?.strokes || [], this.store.activeStroke);

    // Reference previous board (in Dual-Board mode)
    if (this.isDualVisible()) {
      this.ref.inkCtx.clearRect(0, 0, this.boardW, this.boardH);
      if (this.store.prevPage) {
        drawLayered(this.ref.inkCtx, this.store.prevPage.strokes || [], null);
      }
    }
  }

  renderAll() {
    this.renderBackgrounds();
    this.renderInk();
  }

  animateSlide(dir) {
    if (!dir) return;
    this.wrapEl.classList.remove("anim-next", "anim-prev");
    void this.wrapEl.offsetWidth;
    this.wrapEl.classList.add(dir > 0 ? "anim-next" : "anim-prev");
  }

  _renderCropOverlay(ctx) {
    if (this.isStage || this.presentation) return;
    const crop = this.store.view.crop;
    if (!crop) return;
    const { top = 0, bottom = 0, left = 0, right = 0 } = crop;
    if (top <= 0 && bottom <= 0 && left <= 0 && right <= 0) return;

    const rot = this.store.view.rotation || 0;
    const [x0, y0] = normToBoard(left, top, rot, this.boardW, this.boardH);
    const [x1, y1] = normToBoard(1 - right, 1 - bottom, rot, this.boardW, this.boardH);
    const minX = Math.min(x0, x1), maxX = Math.max(x0, x1);
    const minY = Math.min(y0, y1), maxY = Math.max(y0, y1);

    ctx.save();
    ctx.fillStyle = "rgba(248, 113, 113, 0.11)";
    ctx.fillRect(0, 0, this.boardW, minY);
    ctx.fillRect(0, maxY, this.boardW, this.boardH - maxY);
    ctx.fillRect(0, minY, minX, maxY - minY);
    ctx.fillRect(maxX, minY, this.boardW - maxX, maxY - minY);

    ctx.strokeStyle = "rgba(248, 113, 113, 0.55)";
    ctx.lineWidth = 1;
    ctx.setLineDash([5, 4]);
    ctx.strokeRect(minX + 0.5, minY + 0.5, maxX - minX - 1, maxY - minY - 1);
    ctx.restore();
  }

  _renderFx(now) {
    const ctx = this.live.fxCtx;
    ctx.clearRect(0, 0, this.boardW, this.boardH);

    this._renderCropOverlay(ctx);

    const rot = this.store.view.rotation || 0;
    const theme = getTheme(this.store.view.theme);
    const TRAIL_MS = 480;
    this.store.laserTrail = this.store.laserTrail.filter(pt => now - pt.ts < TRAIL_MS);

    if (this.store.laserTrail.length > 1) {
      ctx.save();
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      for (let i = 1; i < this.store.laserTrail.length; i++) {
        const a = this.store.laserTrail[i - 1];
        const b = this.store.laserTrail[i];
        const life = Math.max(0, 1 - (now - b.ts) / TRAIL_MS);
        const [ax, ay] = normToBoard(a.x, a.y, rot, this.boardW, this.boardH);
        const [bx, by] = normToBoard(b.x, b.y, rot, this.boardW, this.boardH);
        ctx.strokeStyle = `rgba(255, 45, 85, ${(life * 0.36).toFixed(3)})`;
        ctx.lineWidth = 4 + life * 10;
        ctx.beginPath();
        ctx.moveTo(ax, ay);
        ctx.lineTo(bx, by);
        ctx.stroke();

        ctx.strokeStyle = `rgba(255, 224, 230, ${(life * 0.92).toFixed(3)})`;
        ctx.lineWidth = 1.5 + life * 2.8;
        ctx.beginPath();
        ctx.moveTo(ax, ay);
        ctx.lineTo(bx, by);
        ctx.stroke();
      }
      ctx.restore();
    }

    const h = this.store.hover;
    if (h && now - h.ts < 2500) {
      const [hx, hy] = normToBoard(h.x, h.y, rot, this.boardW, this.boardH);
      ctx.save();
      if (h.laser) {
        const glow = ctx.createRadialGradient(hx, hy, 2, hx, hy, 23);
        glow.addColorStop(0, "rgba(255, 255, 255, 0.98)");
        glow.addColorStop(0.28, "rgba(255, 45, 85, 0.92)");
        glow.addColorStop(0.65, "rgba(255, 45, 85, 0.24)");
        glow.addColorStop(1, "rgba(255, 45, 85, 0)");
        ctx.fillStyle = glow;
        ctx.beginPath();
        ctx.arc(hx, hy, 23, 0, Math.PI * 2);
        ctx.fill();
      } else if (h.eraser) {
        const r = Math.max(10, 0.018 * Math.min(this.boardW, this.boardH));
        ctx.strokeStyle = theme.hoverRing;
        ctx.fillStyle = "rgba(248, 113, 113, 0.14)";
        ctx.lineWidth = 1.5;
        ctx.setLineDash([4, 3]);
        ctx.beginPath();
        ctx.arc(hx, hy, r, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
      } else if (!this.isStage || this.store.view.stageHoverDot) {
        ctx.strokeStyle = theme.hoverRing;
        ctx.lineWidth = 1.35;
        ctx.beginPath();
        ctx.arc(hx, hy, 6.2, 0, Math.PI * 2);
        ctx.stroke();
        ctx.fillStyle = theme.palette[(this.store.tool.color || 0) % 5];
        ctx.beginPath();
        ctx.arc(hx, hy, 2.2, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
    }

    requestAnimationFrame((t) => this._renderFx(t));
  }

  _bindStore() {
    let prevAspect = this.effectiveAspect();
    let prevDual = this.isDualVisible();

    const syncLayout = () => {
      const a = this.effectiveAspect();
      const d = this.isDualVisible();
      if (Math.abs(a - prevAspect) > 0.005 || d !== prevDual) {
        prevAspect = a;
        prevDual = d;
        this.resize();
      } else {
        this.renderAll();
      }
    };

    this.store.on("snapshot", () => {
      document.body.dataset.theme = this.store.view.theme;
      prevAspect = this.effectiveAspect();
      prevDual = this.isDualVisible();
      this.resize();
    });

    this.store.on("device", syncLayout);
    this.store.on("view", () => {
      document.body.dataset.theme = this.store.view.theme;
      syncLayout();
    });

    this.store.on("stroke_start", () => this.renderInk());
    this.store.on("stroke_pt", () => this.renderInk());
    this.store.on("ink_dirty", () => this.renderInk());

    this.store.on("stroke_end", (finished) => {
      this.renderInk();
      // Shape Assist runs on Presenter Studio (so /stage receives the canonical snapped stroke)
      if (!this.isStage && this.store.view.shapeAssist && finished && finished.tool === "pen" && !finished.snapped) {
        const shape = recognizeShape(finished.points);
        if (shape) {
          this.store.send({ type: "snap_stroke", id: finished.id, points: shape.points });
          this.onToast(`Snapped ${shape.kind}`);
        }
      }
    });

    this.store.on("page_state", ({ slideDir }) => {
      this.renderAll();
      if (slideDir) this.animateSlide(slideDir);
    });
  }

  _bindEvents() {
    window.addEventListener("resize", () => this.resize());
    if (this.isStage) return;

    const canvas = this.live.ink;
    canvas.addEventListener("pointerdown", (e) => {
      if (e.button === 2) return;
      canvas.setPointerCapture(e.pointerId);
      const rect = canvas.getBoundingClientRect();
      const [nx, ny] = boardToNorm(e.clientX - rect.left, e.clientY - rect.top, this.store.view.rotation || 0, this.boardW, this.boardH);
      if (this._laserKeyHeld) {
        this.store.send({ type: "local_pen", phase: "near", x: nx, y: ny, laser: true });
        return;
      }
      this._localDown = true;
      const p = e.pressure > 0 && e.pointerType !== "mouse" ? e.pressure : 0.65;
      this.store.send({
        type: "local_pen",
        phase: "down",
        x: nx,
        y: ny,
        p,
        eraser: e.buttons === 32 || this.store.tool.tool === "eraser",
      });
    });

    canvas.addEventListener("pointermove", (e) => {
      const rect = canvas.getBoundingClientRect();
      const [nx, ny] = boardToNorm(e.clientX - rect.left, e.clientY - rect.top, this.store.view.rotation || 0, this.boardW, this.boardH);
      if (this._laserKeyHeld || e.buttons === 2) {
        this.store.send({ type: "local_pen", phase: "near", x: nx, y: ny, laser: true });
        return;
      }
      if (!this._localDown) return;
      const p = e.pressure > 0 && e.pointerType !== "mouse" ? e.pressure : 0.65;
      this.store.send({
        type: "local_pen",
        phase: "move",
        x: nx,
        y: ny,
        p,
        eraser: e.buttons === 32 || this.store.tool.tool === "eraser",
      });
    });

    const endLocal = () => {
      if (!this._localDown) return;
      this._localDown = false;
      this.store.send({ type: "local_pen", phase: "up" });
    };
    canvas.addEventListener("pointerup", endLocal);
    canvas.addEventListener("pointercancel", endLocal);
    canvas.addEventListener("contextmenu", (e) => e.preventDefault());
  }

  setLaserKey(held) {
    this._laserKeyHeld = held;
    if (!held) this.store.send({ type: "local_pen", phase: "leave" });
  }
}
