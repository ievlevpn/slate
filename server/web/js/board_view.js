// Slate BoardView: renders Single & Dual-Board Sliding Blackboards,
// per-page slide backdrops, safe-margin crop guides, and 60 FPS laser/hover FX.

import {
  boardToNorm,
  drawStroke,
  getTheme,
  normToBoard,
  recognizeShape,
  renderPageBackground,
  smoothScreenPoints,
} from "./ink_engine.js";
import { onMathJaxReady, renderTexToSvg } from "./tex_svg.js";

export class BoardView {
  constructor(store, opts = {}) {
    this.store = store;
    this.isStage = !!opts.isStage;
    this.onToast = opts.onToast || (() => {});
    this.onEditLayer = opts.onEditLayer || null;
    this.onZoomChange = opts.onZoomChange || null;

    this.stageEl = document.getElementById("stage");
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
    this._localLaser = false;
    this._laserKeyHeld = false;
    this._laserKeyDrawn = false;
    this.zoom = 1;
    this.panX = 0;
    this.panY = 0;
    this._spaceHeld = false;
    this._panning = false;
    this._panStartX = 0;
    this._panStartY = 0;
    this._panOrigX = 0;
    this._panOrigY = 0;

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
    this._clampPan();
    this._applyViewportTransform(false);
    this.renderAll();
  }

  _clampPan() {
    if (this.zoom <= 1.001) {
      this.zoom = 1;
      this.panX = 0;
      this.panY = 0;
      return;
    }
    const dual = this.isDualVisible();
    const totalW = dual ? (this.refW + this.boardW + 12) : this.boardW;
    const totalH = this.boardH;
    const maxX = Math.max(80, (totalW * this.zoom - window.innerWidth * 0.55) * 0.5 + 80);
    const maxY = Math.max(80, (totalH * this.zoom - window.innerHeight * 0.55) * 0.5 + 80);
    this.panX = Math.max(-maxX, Math.min(maxX, this.panX));
    this.panY = Math.max(-maxY, Math.min(maxY, this.panY));
  }

  _applyViewportTransform(animate = false) {
    if (this.isStage || !this.wrapEl) return;
    this.wrapEl.classList.toggle("zooming", !animate && this.zoom > 1.001);
    if (this.zoom <= 1.001) {
      this.wrapEl.style.transform = "";
    } else {
      this.wrapEl.style.transform = `translate3d(${this.panX.toFixed(1)}px, ${this.panY.toFixed(1)}px, 0) scale(${this.zoom.toFixed(4)})`;
    }
    if (this.onZoomChange) this.onZoomChange(this.zoom);
  }

  resetZoom() {
    if (this.isStage) return;
    this.zoom = 1;
    this.panX = 0;
    this.panY = 0;
    this._applyViewportTransform(true);
  }

