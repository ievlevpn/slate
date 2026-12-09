// Presenter Studio UI controller: toolbar, thumbnails, sessions, settings, slides & shortcuts.

import { BoardView } from "./board_view.js";
import { copyCurrentPagePng, downloadCurrentPng, downloadCurrentSvg } from "./exporter.js";
import {
  drawStroke,
  getTheme,
  renderPageBackground,
  TEMPLATES,
} from "./ink_engine.js";
import { renderTexToPngBlob, renderTexToSvg } from "./tex_svg.js";
import { SlateStore } from "./ws_client.js";

const store = new SlateStore();

const toastEl = document.getElementById("toast");
let toastTimer = null;
function showToast(msg, actionLabel = "", onAction = null) {
  toastEl.innerHTML = "";
  const span = document.createElement("span");
  span.textContent = msg;
  toastEl.appendChild(span);
  if (actionLabel && typeof onAction === "function") {
    const btn = document.createElement("button");
    btn.className = "toast-action";
    btn.textContent = actionLabel;
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      clearTimeout(toastTimer);
      toastEl.classList.remove("show", "interactive");
      onAction();
    });
    toastEl.appendChild(btn);
    toastEl.classList.add("interactive");
  } else {
    toastEl.classList.remove("interactive");
  }
  toastEl.classList.add("show");
  clearTimeout(toastTimer);
  const ttl = actionLabel ? 5500 : 2200;
  toastTimer = setTimeout(() => toastEl.classList.remove("show", "interactive"), ttl);
}

let editingLayer = null;
const zoomPill = document.getElementById("zoom-pill");
const zoomPillLabel = document.getElementById("zoom-pill-label");
const board = new BoardView(store, {
  isStage: false,
  onToast: showToast,
  onEditLayer: (ly) => {
    if (ly && ly.kind === "latex") openLatexModal(ly.tex || "", ly);
  },
  onZoomChange: (z) => {
    if (!zoomPill || !zoomPillLabel) return;
    const zoomed = z > 1.01;
    zoomPill.classList.toggle("hidden", !zoomed);
    if (zoomed) zoomPillLabel.textContent = `${Math.round(z * 100)}%`;
  },
});
zoomPill?.addEventListener("click", () => board.resetZoom());

// DOM elements
const sessionTitleEl = document.getElementById("session-title");
const sessionTitleInput = document.getElementById("session-title-input");
const statusDot = document.getElementById("status-dot");
const statusTitle = document.getElementById("status-title");
const statusMeta = document.getElementById("status-meta");
const batteryBadge = document.getElementById("battery-badge");
const pageLabel = document.getElementById("page-label");
const swatchesEl = document.getElementById("swatches");
const btnUndo = document.getElementById("btn-undo");
const btnRedo = document.getElementById("btn-redo");
const btnDual = document.getElementById("btn-dual");
const btnBackdrop = document.getElementById("btn-backdrop");

const pagesDrawer = document.getElementById("pages-drawer");
const pagesList = document.getElementById("pages-list");
const bookmarksBar = document.getElementById("bookmarks-bar");
const pinPill = document.getElementById("pin-pill");
const pinPillLabel = document.getElementById("pin-pill-label");
const latexModal = document.getElementById("latex-modal");
const latexInput = document.getElementById("latex-input");
const latexPreview = document.getElementById("latex-preview");
const pdfFromInput = document.getElementById("pdf-from");
const pdfToInput = document.getElementById("pdf-to");
const chkPdfSkipBlank = document.getElementById("chk-pdf-skip-blank");
const sessionsDrawer = document.getElementById("sessions-drawer");
const sessionsList = document.getElementById("sessions-list");
const settingsPop = document.getElementById("settings-popover");
const exportPop = document.getElementById("export-popover");
const kindlePop = document.getElementById("kindle-popover");
const statusPillBtn = document.getElementById("status-pill");
const stoppedOverlay = document.getElementById("stopped-overlay");
const shortcutsModal = document.getElementById("shortcuts-modal");
const dropOverlay = document.getElementById("drop-overlay");
const fileInput = document.getElementById("file-input");
const welcomeCard = document.getElementById("welcome-card");
const welcomeCmdEl = document.getElementById("welcome-cmd");
const welcomeDiscoveredEl = document.getElementById("welcome-discovered");
const btnWelcomeScan = document.getElementById("btn-welcome-scan");
const btnWelcomeDismiss = document.getElementById("btn-welcome-dismiss");
const btnCopyCmd = document.getElementById("btn-copy-cmd");
let welcomeDismissed = false;

fetch("/health").then(r => r.json()).then(h => {
  if (h && h.serverAddr && welcomeCmdEl) {
    welcomeCmdEl.textContent = `sh /mnt/us/slate/launch-slate.sh ${h.serverAddr}`;
  }
}).catch(() => {});

if (btnCopyCmd) {
  btnCopyCmd.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(welcomeCmdEl.textContent);
      showToast("Copied launch command");
    } catch {
      showToast("Copy unavailable");
    }
  });
}

function closePopovers(except = null) {
  for (const el of [settingsPop, exportPop, kindlePop]) {
    if (el && el !== except) el.classList.add("closed");
  }
}

const toolMemory = {
  pen: { color: 0, width: 2.8 },
  highlighter: { color: 2, width: 2.8 },
  marker: { color: 1, width: 4.4 },
  pencil: { color: 0, width: 1.9 },
};

function rememberTool(t) {
  if (t && toolMemory[t.tool]) {
    toolMemory[t.tool] = { color: t.color, width: t.width };
  }
}

let _renderedSwatchTheme = null;
const _thumbRepainters = new Map();
let _thumbRepaintTimer = null;

function updateWelcomeVisibility() {
  if (!welcomeCard) return;
  const emptyBoard =
    store.pageCount <= 1 &&
    (!store.page?.strokes || store.page.strokes.length === 0) &&
    !store.page?.backdrop &&
    (!store.page?.layers || store.page.layers.length === 0) &&
    !store.activeStroke;
  const hide = welcomeDismissed || store.device.connected || !emptyBoard;
  welcomeCard.classList.toggle("hidden", hide);
}

btnWelcomeDismiss?.addEventListener("click", () => {
  welcomeDismissed = true;
  updateWelcomeVisibility();
  showToast("Ready to draw — click the Scribe pill top-left anytime to connect");
});

btnWelcomeScan?.addEventListener("click", async () => {
  btnWelcomeScan.disabled = true;
  btnWelcomeScan.textContent = "Scanning…";
  try {
    const res = await store.discoverKindle();
    if (res.status) { store.kindleCtl = res.status; updateUI({ rebuildThumbs: false }); }
    const n = (res.devices || []).length;
    showToast(n ? `Found ${n} Scribe${n > 1 ? "s" : ""} — click to connect` : "No online Scribe found on USB or Tailscale");
  } finally {
    btnWelcomeScan.disabled = false;
    btnWelcomeScan.textContent = "Scan USB / Tailscale";
  }
});

function updateHistoryButtons() {
  btnUndo.disabled = !store.page?.canUndo;
  btnRedo.disabled = !store.page?.canRedo;
}

function scheduleCurrentThumbRepaint() {
  if (pagesDrawer.classList.contains("closed")) return;
  if (_thumbRepaintTimer !== null) clearTimeout(_thumbRepaintTimer);
  _thumbRepaintTimer = setTimeout(() => {
    _thumbRepaintTimer = null;
    if (pagesDrawer.classList.contains("closed")) return;
    const repaint = _thumbRepainters.get(store.pageIndex);
    if (repaint) repaint();
    else renderThumbnails();
  }, 250);
}

