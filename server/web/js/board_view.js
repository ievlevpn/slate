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
import { onMathJaxReady, renderTexToSvg } from "./tex_svg.js";

export class BoardView {
  constructor(store, opts = {}) {
    this.store = store;
    this.isStage = !!opts.isStage;
    this.onToast = opts.onToast || (() => {});
    this.onEditLayer = opts.onEditLayer || null;

    this.wrapEl = document.getElementById("boards-wrap");
    this.refPaneEl = document.getElementById("ref-pane");
    this.livePaneEl = document.getElementById("live-pane");
    this.refTagEl = document.getElementById("ref-tag");
    this.liveTagEl = document.getElementById("live-tag");
    this.liveLayersEl = document.getElementById("live-layers");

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

    // Offscreen committed-stroke caches split by layer (highlighters underneath ink)
    // so live pen-move frames only draw the active stroke + blit cached layers in O(1).
    this._liveHiCache = document.createElement("canvas");
    this._liveHiCtx = this._liveHiCache.getContext("2d");
    this._liveInkCache = document.createElement("canvas");
    this._liveInkCtx = this._liveInkCache.getContext("2d");
    this._liveCacheDirty = true;
    this._hasLiveHi = false;
    this._hasLiveInk = false;
    this._liveRafId = 0;
    this._fxHadContent = true;

    this.boardW = 800;
    this.boardH = 600;
    this.refW = 800;
    this.refH = 600;
    this.dpr = Math.min(window.devicePixelRatio || 1, 2.5);
    this.presentation = this.isStage;
    this._imageCache = new Map();
    this._texCache = new Map();
    this._localDown = false;
    this._laserKeyHeld = false;

    this._bindEvents();
    this._bindStore();
    onMathJaxReady(() => {
      this._texCache.clear();
      this.renderBackgrounds();
    });
    this.resize();
    requestAnimationFrame((t) => this._renderFx(t));
  }

  pageAspect(page) {
    const rot = this.store.view.rotation || 0;
    if (page && typeof page.aspect === "number" && page.aspect >= 0.35 && page.aspect <= 3.0) {
      return (rot % 2 === 1) ? (1 / page.aspect) : page.aspect;
    }
    const dw = Math.max(1, this.store.device.width || 1860);
    const dh = Math.max(1, this.store.device.height || 2480);
    return (rot % 2 === 1) ? (dh / dw) : (dw / dh);
  }

  effectiveAspect() {
    return this.pageAspect(this.store.page);
  }

  refAspect() {
    return this.pageAspect(this.store.prevPage || this.store.page);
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
    const liveAspect = this.effectiveAspect();
    const refAspect = this.refAspect();

    if (dual) {
      const totalAspect = refAspect + liveAspect;
      const h = Math.min(availH, availW / Math.max(0.2, totalAspect));
      this.boardH = Math.max(160, Math.round(h));
      this.refH = this.boardH;
      this.boardW = Math.max(140, Math.round(h * liveAspect));
      this.refW = Math.max(140, Math.round(h * refAspect));
    } else {
      let singleW = availW;
      let singleH = singleW / liveAspect;
      if (singleH > availH) {
        singleH = availH;
        singleW = singleH * liveAspect;
      }
      this.boardW = Math.max(160, Math.round(singleW));
      this.boardH = Math.max(160, Math.round(singleH));
      this.refW = this.boardW;
      this.refH = this.boardH;
    }

    this.refPaneEl.style.width = `${this.refW}px`;
    this.refPaneEl.style.height = `${this.refH}px`;
    this.livePaneEl.style.width = `${this.boardW}px`;
    this.livePaneEl.style.height = `${this.boardH}px`;

    for (const c of [this.ref.bg, this.ref.ink]) {
      c.width = Math.round(this.refW * this.dpr);
      c.height = Math.round(this.refH * this.dpr);
    }
    for (const c of [
      this.live.bg,
      this.live.ink,
      this.live.fx,
      this._liveHiCache,
      this._liveInkCache,
    ]) {
      c.width = Math.round(this.boardW * this.dpr);
      c.height = Math.round(this.boardH * this.dpr);
    }
    for (const ctx of [
      this.ref.bgCtx,
      this.ref.inkCtx,
      this.live.bgCtx,
      this.live.inkCtx,
      this.live.fxCtx,
      this._liveHiCtx,
      this._liveInkCtx,
    ]) {
      ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    }

    this._liveCacheDirty = true;
    this.renderAll();
  }

