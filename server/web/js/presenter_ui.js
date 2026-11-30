// Presenter Studio UI controller: toolbar, thumbnails, sessions, settings, slides & shortcuts.

import { BoardView } from "./board_view.js";
import { downloadCurrentPng, downloadCurrentSvg } from "./exporter.js";
import {
  drawStroke,
  getTheme,
  renderPageBackground,
  TEMPLATES,
  TEMPLATE_LABELS,
  THEME_ORDER,
} from "./ink_engine.js";
import { SlateStore } from "./ws_client.js";

const store = new SlateStore();

const toastEl = document.getElementById("toast");
let toastTimer = null;
function showToast(msg) {
  toastEl.textContent = msg;
  toastEl.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastEl.classList.remove("show"), 2200);
}

const board = new BoardView(store, { isStage: false, onToast: showToast });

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
const btnTheme = document.getElementById("btn-theme");
const btnTemplate = document.getElementById("btn-template");
const btnBackdrop = document.getElementById("btn-backdrop");

const pagesDrawer = document.getElementById("pages-drawer");
const pagesList = document.getElementById("pages-list");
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

function updateUI() {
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
  btnUndo.disabled = !store.page?.canUndo;
  btnRedo.disabled = !store.page?.canRedo;
  btnDual.classList.toggle("active", !!view.dualBoard);
  btnTheme.querySelector("span").textContent = getTheme(view.theme).label;
  btnTemplate.querySelector("span").textContent = TEMPLATE_LABELS[view.template] || "Blank";
  btnBackdrop.classList.toggle("active", !!store.page?.backdrop);

  // Tools
  document.querySelectorAll("[data-tool]").forEach(b => {
    b.classList.toggle("active", b.dataset.tool === tool.tool);
  });

  // Swatches
  const pal = getTheme(view.theme).palette;
  swatchesEl.innerHTML = "";
  pal.forEach((hex, idx) => {
    const el = document.createElement("button");
    el.className = "swatch" + (tool.color === idx ? " active" : "");
    el.style.background = hex;
    el.title = `Color ${idx + 1} (key ${idx + 1})`;
    el.addEventListener("click", () => {
      store.send({ type: "set_tool", color: idx, tool: tool.tool === "eraser" ? "pen" : tool.tool });
    });
    swatchesEl.appendChild(el);
  });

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
  document.getElementById("chk-stage-hover").checked = !!view.stageHoverDot;
  const crop = view.crop || { top: 0, bottom: 0, left: 0, right: 0 };
  for (const side of ["top", "bottom", "left", "right"]) {
    const pct = Math.round((crop[side] || 0) * 100);
    const inp = document.getElementById(`crop-${side}`);
    const val = document.getElementById(`crop-${side}-val`);
    if (inp) inp.value = String(pct);
    if (val) val.textContent = `${pct}%`;
  }

  if (!pagesDrawer.classList.contains("closed")) {
    renderThumbnails();
  }

  // Show gentle welcome card only while waiting on a completely blank first session
  if (welcomeCard) {
    const emptyBoard = store.pageCount <= 1 && (!store.page?.strokes || store.page.strokes.length === 0) && !store.page?.backdrop && !store.activeStroke;
    welcomeCard.classList.toggle("hidden", device.connected || !emptyBoard);
  }
}

function renderThumbnails() {
  pagesList.innerHTML = "";
  const { view } = store;
  store.pages.forEach((pg, idx) => {
    const card = document.createElement("div");
    card.className = "thumb-card" + (idx === store.pageIndex ? " active" : "");

    const c = document.createElement("canvas");
    c.width = 220;
    c.height = 165;
    const ctx = c.getContext("2d");
    renderPageBackground(ctx, 220, 165, view.theme, view.template, null);
    const drawThumbStrokes = (strokes) => {
      for (const s of strokes) {
        if (s.tool === "highlighter") drawStroke(ctx, s, view.rotation || 0, 220, 165, view.theme);
      }
      for (const s of strokes) {
        if (s.tool !== "highlighter") drawStroke(ctx, s, view.rotation || 0, 220, 165, view.theme);
      }
    };
    if (pg.backdrop) {
      const img = new Image();
      img.onload = () => {
        renderPageBackground(ctx, 220, 165, view.theme, view.template, img);
        drawThumbStrokes(pg.strokes || []);
      };
      img.src = pg.backdrop;
    }
    drawThumbStrokes(pg.strokes || []);

    const foot = document.createElement("div");
    foot.className = "thumb-foot";
    const lbl = document.createElement("span");
    lbl.textContent = `Page ${idx + 1}${pg.backdrop ? " · Slide" : ""}`;
    const acts = document.createElement("div");
    acts.className = "thumb-actions";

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
      store.send({ type: "page_delete", index: idx });
    });

    acts.append(dupBtn, delBtn);
    foot.append(lbl, acts);
    card.append(c, foot);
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

// Store subscriptions
for (const ev of ["snapshot", "status", "device", "tool", "view", "history", "page_state", "stroke_start", "stroke_end"]) {
  store.on(ev, updateUI);
}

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

btnTheme.addEventListener("click", () => {
  const i = (THEME_ORDER.indexOf(store.view.theme) + 1) % THEME_ORDER.length;
  store.send({ type: "set_view", view: { theme: THEME_ORDER[i] } });
});

btnTemplate.addEventListener("click", () => {
  const i = (TEMPLATES.indexOf(store.view.template) + 1) % TEMPLATES.length;
  store.send({ type: "set_view", view: { template: TEMPLATES[i] } });
});

document.getElementById("btn-rotate").addEventListener("click", () => {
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
document.getElementById("chk-stage-hover").addEventListener("change", (e) => {
  store.send({ type: "set_view", view: { stageHoverDot: e.target.checked } });
});
for (const side of ["top", "bottom", "left", "right"]) {
  const inp = document.getElementById(`crop-${side}`);
  inp.addEventListener("input", () => {
    const pct = parseInt(inp.value, 10) || 0;
    document.getElementById(`crop-${side}-val`).textContent = `${pct}%`;
    store.send({ type: "set_view", view: { crop: { [side]: pct / 100 } } });
  });
}

// Export actions
function downloadLecturePdf(themeOverride = "") {
  const qs = new URLSearchParams();
  if (themeOverride) qs.set("theme", themeOverride);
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
  e.preventDefault();
  dropOverlay.classList.add("visible");
});
window.addEventListener("dragleave", (e) => {
  if (e.relatedTarget === null) dropOverlay.classList.remove("visible");
});
window.addEventListener("drop", (e) => {
  e.preventDefault();
  dropOverlay.classList.remove("visible");
  if (e.dataTransfer?.files?.[0]) handleFileImport(e.dataTransfer.files[0]);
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