function updateUI(opts = {}) {
  const { rebuildThumbs = true } = opts;
  const { view, tool, device } = store;
  rememberTool(tool);
  document.body.dataset.theme = view.theme;

  sessionTitleEl.textContent = store.session?.title || "Slate";

  // Device status pill + battery telemetry + KindleController live states
  const ctl = store.kindleCtl;
  if (store.shutdownByUser) {
    statusDot.className = "dot offline";
    statusTitle.textContent = "Slate Stopped";
    statusMeta.textContent = "";
    batteryBadge.classList.remove("visible");
  } else if (store._superseded) {
    statusDot.className = "dot offline";
    statusTitle.textContent = "Open in another tab";
    statusMeta.textContent = "Click to resume";
    batteryBadge.classList.remove("visible");
  } else if (!store.wsOpen) {
    statusDot.className = store.everConnected ? "dot offline" : "dot";
    statusTitle.textContent = store.everConnected ? "Reconnecting…" : "Connecting…";
    statusMeta.textContent = "";
    batteryBadge.classList.remove("visible");
  } else if (device.connected) {
    statusDot.className = "dot live";
    statusTitle.textContent = device.name || "Kindle Scribe";
    statusMeta.textContent = `${device.width}×${device.height}`;
    if (typeof device.battery === "number") {
      batteryBadge.textContent = `${device.charging ? "⚡" : ""}${device.battery}%`;
      batteryBadge.classList.add("visible");
      batteryBadge.classList.toggle("low", device.battery <= 15 && !device.charging);
    } else {
      batteryBadge.classList.remove("visible");
    }
  } else if (ctl && ctl.state === "auth_required") {
    statusDot.className = "dot";
    statusTitle.textContent = "Approve SSH ↗";
    statusMeta.textContent = "click to approve";
    batteryBadge.classList.remove("visible");
  } else if (ctl && (ctl.state === "checking" || ctl.state === "syncing" || ctl.state === "connecting")) {
    statusDot.className = "dot";
    statusTitle.textContent =
      ctl.state === "syncing" ? "Syncing Scribe…" : ctl.state === "checking" ? "Checking Scribe…" : "Launching Scribe…";
    statusMeta.textContent = "";
    batteryBadge.classList.remove("visible");
  } else if (ctl && ctl.state === "error") {
    statusDot.className = "dot offline";
    statusTitle.textContent = "Kindle Error";
    statusMeta.textContent = "click for logs";
    batteryBadge.classList.remove("visible");
  } else {
    statusDot.className = "dot";
    statusTitle.textContent = "Connect Scribe";
    statusMeta.textContent = "mouse draw ready";
    batteryBadge.classList.remove("visible");
  }
  updateKindlePopover();

  pageLabel.textContent = `${store.pageIndex + 1} / ${store.pageCount}`;
  if (pinPill) {
    const pinned = store.pinnedPageIndex !== null && store.pinnedPageIndex !== undefined;
    pinPill.classList.toggle("hidden", !pinned);
    if (pinned) {
      const pPg = store.pages[store.pinnedPageIndex];
      const bm = pPg?.bookmark ? ` · ${pPg.bookmark}` : "";
      pinPillLabel.textContent = `Pinned: p.${store.pinnedPageIndex + 1}${bm}`;
    }
  }
  updateHistoryButtons();
  btnDual.classList.toggle("active", !!view.dualBoard);
  document.querySelectorAll("[data-set-theme]").forEach(b => {
    b.classList.toggle("active", b.dataset.setTheme === view.theme);
  });
  document.querySelectorAll("[data-set-template]").forEach(b => {
    b.classList.toggle("active", b.dataset.setTemplate === view.template);
  });
  btnBackdrop.classList.toggle("active", !!store.page?.backdrop);

  // Tools
  document.querySelectorAll("[data-tool]").forEach(b => {
    b.classList.toggle("active", b.dataset.tool === tool.tool);
  });

  // Swatches (only rebuild DOM when theme changes; otherwise toggle active class)
  const pal = getTheme(view.theme).palette;
  if (_renderedSwatchTheme !== view.theme || swatchesEl.children.length !== pal.length) {
    _renderedSwatchTheme = view.theme;
    swatchesEl.innerHTML = "";
    pal.forEach((hex, idx) => {
      const el = document.createElement("button");
      el.className = "swatch" + (tool.color === idx ? " active" : "");
      el.style.background = hex;
      el.title = `Color ${idx + 1} (key ${idx + 1})`;
      el.addEventListener("click", () => {
        const curTool = store.tool.tool;
        const targetTool = (curTool === "eraser" || curTool === "laser") ? "pen" : curTool;
        store.send({ type: "set_tool", color: idx, tool: targetTool });
      });
      swatchesEl.appendChild(el);
    });
  } else {
    Array.from(swatchesEl.children).forEach((el, idx) => {
      el.classList.toggle("active", tool.color === idx);
    });
  }

  // Brush widths
  document.querySelectorAll(".wdot").forEach(btn => {
    const w = parseFloat(btn.dataset.width);
    btn.classList.toggle("active", Math.abs((tool.width || 2.8) - w) < 0.6);
  });

  // Settings popover controls
  document.querySelectorAll("[data-eraser-mode]").forEach(b => {
    b.classList.toggle("active", b.dataset.eraserMode === view.eraserMode);
  });
  document.getElementById("chk-shape").checked = !!view.shapeAssist;
  document.getElementById("chk-chalkify").checked = !!view.chalkifySlides;
  document.getElementById("chk-stage-hover").checked = !!view.stageHoverDot;
  const crop = view.crop || { top: 0, bottom: 0, left: 0, right: 0 };
  for (const side of ["top", "bottom", "left", "right"]) {
    const pct = Math.round((crop[side] || 0) * 100);
    const inp = document.getElementById(`crop-${side}`);
    const val = document.getElementById(`crop-${side}-val`);
    if (inp) inp.value = String(pct);
    if (val) val.textContent = `${pct}%`;
  }

  if (rebuildThumbs && !pagesDrawer.classList.contains("closed")) {
    renderThumbnails();
  }

  // Show gentle welcome card only while waiting on a completely blank first session
  updateWelcomeVisibility();
}