  _getTexImage(tex, colorHex) {
    const key = `${colorHex}|${tex}`;
    if (this._texCache.has(key)) return this._texCache.get(key);
    const { svg, ready } = renderTexToSvg(tex, colorHex, 72);
    if (!ready || !svg) return null;
    const img = new Image();
    img.onload = () => this.renderBackgrounds();
    img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
    if (this._texCache.size > 120) this._texCache.clear();
    this._texCache.set(key, img);
    return img;
  }

  _drawLayers(ctx, layers, themeName, boardW = this.boardW, boardH = this.boardH) {
    if (!layers || !layers.length) return;
    const theme = getTheme(themeName);
    for (const ly of layers) {
      let img = null;
      if (ly.kind === "latex" && ly.tex) {
        const col = theme.palette[(ly.color || 0) % theme.palette.length];
        img = this._getTexImage(ly.tex, col);
      } else if (ly.src) {
        img = this._getBackdropImage(ly.src);
      }
      if (img && img.complete && img.naturalWidth > 0) {
        const bx = (ly.x || 0) * boardW;
        const by = (ly.y || 0) * boardH;
        const bw = (ly.w || 0.35) * boardW;
        const bh = (ly.h || 0.2) * boardH;
        // Always preserve exact natural aspect ratio so equations & screenshots are NEVER squashed!
        const scale = Math.min(bw / img.naturalWidth, bh / img.naturalHeight);
        const dw = img.naturalWidth * scale;
        const dh = img.naturalHeight * scale;
        const dx = bx + (bw - dw) * 0.5;
        const dy = by + (bh - dh) * 0.5;
        ctx.save();
        ctx.drawImage(img, dx, dy, dw, dh);
        ctx.restore();
      }
    }
  }

  _syncLayerHandles() {
    if (!this.liveLayersEl || this.isStage) return;
    const layers = this.store.page?.layers || [];
    this.liveLayersEl.innerHTML = "";
    if (!layers.length) return;

    for (const ly of layers) {
      const box = document.createElement("div");
      box.className = "layer-box";
      box.style.left = `${(ly.x || 0) * 100}%`;
      box.style.top = `${(ly.y || 0) * 100}%`;
      box.style.width = `${(ly.w || 0.35) * 100}%`;
      box.style.height = `${(ly.h || 0.2) * 100}%`;

      const del = document.createElement("button");
      del.className = "layer-del";
      del.title = "Remove snippet";
      del.textContent = "×";
      del.addEventListener("pointerdown", (e) => e.stopPropagation());
      del.addEventListener("click", (e) => {
        e.stopPropagation();
        this.store.send({ type: "delete_layer", id: ly.id });
      });

      const grip = document.createElement("div");
      grip.className = "layer-resize";
      grip.title = "Drag to resize";

      const startTransform = (mode, startEv) => {
        if (startEv.detail >= 2 && mode === "move" && ly.kind === "latex") return;
        startEv.stopPropagation();
        startEv.preventDefault();
        const startX = startEv.clientX;
        const startY = startEv.clientY;
        const orig = { x: ly.x || 0, y: ly.y || 0, w: ly.w || 0.35, h: ly.h || 0.2 };
        const aspect = orig.w / Math.max(0.02, orig.h);
        let cur = { ...orig };
        let moved = false;

        const onMove = (ev) => {
          if (!moved && Math.hypot(ev.clientX - startX, ev.clientY - startY) < 2) return;
          moved = true;
          const dx = (ev.clientX - startX) / Math.max(1, this.boardW);
          const dy = (ev.clientY - startY) / Math.max(1, this.boardH);
          if (mode === "move") {
            cur.x = Math.max(-0.1, Math.min(0.95, orig.x + dx));
            cur.y = Math.max(-0.1, Math.min(0.95, orig.y + dy));
          } else {
            cur.w = Math.max(0.06, Math.min(0.96, orig.w + dx));
            cur.h = Math.max(0.04, Math.min(0.96, cur.w / aspect));
          }
          box.style.left = `${cur.x * 100}%`;
          box.style.top = `${cur.y * 100}%`;
          box.style.width = `${cur.w * 100}%`;
          box.style.height = `${cur.h * 100}%`;
          ly.x = cur.x; ly.y = cur.y; ly.w = cur.w; ly.h = cur.h;
          this.renderBackgrounds();
        };
        const onUp = () => {
          window.removeEventListener("pointermove", onMove);
          window.removeEventListener("pointerup", onUp);
          if (moved) {
            this.store.send({ type: "update_layer", id: ly.id, patch: cur });
          }
        };
        window.addEventListener("pointermove", onMove);
        window.addEventListener("pointerup", onUp);
      };

      if (ly.kind === "latex") {
        box.title = "Drag to move · Double-click to edit LaTeX";
        box.addEventListener("dblclick", (e) => {
          e.stopPropagation();
          e.preventDefault();
          if (this.onEditLayer) this.onEditLayer(ly);
        });
      }
      box.addEventListener("pointerdown", (e) => startTransform("move", e));
      grip.addEventListener("pointerdown", (e) => startTransform("resize", e));

      box.append(del, grip);
      this.liveLayersEl.appendChild(box);
    }
  }