  setSpacePan(held) {
    if (this.isStage) return;
    this._spaceHeld = !!held;
    document.body.classList.toggle("space-pan", this._spaceHeld && this.zoom > 1.001);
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
          const scale = Math.max(0.25, this.zoom || 1);
          const dx = (ev.clientX - startX) / Math.max(1, this.boardW * scale);
          const dy = (ev.clientY - startY) / Math.max(1, this.boardH * scale);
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
    if (!dir || this.zoom > 1.001) return;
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

  _drawSmoothLaserStroke(ctx, rawNormPts, rot, alpha) {
    if (!rawNormPts || !rawNormPts.length || alpha <= 0.005) return;
    const mapped = rawNormPts.map(([nx, ny]) => {
      const [x, y] = normToBoard(nx, ny, rot, this.boardW, this.boardH);
      return [x, y, 0.5];
    });
    if (mapped.length === 1) {
      const [x, y] = mapped[0];
      ctx.save();
      ctx.fillStyle = `rgba(255, 45, 85, ${(0.35 * alpha).toFixed(3)})`;
      ctx.beginPath();
      ctx.arc(x, y, 6.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = `rgba(255, 240, 244, ${(0.95 * alpha).toFixed(3)})`;
      ctx.beginPath();
      ctx.arc(x, y, 2.2, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
      return;
    }

    // One-Euro de-jitter + spatial decimation + single continuous quadratic Bezier curve
    // eliminates piecewise-linear kinks and per-segment round-cap dots completely.
    const sm = smoothScreenPoints(mapped);
    const pts = [sm[0]];
    for (let i = 1; i < sm.length - 1; i++) {
      const prev = pts[pts.length - 1];
      const dx = sm[i][0] - prev[0];
      const dy = sm[i][1] - prev[1];
      if (dx * dx + dy * dy >= 4.0) pts.push(sm[i]);
    }
    pts.push(sm[sm.length - 1]);

    const tracePath = () => {
      ctx.beginPath();
      ctx.moveTo(pts[0][0], pts[0][1]);
      if (pts.length === 2) {
        ctx.lineTo(pts[1][0], pts[1][1]);
      } else {
        for (let i = 1; i < pts.length - 1; i++) {
          const midX = (pts[i][0] + pts[i + 1][0]) * 0.5;
          const midY = (pts[i][1] + pts[i + 1][1]) * 0.5;
          ctx.quadraticCurveTo(pts[i][0], pts[i][1], midX, midY);
        }
        const last = pts[pts.length - 1];
        ctx.lineTo(last[0], last[1]);
      }
    };

    ctx.save();
    ctx.lineCap = "round";
    ctx.lineJoin = "round";

    // Pass 1: Soft wide neon halo
    ctx.strokeStyle = `rgba(255, 45, 85, ${(0.22 * alpha).toFixed(3)})`;
    ctx.lineWidth = 10.0;
    tracePath();
    ctx.stroke();

    // Pass 2: Crisp crimson beam
    ctx.strokeStyle = `rgba(255, 45, 85, ${(0.88 * alpha).toFixed(3)})`;
    ctx.lineWidth = 4.2;
    tracePath();
    ctx.stroke();

    // Pass 3: Bright hot core
    ctx.strokeStyle = `rgba(255, 240, 244, ${(0.96 * alpha).toFixed(3)})`;
    ctx.lineWidth = 1.65;
    tracePath();
    ctx.stroke();

    ctx.restore();
  }

  _renderFx(now) {
    const FADE_MS = 380;
    if (this.store.laserStrokes.length > 0) {
      this.store.laserStrokes = this.store.laserStrokes.filter(
        (st) => st.releasedAt === null || (now - st.releasedAt) < FADE_MS
      );
    }
    const h = this.store.hover;
    const hasHover = !!(h && now - h.ts < 2500);
    const hasLaser = this.store.laserStrokes.length > 0;
    const hasCrop = this._hasCropOverlay();

    if (!hasHover && !hasLaser && !hasCrop) {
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

    if (hasLaser) {
      for (const st of this.store.laserStrokes) {
        let alpha = 1.0;
        if (st.releasedAt !== null) {
          const t = Math.max(0, Math.min(1, (now - st.releasedAt) / FADE_MS));
          alpha = (1 - t) * (1 - t);
        }
        this._drawSmoothLaserStroke(ctx, st.points, rot, alpha);
      }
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
        const aspect = this.boardW / Math.max(1, this.boardH);
        const shape = recognizeShape(finished.points, aspect);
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

    // Studio-only trackpad pinch / Cmd+Scroll zoom & pan (never affects /stage)
    if (this.stageEl) {
      this.stageEl.addEventListener("wheel", (e) => {
        if (e.ctrlKey || e.metaKey) {
          e.preventDefault();
          const prevZoom = this.zoom;
          // Smooth exponential zoom (handles both trackpad pinch small deltas and mouse wheel)
          const factor = Math.exp(-e.deltaY * 0.008);
          let nextZoom = Math.max(1.0, Math.min(4.0, prevZoom * factor));
          if (nextZoom < 1.02) {
            this.zoom = 1;
            this.panX = 0;
            this.panY = 0;
          } else {
            const stageRect = this.stageEl.getBoundingClientRect();
            const cx = e.clientX - (stageRect.left + stageRect.width * 0.5);
            const cy = e.clientY - (stageRect.top + stageRect.height * 0.5);
            const ratio = nextZoom / prevZoom;
            this.panX = cx - (cx - this.panX) * ratio;
            this.panY = cy - (cy - this.panY) * ratio;
            this.zoom = nextZoom;
            this._clampPan();
          }
          this._applyViewportTransform(false);
        } else if (this.zoom > 1.001) {
          e.preventDefault();
          this.panX -= e.deltaX;
          this.panY -= e.deltaY;
          this._clampPan();
          this._applyViewportTransform(false);
        }
      }, { passive: false });

      this.stageEl.addEventListener("pointerdown", (e) => {
        if (this.zoom <= 1.001) return;
        if (e.button === 1 || (e.button === 0 && this._spaceHeld)) {
          e.preventDefault();
          e.stopPropagation();
          this._panning = true;
          this._panStartX = e.clientX;
          this._panStartY = e.clientY;
          this._panOrigX = this.panX;
          this._panOrigY = this.panY;
          document.body.classList.add("panning");
          const onMove = (ev) => {
            if (!this._panning) return;
            this.panX = this._panOrigX + (ev.clientX - this._panStartX);
            this.panY = this._panOrigY + (ev.clientY - this._panStartY);
            this._clampPan();
            this._applyViewportTransform(false);
          };
          const onUp = () => {
            this._panning = false;
            document.body.classList.remove("panning");
            window.removeEventListener("pointermove", onMove);
            window.removeEventListener("pointerup", onUp);
          };
          window.addEventListener("pointermove", onMove);
          window.addEventListener("pointerup", onUp);
        }
      }, true);
    }

    const canvas = this.live.ink;
    const pointerToNorm = (e) => {
      const rect = canvas.getBoundingClientRect();
      return boardToNorm(
        e.clientX - rect.left,
        e.clientY - rect.top,
        this.store.view.rotation || 0,
        Math.max(1, rect.width),
        Math.max(1, rect.height)
      );
    };

    canvas.addEventListener("pointerdown", (e) => {
      if (this._panning || e.button === 1 || (this._spaceHeld && this.zoom > 1.001)) return;
      canvas.setPointerCapture(e.pointerId);
      const [nx, ny] = pointerToNorm(e);
      if (e.button === 2 || this._laserKeyHeld || this.store.tool.tool === "laser") {
        this._localDown = true;
        this._localLaser = true;
        this.store.send({ type: "local_pen", phase: "down", x: nx, y: ny, laser: true });
        return;
      }
      this._localDown = true;
      this._localLaser = false;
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
      if (this._panning) return;
      const [nx, ny] = pointerToNorm(e);
      if (this._localDown && this._localLaser) {
        this.store.send({ type: "local_pen", phase: "move", x: nx, y: ny, laser: true });
        return;
      }
      if (this._laserKeyHeld) {
        const phase = this._laserKeyDrawn ? "move" : "down";
        this._laserKeyDrawn = true;
        this.store.send({ type: "local_pen", phase, x: nx, y: ny, laser: true });
        return;
      }
      if (this.store.tool.tool === "laser") {
        // Hovering laser pointer dot (without leaving a trail until mouse is pressed)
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
      const wasLaser = this._localLaser;
      this._localDown = false;
      this._localLaser = false;
      if (wasLaser) {
        this.store.send({ type: "local_pen", phase: "up", laser: true });
        return;
      }
      this.store.send({ type: "local_pen", phase: "up" });
    };
    canvas.addEventListener("pointerup", endLocal);
    canvas.addEventListener("pointercancel", endLocal);
    canvas.addEventListener("pointerleave", () => {
      if (!this._localDown && this.store.tool.tool === "laser") {
        this.store.send({ type: "local_pen", phase: "leave", laser: true });
      }
    });
    canvas.addEventListener("contextmenu", (e) => e.preventDefault());
  }

  setLaserKey(held) {
    if (held === this._laserKeyHeld) return;
    this._laserKeyHeld = held;
    if (!held) {
      if (this._laserKeyDrawn) {
        this._laserKeyDrawn = false;
        this.store.send({ type: "local_pen", phase: "up", laser: true });
      }
      this.store.send({ type: "local_pen", phase: "leave", laser: true });
    }
  }
}