function renderThumbnails() {
  if (_thumbRepaintTimer !== null) {
    clearTimeout(_thumbRepaintTimer);
    _thumbRepaintTimer = null;
  }
  _thumbRepainters.clear();
  pagesList.innerHTML = "";
  const { view } = store;

  // Render clickable Bookmarks jump bar at the top of the Pages drawer
  if (bookmarksBar) {
    bookmarksBar.innerHTML = "";
    const tagged = store.pages
      .map((pg, idx) => ({ idx, label: pg.bookmark }))
      .filter(it => !!it.label);
    bookmarksBar.classList.toggle("hidden", tagged.length === 0);
    for (const item of tagged) {
      const chip = document.createElement("button");
      chip.className = "bm-chip";
      chip.textContent = `p.${item.idx + 1} · ${item.label}`;
      chip.title = `Jump to Page ${item.idx + 1}`;
      chip.addEventListener("click", () => store.send({ type: "page_goto", index: item.idx }));
      bookmarksBar.appendChild(chip);
    }
  }

  let dragFromIdx = -1;
  store.pages.forEach((pg, idx) => {
    const card = document.createElement("div");
    card.className = "thumb-card" + (idx === store.pageIndex ? " active" : "");
    card.draggable = store.pages.length > 1;
    card.dataset.pageIdx = String(idx);

    const c = document.createElement("canvas");
    c.width = 220;
    c.height = 165;
    const ctx = c.getContext("2d");
    const themeObj = getTheme(view.theme);
    const getThumbAspect = (pageObj) => {
      const rot = view.rotation || 0;
      const raw = (pageObj && typeof pageObj.aspect === "number" && pageObj.aspect >= 0.35 && pageObj.aspect <= 3.0)
        ? pageObj.aspect
        : (Math.max(1, store.device.width || 1860) / Math.max(1, store.device.height || 2480));
      return (rot % 2 === 1) ? (1 / raw) : raw;
    };

    let bgImg = null;
    const layerEntries = [];
    const repaintThumb = () => {
      const curPg = store.pages[idx] || pg;
      const a = getThumbAspect(curPg);
      // Aspect-fit page sheet inside 220x165 card so portrait & landscape pages never stretch
      const boxW = 220, boxH = 165;
      ctx.fillStyle = view.theme === "paper" ? "#d9dde4" : "#0b0e14";
      ctx.fillRect(0, 0, boxW, boxH);
      let pw = boxW, ph = boxH;
      if (boxW / boxH > a) {
        ph = boxH;
        pw = Math.max(40, Math.round(ph * a));
      } else {
        pw = boxW;
        ph = Math.max(40, Math.round(pw / a));
      }
      const ox = Math.floor((boxW - pw) * 0.5);
      const oy = Math.floor((boxH - ph) * 0.5);
      ctx.save();
      ctx.beginPath();
      ctx.rect(ox, oy, pw, ph);
      ctx.clip();
      ctx.translate(ox, oy);
      renderPageBackground(ctx, pw, ph, view.theme, view.template, bgImg, !!view.chalkifySlides);
      for (const entry of layerEntries) {
        const { ly, img } = entry;
        if (!img || !img.complete || img.naturalWidth <= 0) continue;
        const bx = (ly.x || 0) * pw;
        const by = (ly.y || 0) * ph;
        const bw = (ly.w || 0.35) * pw;
        const bh = (ly.h || 0.2) * ph;
        const sc = Math.min(bw / img.naturalWidth, bh / img.naturalHeight);
        const dw = img.naturalWidth * sc;
        const dh = img.naturalHeight * sc;
        ctx.drawImage(img, bx + (bw - dw) * 0.5, by + (bh - dh) * 0.5, dw, dh);
      }
      const strokes = curPg.strokes || [];
      for (const s of strokes) {
        if (s.tool === "highlighter") drawStroke(ctx, s, view.rotation || 0, pw, ph, view.theme);
      }
      for (const s of strokes) {
        if (s.tool !== "highlighter") drawStroke(ctx, s, view.rotation || 0, pw, ph, view.theme);
      }
      ctx.restore();
    };
    _thumbRepainters.set(idx, repaintThumb);

    if (pg.backdrop) {
      const img = new Image();
      img.onload = () => { bgImg = img; repaintThumb(); };
      img.src = pg.backdrop;
    }
    for (const ly of (pg.layers || [])) {
      let img = null;
      if (ly.kind === "latex" && ly.tex) {
        const col = themeObj.palette[(ly.color || 0) % themeObj.palette.length];
        const { svg, ready } = renderTexToSvg(ly.tex, col, 32);
        if (ready && svg) {
          img = new Image();
          img.onload = repaintThumb;
          img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
        }
      } else if (ly.src) {
        img = new Image();
        img.onload = repaintThumb;
        img.src = ly.src;
      }
      if (img) layerEntries.push({ ly, img });
    }
    repaintThumb();

    const foot = document.createElement("div");
    foot.className = "thumb-foot";
    const lbl = document.createElement("span");
    lbl.textContent = `Page ${idx + 1}${pg.backdrop ? " · Slide" : ""}`;
    const acts = document.createElement("div");
    acts.className = "thumb-actions";

    const isPinned = store.pinnedPageIndex === idx;
    const pinBtn = document.createElement("button");
    pinBtn.className = "mini-btn" + (isPinned ? " pinned" : "");
    pinBtn.textContent = isPinned ? "Pinned" : "Pin";
    pinBtn.title = isPinned ? "Unpin reference board" : "Pin on left board in Dual-Board mode";
    pinBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      store.send({ type: "pin_page", index: idx });
      if (!isPinned && !store.view.dualBoard) {
        store.send({ type: "set_view", view: { dualBoard: true } });
        showToast(`Pinned Page ${idx + 1} in Dual-Board mode`);
      } else {
        showToast(isPinned ? "Unpinned reference board" : `Pinned Page ${idx + 1}`);
      }
    });

    const bmBtn = document.createElement("button");
    bmBtn.className = "mini-btn";
    bmBtn.textContent = "Tag";
    bmBtn.title = "Set lecture bookmark / PDF TOC heading";
    bmBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const val = prompt(`Bookmark / section title for Page ${idx + 1} (blank to clear):`, pg.bookmark || "");
      if (val !== null) {
        store.send({ type: "set_bookmark", index: idx, label: val.trim() });
      }
    });

    const dupBtn = document.createElement("button");
    dupBtn.className = "mini-btn";
    dupBtn.textContent = "Dup";
    dupBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      store.send({ type: "page_duplicate", index: idx });
    });

    const delBtn = document.createElement("button");
    delBtn.className = "mini-btn danger";
    delBtn.textContent = "×";
    delBtn.title = "Delete page";
    delBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const hadMultiple = store.pages.length > 1;
      store.send({ type: "page_delete", index: idx });
      if (hadMultiple) {
        showToast(`Deleted Page ${idx + 1}`, "Undo", () => {
          store.send({ type: "page_undo_delete" });
        });
      }
    });

    // Drag-to-reorder pages inside the Pages drawer
    card.addEventListener("dragstart", (e) => {
      dragFromIdx = idx;
      card.classList.add("dragging");
      e.dataTransfer.effectAllowed = "move";
      try { e.dataTransfer.setData("text/x-slate-page", String(idx)); } catch {}
    });
    card.addEventListener("dragend", () => {
      dragFromIdx = -1;
      card.classList.remove("dragging");
      pagesList.querySelectorAll(".thumb-card").forEach((el) => {
        el.classList.remove("drag-over-before", "drag-over-after");
      });
    });
    card.addEventListener("dragover", (e) => {
      if (dragFromIdx < 0 || dragFromIdx === idx) return;
      e.preventDefault();
      e.stopPropagation();
      e.dataTransfer.dropEffect = "move";
      const rect = card.getBoundingClientRect();
      const before = (e.clientY - rect.top) < rect.height * 0.5;
      card.classList.toggle("drag-over-before", before);
      card.classList.toggle("drag-over-after", !before);
    });
    card.addEventListener("dragleave", () => {
      card.classList.remove("drag-over-before", "drag-over-after");
    });
    card.addEventListener("drop", (e) => {
      if (dragFromIdx < 0) return;
      e.preventDefault();
      e.stopPropagation();
      const rect = card.getBoundingClientRect();
      const before = (e.clientY - rect.top) < rect.height * 0.5;
      let targetIdx = before ? idx : idx + 1;
      if (dragFromIdx < targetIdx) targetIdx -= 1;
      const from = dragFromIdx;
      dragFromIdx = -1;
      card.classList.remove("drag-over-before", "drag-over-after");
      if (from !== targetIdx) {
        store.send({ type: "page_reorder", fromIndex: from, toIndex: targetIdx });
      }
    });

    const getRawPageAspect = (pageObj) => {
      return (pageObj && typeof pageObj.aspect === "number" && pageObj.aspect >= 0.35 && pageObj.aspect <= 3.0)
        ? pageObj.aspect
        : (Math.max(1, store.device.width || 1860) / Math.max(1, store.device.height || 2480));
    };
    const isLand = getRawPageAspect(pg) > 1.0;
    const oriBtn = document.createElement("button");
    oriBtn.className = "mini-btn";
    oriBtn.textContent = isLand ? "L" : "P";
    oriBtn.title = isLand
      ? "Landscape page — click to switch to Portrait"
      : "Portrait page — click to switch to Landscape";
    oriBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const targetOri = isLand ? "portrait" : "landscape";
      store.send({ type: "set_page_aspect", index: idx, orientation: targetOri });
      showToast(`Page ${idx + 1} → ${targetOri[0].toUpperCase() + targetOri.slice(1)}`);
    });

    acts.append(oriBtn, pinBtn, bmBtn, dupBtn, delBtn);
    foot.append(lbl, acts);
    card.append(c);
    if (pg.bookmark) {
      const bmEl = document.createElement("div");
      bmEl.className = "thumb-bm";
      bmEl.textContent = pg.bookmark;
      card.append(bmEl);
    }
    card.append(foot);
    card.addEventListener("click", () => store.send({ type: "page_goto", index: idx }));
    pagesList.appendChild(card);
  });
}