  renderBackgrounds() {
    const { theme, template, chalkifySlides } = this.store.view;
    const liveImg = this._getBackdropImage(this.store.page?.backdrop);
    renderPageBackground(this.live.bgCtx, this.boardW, this.boardH, theme, template, liveImg, !!chalkifySlides);
    this._drawLayers(this.live.bgCtx, this.store.page?.layers, theme);

    if (this.isDualVisible()) {
      const refPage = this.store.prevPage;
      const refImg = this._getBackdropImage(refPage?.backdrop);
      renderPageBackground(this.ref.bgCtx, this.refW, this.refH, theme, template, refImg, !!chalkifySlides);
      this._drawLayers(this.ref.bgCtx, refPage?.layers, theme, this.refW, this.refH);
      if (this.refTagEl) {
        const leftIdx = this.store.leftPageIndex;
        const isPinned = this.store.pinnedPageIndex !== null && leftIdx === this.store.pinnedPageIndex;
        if (!refPage || leftIdx === null || leftIdx === undefined) {
          this.refTagEl.textContent = "Previous · Blank";
        } else {
          const bm = refPage.bookmark ? ` · ${refPage.bookmark}` : "";
          this.refTagEl.textContent = isPinned
            ? `Pinned · Page ${leftIdx + 1}${bm}`
            : `Previous · Page ${leftIdx + 1}${bm}`;
        }
      }
    }
    if (this.liveTagEl) {
      const bm = this.store.page?.bookmark ? ` · ${this.store.page.bookmark}` : "";
      this.liveTagEl.textContent = `Live · Page ${this.store.pageIndex + 1}${bm}`;
    }
  }

  _rebuildLiveCache() {
    const rot = this.store.view.rotation || 0;
    const theme = this.store.view.theme;
    const strokes = this.store.page?.strokes || [];

    this._liveHiCtx.save();
    this._liveHiCtx.setTransform(1, 0, 0, 1, 0, 0);
    this._liveHiCtx.clearRect(0, 0, this._liveHiCache.width, this._liveHiCache.height);
    this._liveHiCtx.restore();

    this._liveInkCtx.save();
    this._liveInkCtx.setTransform(1, 0, 0, 1, 0, 0);
    this._liveInkCtx.clearRect(0, 0, this._liveInkCache.width, this._liveInkCache.height);
    this._liveInkCtx.restore();

    this._hasLiveHi = false;
    this._hasLiveInk = false;
    for (const s of strokes) {
      if (s.tool === "highlighter") {
        drawStroke(this._liveHiCtx, s, rot, this.boardW, this.boardH, theme);
        this._hasLiveHi = true;
      } else {
        drawStroke(this._liveInkCtx, s, rot, this.boardW, this.boardH, theme);
        this._hasLiveInk = true;
      }
    }
    this._liveCacheDirty = false;
  }

