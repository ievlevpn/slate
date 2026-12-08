// Presenter Studio UI controller: toolbar, thumbnails, sessions, settings, slides & shortcuts.

import { BoardView } from "./board_view.js";
import { downloadCurrentPng, downloadCurrentSvg } from "./exporter.js";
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
const board = new BoardView(store, {
  isStage: false,
  onToast: showToast,
  onEditLayer: (ly) => {
    if (ly && ly.kind === "latex") openLatexModal(ly.tex || "", ly);
  },
});

// DOM elements
const sessionTitleEl = document.getElementById("session-title");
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
const sessionsDrawer = document.getElementById("sessions-drawer");
const sessionsList = document.getElementById("sessions-list");
const settingsPop = document.getElementById("settings-popover");
const exportPop = document.getElementById("export-popover");
const shortcutsModal = document.getElementById("shortcuts-modal");
const dropOverlay = document.getElementById("drop-overlay");
const fileInput = document.getElementById("file-input");
const welcomeCard = document.getElementById("welcome-card");
const welcomeCmdEl = document.getElementById("welcome-cmd");
const btnCopyCmd = document.getElementById("btn-copy-cmd");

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
  for (const el of [settingsPop, exportPop]) {
    if (el !== except) el.classList.add("closed");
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
  const emptyBoard = store.pageCount <= 1 && (!store.page?.strokes || store.page.strokes.length === 0) && !store.page?.backdrop && !store.activeStroke;
  welcomeCard.classList.toggle("hidden", store.device.connected || !emptyBoard);
}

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

  // Device status pill + battery telemetry
  if (!store.wsOpen) {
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
  } else {
    statusDot.className = "dot";
    statusTitle.textContent = "Waiting for Scribe";
    statusMeta.textContent = "mouse draw ready";
    batteryBadge.classList.remove("visible");
  }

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

    const isLand = getThumbAspect(pg) > 1.0;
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
for (const ev of ["snapshot", "view", "page_state"]) {
  store.on(ev, () => updateUI({ rebuildThumbs: true }));
}
for (const ev of ["status", "device", "tool"]) {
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
  if (!settingsPop.contains(e.target) && !exportPop.contains(e.target)) {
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

// Export actions (with optional Page Range)
function downloadLecturePdf(themeOverride = "") {
  const qs = new URLSearchParams();
  if (themeOverride) qs.set("theme", themeOverride);
  const fVal = pdfFromInput?.value?.trim();
  const tVal = pdfToInput?.value?.trim();
  if (fVal) qs.set("from", fVal);
  if (tVal) qs.set("to", tVal);
  qs.set("t", String(Date.now()));
  const a = document.createElement("a");
  a.href = `/api/export/pdf?${qs.toString()}`;
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
}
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
  if (e.metaKey || e.ctrlKey || e.altKey) return;

  const k = e.key.toLowerCase();
  if (e.key === "?") shortcutsModal.classList.toggle("closed");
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
});

updateUI();
store.connect();