async function refreshSessions() {
  const data = await store.listSessions();
  sessionsList.innerHTML = "";
  for (const s of data.sessions || []) {
    const card = document.createElement("div");
    card.className = "session-card" + (s.id === data.current ? " active" : "");

    const row = document.createElement("div");
    row.className = "session-title-row";
    const titleSpan = document.createElement("span");
    titleSpan.textContent = s.title;

    const acts = document.createElement("div");
    acts.style.display = "flex";
    acts.style.gap = "4px";

    const renBtn = document.createElement("button");
    renBtn.className = "mini-btn";
    renBtn.textContent = "Rename";
    renBtn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const next = prompt("Lecture title:", s.title);
      if (next && next.trim()) {
        await store.renameSession(s.id, next.trim());
        refreshSessions();
      }
    });

    const delBtn = document.createElement("button");
    delBtn.className = "mini-btn danger";
    delBtn.textContent = "×";
    delBtn.addEventListener("click", async (e) => {
      e.stopPropagation();
      await store.deleteSession(s.id);
      refreshSessions();
    });

    acts.append(renBtn, delBtn);
    row.append(titleSpan, acts);

    const meta = document.createElement("div");
    meta.className = "session-meta";
    const when = s.updatedAt ? new Date(s.updatedAt * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "";
    meta.textContent = `${s.pageCount} page${s.pageCount === 1 ? "" : "s"} · ${s.strokeCount} strokes · ${when}`;

    card.append(row, meta);
    card.addEventListener("click", async () => {
      if (s.id !== data.current) {
        await store.loadSession(s.id);
        showToast(`Loaded "${s.title}"`);
      }
      sessionsDrawer.classList.add("closed");
    });
    sessionsList.appendChild(card);
  }
}

// Store subscriptions (avoid tearing down DOM/thumbnails on high-frequency stroke or telemetry events)
let _lastDeviceAspect = 1860 / 2480;
for (const ev of ["snapshot", "view", "page_state"]) {
  store.on(ev, () => updateUI({ rebuildThumbs: true }));
}
store.on("device", () => {
  const dw = Math.max(1, store.device?.width || 1860);
  const dh = Math.max(1, store.device?.height || 2480);
  const a = dw / dh;
  const aspectChanged = Math.abs(a - _lastDeviceAspect) > 0.01;
  _lastDeviceAspect = a;
  updateUI({ rebuildThumbs: aspectChanged });
});
for (const ev of ["status", "tool"]) {
  store.on(ev, () => updateUI({ rebuildThumbs: false }));
}
store.on("stroke_start", updateWelcomeVisibility);
store.on("stroke_end", () => {
  updateHistoryButtons();
  updateWelcomeVisibility();
  scheduleCurrentThumbRepaint();
});
store.on("ink_dirty", () => {
  updateHistoryButtons();
  scheduleCurrentThumbRepaint();
});
store.on("history", updateHistoryButtons);

// Toolbar actions
document.querySelectorAll("[data-tool]").forEach(btn => {
  btn.addEventListener("click", () => {
    const nextTool = btn.dataset.tool;
    const mem = toolMemory[nextTool];
    if (mem) {
      store.send({ type: "set_tool", tool: nextTool, color: mem.color, width: mem.width });
    } else {
      store.send({ type: "set_tool", tool: nextTool });
    }
  });
});
document.querySelectorAll(".wdot").forEach(btn => {
  btn.addEventListener("click", () => {
    const w = parseFloat(btn.dataset.width);
    if (toolMemory[store.tool.tool]) toolMemory[store.tool.tool].width = w;
    store.send({ type: "set_tool", width: w });
  });
});

btnUndo.addEventListener("click", () => store.send({ type: "undo" }));
btnRedo.addEventListener("click", () => store.send({ type: "redo" }));
document.getElementById("btn-clear").addEventListener("click", () => store.send({ type: "clear" }));
document.getElementById("btn-prev").addEventListener("click", () => store.send({ type: "page_prev" }));
document.getElementById("btn-next").addEventListener("click", () => store.send({ type: "page_next" }));
document.getElementById("btn-new-page").addEventListener("click", () => store.send({ type: "page_new" }));
document.getElementById("btn-drawer-new-page").addEventListener("click", () => store.send({ type: "page_new" }));

btnDual.addEventListener("click", () => {
  const next = !store.view.dualBoard;
  store.send({ type: "set_view", view: { dualBoard: next } });
  showToast(next ? "Dual-Board Sliding Mode" : "Single Board");
});

document.querySelectorAll("[data-set-theme]").forEach(btn => {
  btn.addEventListener("click", () => {
    store.send({ type: "set_view", view: { theme: btn.dataset.setTheme } });
  });
});

document.querySelectorAll("[data-set-template]").forEach(btn => {
  btn.addEventListener("click", () => {
    store.send({ type: "set_view", view: { template: btn.dataset.setTemplate } });
  });
});

document.getElementById("btn-rotate")?.addEventListener("click", () => {
  store.send({ type: "set_view", view: { rotation: ((store.view.rotation || 0) + 1) % 4 } });
});

// Drawers & Popovers
document.getElementById("btn-pages").addEventListener("click", () => {
  pagesDrawer.classList.toggle("closed");
  if (!pagesDrawer.classList.contains("closed")) renderThumbnails();
});
document.getElementById("btn-close-pages").addEventListener("click", () => pagesDrawer.classList.add("closed"));