  _appendCommittedStroke(stroke) {
    if (!stroke || this._liveCacheDirty) {
      this._liveCacheDirty = true;
      return;
    }
    const rot = this.store.view.rotation || 0;
    const theme = this.store.view.theme;
    if (stroke.tool === "highlighter") {
      drawStroke(this._liveHiCtx, stroke, rot, this.boardW, this.boardH, theme);
      this._hasLiveHi = true;
    } else {
      drawStroke(this._liveInkCtx, stroke, rot, this.boardW, this.boardH, theme);
      this._hasLiveInk = true;
    }
  }

  _compositeLive() {
    if (this._liveRafId) {
      cancelAnimationFrame(this._liveRafId);
      this._liveRafId = 0;
    }
    if (this._liveCacheDirty) {
      this._rebuildLiveCache();
    }
    const ctx = this.live.inkCtx;
    const active = this.store.activeStroke;
    const rot = this.store.view.rotation || 0;
    const theme = this.store.view.theme;

    // 1:1 pixel clear & blit under identity transform (no subpixel resampling)
    ctx.save();
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, this.live.ink.width, this.live.ink.height);
    if (this._hasLiveHi) {
      ctx.drawImage(this._liveHiCache, 0, 0);
    }
    ctx.restore();

    // Active highlighter sits beneath committed ink
    if (active && active.tool === "highlighter") {
      drawStroke(ctx, active, rot, this.boardW, this.boardH, theme);
    }

    if (this._hasLiveInk) {
      ctx.save();
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.drawImage(this._liveInkCache, 0, 0);
      ctx.restore();
    }