// Inline lecture rename right in the top-left title pill
function startInlineRename() {
  if (!sessionTitleEl || !sessionTitleInput || !store.session?.id) return;
  sessionTitleInput.value = store.session.title || "";
  sessionTitleEl.classList.add("hidden");
  sessionTitleInput.classList.remove("hidden");
  sessionTitleInput.focus();
  sessionTitleInput.select();
}
async function finishInlineRename(commit) {
  if (!sessionTitleEl || !sessionTitleInput || sessionTitleInput.classList.contains("hidden")) return;
  const nextTitle = sessionTitleInput.value.trim();
  sessionTitleInput.classList.add("hidden");
  sessionTitleEl.classList.remove("hidden");
  if (commit && nextTitle && nextTitle !== store.session?.title && store.session?.id) {
    store.session.title = nextTitle;
    sessionTitleEl.textContent = nextTitle;
    await store.renameSession(store.session.id, nextTitle);
    showToast(`Renamed to "${nextTitle}"`);
    if (!sessionsDrawer.classList.contains("closed")) refreshSessions();
  }
}
sessionTitleEl?.addEventListener("click", (e) => {
  e.stopPropagation();
  startInlineRename();
});
sessionTitleEl?.addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") {
    e.preventDefault();
    startInlineRename();
  }
});
sessionTitleInput?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); finishInlineRename(true); }
  else if (e.key === "Escape") { e.preventDefault(); finishInlineRename(false); }
});
sessionTitleInput?.addEventListener("blur", () => finishInlineRename(true));

document.getElementById("session-btn").addEventListener("click", () => {
  const opening = sessionsDrawer.classList.contains("closed");
  sessionsDrawer.classList.toggle("closed");
  if (opening) refreshSessions();
});
document.getElementById("btn-close-sessions").addEventListener("click", () => sessionsDrawer.classList.add("closed"));
document.getElementById("btn-new-session").addEventListener("click", async () => {
  const title = prompt("New lecture title (leave blank for timestamp):") || "";
  await store.createSession(title.trim());
  showToast("Started new lecture");
  sessionsDrawer.classList.add("closed");
});

document.getElementById("stage-btn").addEventListener("click", () => {
  window.open("/stage", "slate-stage", "width=1280,height=720,menubar=no,toolbar=no,location=no,status=no");
  showToast("Opened clean Audience Stage (/stage) for Zoom");
});

document.getElementById("btn-settings").addEventListener("click", (e) => {
  e.stopPropagation();
  closePopovers(settingsPop);
  settingsPop.classList.toggle("closed");
});

document.getElementById("btn-export").addEventListener("click", (e) => {
  e.stopPropagation();
  closePopovers(exportPop);
  exportPop.classList.toggle("closed");
});

document.addEventListener("click", (e) => {
  if (
    !settingsPop.contains(e.target) &&
    !exportPop.contains(e.target) &&
    !kindlePop?.contains(e.target) &&
    !statusPillBtn?.contains(e.target)
  ) {
    closePopovers();
  }
});

// Settings popover inputs
document.querySelectorAll("[data-eraser-mode]").forEach(btn => {
  btn.addEventListener("click", () => {
    store.send({ type: "set_view", view: { eraserMode: btn.dataset.eraserMode } });
  });
});
document.getElementById("chk-shape").addEventListener("change", (e) => {
  store.send({ type: "set_view", view: { shapeAssist: e.target.checked } });
});
document.getElementById("chk-chalkify").addEventListener("change", (e) => {
  store.send({ type: "set_view", view: { chalkifySlides: e.target.checked } });
  showToast(e.target.checked ? "Chalkify slides enabled" : "Original slide colors");
});
document.getElementById("chk-stage-hover").addEventListener("change", (e) => {
  store.send({ type: "set_view", view: { stageHoverDot: e.target.checked } });
});
if (pinPill) {
  pinPill.addEventListener("click", () => {
    store.send({ type: "pin_page", index: null });
    showToast("Unpinned reference board");
  });
}
document.getElementById("btn-drawer-bookmark").addEventListener("click", () => {
  const cur = store.page?.bookmark || "";
  const val = prompt(`Bookmark / section title for Page ${store.pageIndex + 1} (blank to clear):`, cur);
  if (val !== null) {
    store.send({ type: "set_bookmark", index: store.pageIndex, label: val.trim() });
  }
});
for (const side of ["top", "bottom", "left", "right"]) {
  const inp = document.getElementById(`crop-${side}`);
  inp.addEventListener("input", () => {
    const pct = parseInt(inp.value, 10) || 0;
    document.getElementById(`crop-${side}-val`).textContent = `${pct}%`;
    store.send({ type: "set_view", view: { crop: { [side]: pct / 100 } } });
  });
}

// Export actions (with optional Page Range & Skip Blank Pages)
function downloadLecturePdf(themeOverride = "", opts = {}) {
  const qs = new URLSearchParams();
  if (themeOverride) qs.set("theme", themeOverride);
  const fVal = opts.from != null ? String(opts.from) : pdfFromInput?.value?.trim();
  const tVal = opts.to != null ? String(opts.to) : pdfToInput?.value?.trim();
  if (fVal) qs.set("from", fVal);
  if (tVal) qs.set("to", tVal);
  const skipBlank = opts.skipBlank !== undefined ? opts.skipBlank : !!chkPdfSkipBlank?.checked;
  if (skipBlank) qs.set("skip_blank", "1");
  qs.set("t", String(Date.now()));
  const a = document.createElement("a");
  a.href = `/api/export/pdf?${qs.toString()}`;
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
}
async function doCopyCurrentPng() {
  const res = await copyCurrentPagePng(board);
  if (res.ok) showToast("Copied page image to clipboard");
  else showToast(res.error || "Could not copy image");
}
document.getElementById("act-copy-png")?.addEventListener("click", async () => {
  closePopovers();
  await doCopyCurrentPng();
});
document.getElementById("act-export-png").addEventListener("click", () => {
  closePopovers();
  downloadCurrentPng(store, board);
  showToast("Downloaded PNG");
});
document.getElementById("act-export-svg").addEventListener("click", () => {
  closePopovers();
  downloadCurrentSvg(store, board.boardW, board.boardH);
  showToast("Downloaded vector SVG");
});
document.getElementById("act-export-pdf").addEventListener("click", () => {
  closePopovers();
  downloadLecturePdf();
  showToast("Downloading vector PDF…");
});
document.getElementById("act-export-pdf-paper").addEventListener("click", () => {
  closePopovers();
  downloadLecturePdf("paper");
  showToast("Downloading print-friendly PDF…");
});
document.getElementById("act-export-pdf-current")?.addEventListener("click", () => {
  closePopovers();
  const p = store.pageIndex + 1;
  downloadLecturePdf("", { from: p, to: p, skipBlank: false });
  showToast(`Downloading Page ${p} PDF…`);
});

// Presentation mode (single-window hide chrome)
function togglePresentation() {
  board.presentation = !board.presentation;
  document.body.classList.toggle("presentation", board.presentation);
  if (board.presentation) {
    closePopovers();
    pagesDrawer.classList.add("closed");
    sessionsDrawer.classList.add("closed");
    showToast("Presentation Mode — press H to show controls");
  }
  board.resize();
}
document.getElementById("btn-present").addEventListener("click", togglePresentation);

// Slide image & PDF deck import (button + drag & drop)
async function handleFileImport(file) {
  if (!file) return;
  const name = (file.name || "").toLowerCase();
  if (file.type === "application/pdf" || name.endsWith(".pdf")) {
    showToast(`Importing PDF "${file.name}"…`);
    const res = await store.uploadPdf(file);
    if (res.ok) showToast(`Imported ${res.pages} PDF slide${res.pages === 1 ? "" : "s"}`);
    else showToast(`PDF error: ${res.error || "failed"}`);
  } else if (file.type.startsWith("image/")) {
    const res = await store.uploadSlide(file);
    if (res.ok) showToast("Slide attached to current page");
    else showToast(`Upload error: ${res.error || "failed"}`);
  }
}

btnBackdrop.addEventListener("click", () => {
  if (store.page?.backdrop) {
    store.send({ type: "clear_backdrop" });
    showToast("Cleared slide backdrop");
  } else {
    fileInput.click();
  }
});
fileInput.addEventListener("change", () => {
  if (fileInput.files && fileInput.files[0]) handleFileImport(fileInput.files[0]);
  fileInput.value = "";
});

window.addEventListener("dragover", (e) => {
  if (!e.dataTransfer?.types?.includes("Files")) return;
  e.preventDefault();
  dropOverlay.classList.add("visible");
});
window.addEventListener("dragleave", (e) => {
  if (e.relatedTarget === null) dropOverlay.classList.remove("visible");
});
window.addEventListener("drop", (e) => {
  dropOverlay.classList.remove("visible");
  if (!e.dataTransfer?.files?.[0]) return;
  e.preventDefault();
  handleFileImport(e.dataTransfer.files[0]);
});

// LaTeX snippet modal & ⌘V clipboard paste (images & LaTeX)
function updateLatexPreview() {
  if (!latexPreview) return;
  const tex = (latexInput?.value || "").trim();
  if (!tex) {
    latexPreview.innerHTML = '<span style="color:var(--muted);font-size:12px">Preview appears here…</span>';
    return;
  }
  const pal = getTheme(store.view.theme).palette;
  const colorSlot = editingLayer ? (editingLayer.color || 0) : (store.tool.color || 0);
  const col = pal[colorSlot % pal.length];
  const { svg, ready } = renderTexToSvg(tex, col, 20);
  latexPreview.innerHTML = ready && svg
    ? svg
    : '<span style="color:var(--muted);font-size:12px">Loading TeX engine…</span>';
}

function closeLatexModal() {
  editingLayer = null;
  latexModal?.classList.add("closed");
}

function openLatexModal(initialTex = "", layerToEdit = null) {
  if (!latexModal) return;
  closePopovers();
  editingLayer = layerToEdit;
  const titleEl = latexModal.querySelector("h2");
  const submitBtn = document.getElementById("btn-insert-latex");
  if (titleEl) titleEl.textContent = layerToEdit ? "Edit LaTeX Equation" : "Insert LaTeX Equation";
  if (submitBtn) submitBtn.textContent = layerToEdit ? "Update Equation" : "Insert on Board";
  latexInput.value = initialTex;
  latexModal.classList.remove("closed");
  updateLatexPreview();
  setTimeout(() => { latexInput.focus(); latexInput.select(); }, 20);
}

async function commitLatexLayer() {
  const tex = (latexInput?.value || "").trim();
  if (!tex) return;
  try {
    const { blob, width, height } = await renderTexToPngBlob(tex, "#ffffff", 44);
    const res = await store.uploadLayer(blob, "equation.png");
    if (!res.ok) {
      showToast("Equation upload failed");
      return;
    }
    const boardAspect = Math.max(0.3, board.boardW / Math.max(1, board.boardH));
    if (editingLayer) {
      const targetId = editingLayer.id;
      const keepW = Math.min(0.85, Math.max(0.10, editingLayer.w || 0.35));
      const newH = Math.min(0.65, Math.max(0.04, (keepW * boardAspect) * (height / Math.max(1, width))));
      store.send({
        type: "update_layer",
        id: targetId,
        patch: { tex, src: res.url, w: keepW, h: newH },
      });
      closeLatexModal();
      showToast("Updated LaTeX equation");
      return;
    }
    const wNorm = Math.min(0.68, Math.max(0.16, (width / 1100)));
    const hNorm = Math.min(0.45, Math.max(0.05, (wNorm * boardAspect) * (height / Math.max(1, width))));
    store.send({
      type: "add_layer",
      layer: {
        kind: "latex",
        tex,
        src: res.url,
        color: store.tool.color || 0,
        x: Math.max(0.05, (1 - wNorm) * 0.5),
        y: Math.max(0.08, (1 - hNorm) * 0.35),
        w: wNorm,
        h: hNorm,
      },
    });
    closeLatexModal();
    showToast("Inserted LaTeX equation — drag, resize, or double-click to edit");
  } catch (err) {
    showToast(`LaTeX render error: ${err.message || err}`);
  }
}

document.getElementById("btn-latex")?.addEventListener("click", () => openLatexModal("", null));
document.getElementById("btn-close-latex")?.addEventListener("click", closeLatexModal);
latexModal?.addEventListener("click", (e) => {
  if (e.target === latexModal) closeLatexModal();
});
latexInput?.addEventListener("input", updateLatexPreview);
latexInput?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); commitLatexLayer(); }
  else if (e.key === "Escape") closeLatexModal();
});
document.getElementById("btn-insert-latex")?.addEventListener("click", commitLatexLayer);

async function pasteImageBlobAsLayer(blob) {
  const res = await store.uploadLayer(blob, "pasted.png");
  if (!res.ok) {
    showToast(`Paste upload failed: ${res.error || "error"}`);
    return;
  }
  const img = new Image();
  img.onload = () => {
    const boardAspect = Math.max(0.3, board.boardW / Math.max(1, board.boardH));
    const imgAspect = img.naturalWidth / Math.max(1, img.naturalHeight);
    let wNorm = 0.48;
    let hNorm = (wNorm * boardAspect) / imgAspect;
    if (hNorm > 0.55) {
      hNorm = 0.55;
      wNorm = (hNorm * imgAspect) / boardAspect;
    }
    store.send({
      type: "add_layer",
      layer: {
        kind: "image",
        src: res.url,
        x: Math.max(0.05, (1 - wNorm) * 0.5),
        y: Math.max(0.08, (1 - hNorm) * 0.4),
        w: Math.min(0.85, Math.max(0.1, wNorm)),
        h: Math.min(0.85, Math.max(0.08, hNorm)),
      },
    });
    showToast("Pasted image onto board — hover to drag/resize");
  };
  img.src = res.url;
}