    // Active pen/marker/pencil sits crisply on top
    if (active && active.tool !== "highlighter") {
      drawStroke(ctx, active, rot, this.boardW, this.boardH, theme);
    }
  }

  scheduleLiveComposite() {
    if (this._liveRafId) return;
    this._liveRafId = requestAnimationFrame(() => {
      this._liveRafId = 0;
      this._compositeLive();
    });
  }

  renderRefInk() {
    if (!this.isDualVisible()) return;
    const rot = this.store.view.rotation || 0;
    const theme = this.store.view.theme;
    const ctx = this.ref.inkCtx;
    ctx.save();
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, this.ref.ink.width, this.ref.ink.height);
    ctx.restore();
    const strokes = this.store.prevPage?.strokes || [];
    for (const s of strokes) {
      if (s.tool === "highlighter") drawStroke(ctx, s, rot, this.refW, this.refH, theme);
    }
    for (const s of strokes) {
      if (s.tool !== "highlighter") drawStroke(ctx, s, rot, this.refW, this.refH, theme);
    }
  }

  renderInk() {
    this._liveCacheDirty = true;
    this._compositeLive();
    this.renderRefInk();
  }

  renderAll() {
    this.renderBackgrounds();
    this.renderInk();
    this._syncLayerHandles();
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

  _hasCropOverlay() {
    if (this.isStage || this.presentation) return false;
    const crop = this.store.view.crop;
    if (!crop) return false;
    return (crop.top || 0) > 0 || (crop.bottom || 0) > 0 || (crop.left || 0) > 0 || (crop.right || 0) > 0;
  }

  _renderFx(now) {
    const TRAIL_MS = 320;
    if (this.store.laserTrail.length > 0) {
      this.store.laserTrail = this.store.laserTrail.filter(pt => now - pt.ts < TRAIL_MS);
    }
    const h = this.store.hover;
    const hasHover = !!(h && now - h.ts < 2500);
    const hasTrail = this.store.laserTrail.length > 1;
    const hasCrop = this._hasCropOverlay();

    if (!hasHover && !hasTrail && !hasCrop) {
      if (this._fxHadContent) {
        this.live.fxCtx.clearRect(0, 0, this.boardW, this.boardH);
        this._fxHadContent = false;
      }
      requestAnimationFrame((t) => this._renderFx(t));
      return;
    }

    const ctx = this.live.fxCtx;
    ctx.clearRect(0, 0, this.boardW, this.boardH);
    this._fxHadContent = true;

    if (hasCrop) this._renderCropOverlay(ctx);

    const rot = this.store.view.rotation || 0;
    const theme = getTheme(this.store.view.theme);

    if (hasTrail) {
      ctx.save();
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      for (let i = 1; i < this.store.laserTrail.length; i++) {
        const a = this.store.laserTrail[i - 1];
        const b = this.store.laserTrail[i];
        const life = Math.max(0, 1 - (now - b.ts) / TRAIL_MS);
        const [ax, ay] = normToBoard(a.x, a.y, rot, this.boardW, this.boardH);
        const [bx, by] = normToBoard(b.x, b.y, rot, this.boardW, this.boardH);
        ctx.strokeStyle = `rgba(255, 45, 85, ${(life * 0.34).toFixed(3)})`;
        ctx.lineWidth = 1.4 + life * 4.2;
        ctx.beginPath();
        ctx.moveTo(ax, ay);
        ctx.lineTo(bx, by);
        ctx.stroke();

        ctx.strokeStyle = `rgba(255, 228, 234, ${(life * 0.90).toFixed(3)})`;
        ctx.lineWidth = 0.8 + life * 1.4;
        ctx.beginPath();
        ctx.moveTo(ax, ay);
        ctx.lineTo(bx, by);
        ctx.stroke();
      }
      ctx.restore();
    }

    if (hasHover) {
      const [hx, hy] = normToBoard(h.x, h.y, rot, this.boardW, this.boardH);
      ctx.save();
      if (h.laser) {
        const glow = ctx.createRadialGradient(hx, hy, 1.2, hx, hy, 10.5);
        glow.addColorStop(0, "rgba(255, 255, 255, 0.98)");
        glow.addColorStop(0.32, "rgba(255, 45, 85, 0.94)");
        glow.addColorStop(0.68, "rgba(255, 45, 85, 0.25)");
        glow.addColorStop(1, "rgba(255, 45, 85, 0)");
        ctx.fillStyle = glow;
        ctx.beginPath();
        ctx.arc(hx, hy, 10.5, 0, Math.PI * 2);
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
    let prevRefAspect = this.refAspect();
    let prevDual = this.isDualVisible();

    const syncLayout = (forceRender = true) => {
      const a = this.effectiveAspect();
      const ra = this.refAspect();
      const d = this.isDualVisible();
      if (
        Math.abs(a - prevAspect) > 0.005 ||
        (d && Math.abs(ra - prevRefAspect) > 0.005) ||
        d !== prevDual
      ) {
        prevAspect = a;
        prevRefAspect = ra;
        prevDual = d;
        this.resize();
      } else if (forceRender) {
        this.renderAll();
      }
    };

    this.store.on("snapshot", () => {
      document.body.dataset.theme = this.store.view.theme;
      prevAspect = this.effectiveAspect();
      prevRefAspect = this.refAspect();
      prevDual = this.isDualVisible();
      this.resize();
    });

    // Device telemetry (battery/RSSI every 30s) only requires re-layout if aspect changed
    this.store.on("device", () => syncLayout(false));
    this.store.on("view", () => {
      document.body.dataset.theme = this.store.view.theme;
      syncLayout(true);
    });

    this.store.on("stroke_start", () => {
      syncLayout(false);
      this.scheduleLiveComposite();
    });
    this.store.on("stroke_pt", () => this.scheduleLiveComposite());
    this.store.on("ink_dirty", () => {
      this._liveCacheDirty = true;
      this.scheduleLiveComposite();
    });

    this.store.on("stroke_end", (finished) => {
      this._appendCommittedStroke(finished);
      this._compositeLive();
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
      syncLayout(true);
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
      if (this._laserKeyHeld || this.store.tool.tool === "laser") {
        this._localDown = true;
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
      if (this._laserKeyHeld || e.buttons === 2 || this.store.tool.tool === "laser") {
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
      if (this.store.tool.tool === "laser") return;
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