window.addEventListener("paste", (e) => {
  if (e.target && (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA")) return;
  const items = e.clipboardData?.items || [];
  for (const it of items) {
    if (it.type && it.type.startsWith("image/")) {
      const file = it.getAsFile();
      if (file) {
        e.preventDefault();
        pasteImageBlobAsLayer(file);
        return;
      }
    }
  }
  const text = (e.clipboardData?.getData("text/plain") || "").trim();
  if (text && (text.startsWith("$") || text.includes("\\frac") || text.includes("\\sum") || text.includes("\\int") || text.includes("\\sqrt") || text.includes("\\"))) {
    e.preventDefault();
    openLatexModal(text);
  }
});

// Shortcuts modal
document.getElementById("btn-close-shortcuts").addEventListener("click", () => {
  shortcutsModal.classList.add("closed");
});
shortcutsModal.addEventListener("click", (e) => {
  if (e.target === shortcutsModal) shortcutsModal.classList.add("closed");
});

// Keyboard shortcuts
window.addEventListener("keydown", (e) => {
  if (e.target && (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA")) return;
  if (e.key === "Escape") {
    closePopovers();
    shortcutsModal.classList.add("closed");
    latexModal?.classList.add("closed");
    pagesDrawer.classList.add("closed");
    sessionsDrawer.classList.add("closed");
    return;
  }
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") {
    e.preventDefault();
    store.send({ type: e.shiftKey ? "redo" : "undo" });
    return;
  }
  if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.key.toLowerCase() === "c") {
    e.preventDefault();
    doCopyCurrentPng();
    return;
  }
  if ((e.metaKey || e.ctrlKey) && e.key === "0") {
    e.preventDefault();
    board.resetZoom();
    return;
  }
  if (e.metaKey || e.ctrlKey || e.altKey) return;

  if (e.code === "Space") {
    if (board.zoom > 1.001) {
      e.preventDefault();
      board.setSpacePan(true);
    }
    return;
  }

  const k = e.key.toLowerCase();
  if (e.key === "?") shortcutsModal.classList.toggle("closed");
  else if (k === "0") board.resetZoom();
  else if (k === "h") togglePresentation();
  else if (k === "d") store.send({ type: "set_view", view: { dualBoard: !store.view.dualBoard } });
  else if (k === "b") store.send({ type: "set_view", view: { theme: "slate" } });
  else if (k === "g") store.send({ type: "set_view", view: { theme: "chalkboard" } });
  else if (k === "m") store.send({ type: "set_view", view: { theme: "midnight" } });
  else if (k === "w") store.send({ type: "set_view", view: { theme: "paper" } });
  else if (k === "t") {
    const i = (TEMPLATES.indexOf(store.view.template) + 1) % TEMPLATES.length;
    store.send({ type: "set_view", view: { template: TEMPLATES[i] } });
  } else if (k === "r") {
    store.send({ type: "set_view", view: { rotation: ((store.view.rotation || 0) + 1) % 4 } });
  } else if (k === "p") store.send({ type: "set_tool", tool: "pen" });
  else if (k === "e") store.send({ type: "set_tool", tool: "eraser" });
  else if (k === "c") store.send({ type: "clear" });
  else if (k === "n") store.send({ type: "page_new" });
  else if (k === "l") board.setLaserKey(true);
  else if (e.key === "ArrowLeft") store.send({ type: "page_prev" });
  else if (e.key === "ArrowRight") store.send({ type: "page_next" });
  else if (k >= "1" && k <= "5") {
    store.send({ type: "set_tool", color: parseInt(k, 10) - 1, tool: store.tool.tool === "eraser" ? "pen" : store.tool.tool });
  }
});

window.addEventListener("keyup", (e) => {
  if (e.key.toLowerCase() === "l") board.setLaserKey(false);
  if (e.code === "Space") board.setSpacePan(false);
});

// ---- Kindle Control Center, Tailscale Auth Banner & Live Log Viewer ----
const kcStateBadge = document.getElementById("kc-state-badge");
const kcAuthBanner = document.getElementById("kc-auth-banner");
const kcAuthLink = document.getElementById("kc-auth-link");
const kcErrBanner = document.getElementById("kc-err-banner");
const kcConnectBtn = document.getElementById("kc-connect-btn");
const kcScanBtn = document.getElementById("kc-scan-btn");
const kcDiscovered = document.getElementById("kc-discovered");
const kcConfigDetails = document.getElementById("kc-config-details");
const kcHostSummary = document.getElementById("kc-host-summary");
const kcHostInput = document.getElementById("kc-host-input");
const kcShadowChk = document.getElementById("kc-shadow-chk");
const kcSaveBtn = document.getElementById("kc-save-btn");
const kcLogsPanel = document.getElementById("kc-logs-panel");
const kcLogPath = document.getElementById("kc-log-path");
const kcLogOutput = document.getElementById("kc-log-output");
const kcCopyLogsBtn = document.getElementById("kc-copy-logs-btn");
const kcLogsBtn = document.getElementById("kc-logs-btn");
const kcUpdateBtn = document.getElementById("kc-update-btn");
const kcQuitBtn = document.getElementById("kc-quit-btn");
const btnWelcomeConnect = document.getElementById("btn-welcome-connect");

let kcSelectedMode = "lan";
let kcLogsLoaded = false;
let kcAutoPrompted = false;
let kcLastSyncedCfgKey = "";
const kcLogLines = [];

function formatLogEntry(e) {
  return `[${e.ts || ""}] [${e.source || "slate"}] ${e.msg || ""}`;
}

function renderLogs() {
  if (!kcLogOutput) return;
  kcLogOutput.textContent = kcLogLines.length ? kcLogLines.map(formatLogEntry).join("\n") : "(No logs yet)";
  kcLogOutput.scrollTop = kcLogOutput.scrollHeight;
}

async function loadLogs() {
  try {
    const res = await store.fetchLogs();
    if (res.path && kcLogPath) kcLogPath.textContent = res.path;
    kcLogLines.length = 0;
    for (const ln of (res.lines || [])) kcLogLines.push(ln);
    kcLogsLoaded = true;
    renderLogs();
  } catch {}
}

function setKcModeUI(mode) {
  kcSelectedMode = mode || "lan";
  document.querySelectorAll("[data-kc-mode]").forEach(b => {
    b.classList.toggle("active", b.dataset.kcMode === kcSelectedMode);
  });
}

function updateKindlePopover() {
  if (!kindlePop) return;
  const ctl = store.kindleCtl;
  const devConnected = !!store.device?.connected;
  const state = devConnected ? "connected" : (ctl?.state || "idle");

  const labelMap = {
    idle: "Idle",
    checking: "Checking…",
    syncing: "Syncing…",
    auth_required: "Auth Required",
    connecting: "Launching…",
    connected: "Connected",
    error: "Error",
  };
  if (kcStateBadge) {
    kcStateBadge.textContent = labelMap[state] || state;
    kcStateBadge.className = "kc-badge " + (state === "connected" ? "live" : state === "error" ? "err" : state === "idle" ? "" : "busy");
  }

  const busy = state === "connected" || state === "connecting" || state === "checking" || state === "syncing" || state === "auth_required";
  if (kcConnectBtn) {
    kcConnectBtn.textContent = busy ? "Disconnect" : "Connect Scribe";
  }

  if (kcAuthBanner && kcAuthLink) {
    const url = ctl?.authUrl || "";
    kcAuthBanner.classList.toggle("hidden", !url);
    if (url) kcAuthLink.href = url;
  }

  if (kcErrBanner) {
    const err = (!devConnected && ctl?.error) ? ctl.error : "";
    kcErrBanner.classList.toggle("hidden", !err);
    kcErrBanner.textContent = err;
  }

  if (ctl) {
    if (kcHostSummary) kcHostSummary.textContent = ctl.host ? `${ctl.host} · ${ctl.mode.toUpperCase()}` : "not set";
    const cfgKey = `${ctl.host || ""}|${ctl.mode || "lan"}|${ctl.shadow ? "1" : "0"}`;
    if (cfgKey !== kcLastSyncedCfgKey) {
      kcLastSyncedCfgKey = cfgKey;
      if (kcHostInput && document.activeElement !== kcHostInput) {
        kcHostInput.value = ctl.host || "";
      }
      if (kcShadowChk && document.activeElement !== kcShadowChk) {
        kcShadowChk.checked = !!ctl.shadow;
      }
      setKcModeUI(ctl.mode || "lan");
    }
    if (kcConfigDetails && !ctl.configured && !kindlePop.classList.contains("closed")) {
      kcConfigDetails.open = true;
    }
    if (kcDiscovered) {
      const devs = ctl.discovered || [];
      kcDiscovered.classList.toggle("hidden", devs.length === 0);
      kcDiscovered.innerHTML = "";
      if (welcomeDiscoveredEl) {
        welcomeDiscoveredEl.classList.toggle("hidden", devs.length === 0);
        welcomeDiscoveredEl.innerHTML = "";
      }
      for (const d of devs) {
        const makeChip = (autoConnect) => {
          const chip = document.createElement("button");
          chip.type = "button";
          chip.className = "kc-dev-chip";
          chip.textContent = d.label || d.host;
          chip.title = autoConnect ? `Connect to ${d.host} (${d.mode})` : `Select ${d.host} (${d.mode})`;
          chip.addEventListener("click", async () => {
            if (kcHostInput) {
              kcHostInput.value = d.host;
              kcHostInput.dataset.synced = d.host;
            }
            setKcModeUI(d.mode || "lan");
            await store.saveKindleConfig({ host: d.host, mode: d.mode || "lan", name: d.label.split(" (")[0] });
            if (autoConnect) {
              showToast(`Connecting to ${d.host}…`);
              const res = await store.connectKindle({ host: d.host, mode: d.mode || "lan" });
              if (res.status) { store.kindleCtl = res.status; updateUI({ rebuildThumbs: false }); }
            } else {
              showToast(`Selected ${d.host}`);
            }
          });
          return chip;
        };
        kcDiscovered.appendChild(makeChip(false));
        if (welcomeDiscoveredEl) welcomeDiscoveredEl.appendChild(makeChip(true));
      }
    }
  }
}

function toggleKindlePopover(forceOpen = false) {
  if (!kindlePop) return;
  const open = forceOpen || kindlePop.classList.contains("closed");
  closePopovers(open ? kindlePop : null);
  kindlePop.classList.toggle("closed", !open);
  if (open) {
    updateKindlePopover();
    if (store.kindleCtl && !store.kindleCtl.configured && !(store.kindleCtl.discovered || []).length) {
      store.discoverKindle().catch(() => {});
    }
  }
}

statusPillBtn?.addEventListener("click", (e) => {
  e.stopPropagation();
  toggleKindlePopover();
});

btnWelcomeConnect?.addEventListener("click", async (e) => {
  e.stopPropagation();
  if (store.kindleCtl?.configured) {
    toggleKindlePopover(true);
    await store.connectKindle();
  } else {
    toggleKindlePopover(true);
    if (kcConfigDetails) kcConfigDetails.open = true;
    await store.discoverKindle();
  }
});

document.querySelectorAll("[data-kc-mode]").forEach(btn => {
  btn.addEventListener("click", () => setKcModeUI(btn.dataset.kcMode));
});

kcSaveBtn?.addEventListener("click", async () => {
  const host = (kcHostInput?.value || "").trim();
  const res = await store.saveKindleConfig({
    host,
    mode: kcSelectedMode,
    shadow: !!kcShadowChk?.checked,
  });
  if (res.status) {
    store.kindleCtl = res.status;
    updateUI({ rebuildThumbs: false });
  }
  showToast("Saved Kindle configuration");
});

kcConnectBtn?.addEventListener("click", async () => {
  const ctl = store.kindleCtl;
  const busy = store.device?.connected || (ctl && ["connecting", "checking", "syncing", "auth_required"].includes(ctl.state));
  if (busy) {
    showToast("Disconnecting Scribe…");
    const res = await store.disconnectKindle();
    if (res.status) { store.kindleCtl = res.status; updateUI({ rebuildThumbs: false }); }
    return;
  }
  const host = (kcHostInput?.value || "").trim();
  const cfg = host ? { host, mode: kcSelectedMode, shadow: !!kcShadowChk?.checked } : null;
  const res = await store.connectKindle(cfg);
  if (res.status) { store.kindleCtl = res.status; updateUI({ rebuildThumbs: false }); }
});

kcScanBtn?.addEventListener("click", async () => {
  kcScanBtn.disabled = true;
  kcScanBtn.textContent = "Scanning…";
  try {
    const res = await store.discoverKindle();
    if (res.status) { store.kindleCtl = res.status; updateUI({ rebuildThumbs: false }); }
    const n = (res.devices || []).length;
    showToast(n ? `Found ${n} Kindle device${n > 1 ? "s" : ""}` : "No online Scribe found on USB or Tailscale");
  } finally {
    kcScanBtn.disabled = false;
    kcScanBtn.textContent = "Scan";
  }
});

kcLogsBtn?.addEventListener("click", async () => {
  if (!kcLogsPanel) return;
  const opening = kcLogsPanel.classList.contains("hidden");
  kcLogsPanel.classList.toggle("hidden", !opening);
  store.send({ type: "subscribe_logs", enabled: opening });
  if (opening) await loadLogs();
});

kcCopyLogsBtn?.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(kcLogLines.map(formatLogEntry).join("\n"));
    showToast("Copied logs to clipboard");
  } catch {
    showToast("Copy unavailable");
  }
});

kcUpdateBtn?.addEventListener("click", async () => {
  kcUpdateBtn.disabled = true;
  kcUpdateBtn.textContent = "Updating…";
  try {
    const res = await store.updateSlate();
    if (res.status) { store.kindleCtl = res.status; updateUI({ rebuildThumbs: false }); }
    showToast(res.message || (res.ok ? "Updated!" : "Update failed"));
  } catch {
    showToast("Update failed");
  } finally {
    kcUpdateBtn.disabled = false;
    kcUpdateBtn.textContent = "Update";
  }
});

kcQuitBtn?.addEventListener("click", async () => {
  closePopovers();
  showToast("Stopping Slate & disconnecting Kindle…");
  await store.shutdownServer();
  stoppedOverlay?.classList.remove("closed");
  updateUI({ rebuildThumbs: false });
});

store.on("kindle_ctl", (ctl) => {
  updateUI({ rebuildThumbs: false });
  if (ctl && ctl.state === "auth_required" && ctl.authUrl) {
    toggleKindlePopover(true);
    showToast("Tailscale SSH approval required", "Approve ↗", () => {
      window.open(ctl.authUrl, "_blank", "noopener");
    });
  }
});

store.on("log_line", (entry) => {
  if (!entry) return;
  kcLogLines.push(entry);
  if (kcLogLines.length > 400) kcLogLines.shift();
  if (kcLogsPanel && !kcLogsPanel.classList.contains("hidden")) {
    renderLogs();
  }
});

store.on("page_state", ({ reason } = {}) => {
  if (reason === "clear") {
    showToast("Page cleared", "Undo", () => store.send({ type: "undo" }));
  }
});

store.on("snapshot", () => {
  if (kcLogsPanel && !kcLogsPanel.classList.contains("hidden")) {
    store.send({ type: "subscribe_logs", enabled: true });
    loadLogs();
  }
  if (!kcAutoPrompted && store.kindleCtl?.autoExit && !store.kindleCtl.configured && !store.device.connected) {
    kcAutoPrompted = true;
    // If the welcome card is hidden (e.g. returning to an existing session), open the setup popover
    if (!welcomeCard || welcomeCard.classList.contains("hidden")) {
      toggleKindlePopover(true);
    }
  }
});

// Close Kindle popover when clicking outside
document.addEventListener("pointerdown", (e) => {
  if (kindlePop && !kindlePop.classList.contains("closed")) {
    if (!kindlePop.contains(e.target) && !statusPillBtn?.contains(e.target)) {
      kindlePop.classList.add("closed");
    }
  }
});

updateUI();
store.connect();
