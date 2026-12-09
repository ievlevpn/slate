// Crisp variable-width SVG, HiDPI PNG, and multi-page Lecture Notes PDF exporter.

import {
  baseStrokeRadius,
  buildStrokeRibbon,
  drawStroke,
  getTheme,
  normToBoard,
  renderPageBackground,
} from "./ink_engine.js";

function fmtSvg(v) {
  const s = v.toFixed(1);
  if (s === "-0.0") return "0";
  return s.endsWith(".0") ? s.slice(0, -2) : s;
}

function simplifyPts2D(pts, eps) {
  const n = pts.length;
  if (n <= 2) return pts;
  const eps2 = eps * eps;
  const keep = new Uint8Array(n);
  keep[0] = 1;
  keep[n - 1] = 1;
  const stack = [[0, n - 1]];
  while (stack.length) {
    const [a, b] = stack.pop();
    if (b - a <= 1) continue;
    const ax = pts[a][0], ay = pts[a][1];
    const dx = pts[b][0] - ax, dy = pts[b][1] - ay;
    const l2 = dx * dx + dy * dy;
    let maxD2 = -1, idx = -1;
    for (let i = a + 1; i < b; i++) {
      const px = pts[i][0], py = pts[i][1];
      let d2;
      if (l2 === 0) {
        d2 = (px - ax) * (px - ax) + (py - ay) * (py - ay);
      } else {
        let t = ((px - ax) * dx + (py - ay) * dy) / l2;
        if (t < 0) t = 0;
        else if (t > 1) t = 1;
        const qx = ax + t * dx, qy = ay + t * dy;
        d2 = (px - qx) * (px - qx) + (py - qy) * (py - qy);
      }
      if (d2 > maxD2) {
        maxD2 = d2;
        idx = i;
      }
    }
    if (maxD2 > eps2) {
      keep[idx] = 1;
      stack.push([a, idx], [idx, b]);
    }
  }
  const out = [];
  for (let i = 0; i < n; i++) if (keep[i]) out.push(pts[i]);
  return out;
}

function strokeToSvgElement(stroke, rotation, w, h, themeName) {
  const pts = stroke.points || [];
  if (!pts.length) return "";
  const theme = getTheme(themeName);
  const col = theme.palette[(stroke.color || 0) % theme.palette.length];
  const op =
    stroke.tool === "highlighter"
      ? ` opacity="${theme.hiAlpha}"`
      : stroke.tool === "pencil"
        ? ` opacity="0.82"`
        : "";
  const minDim = Math.min(w, h);
  const eps = Math.max(0.22, minDim / 3600);

  if (pts.length === 1) {
    const [x, y] = normToBoard(pts[0][0], pts[0][1], rotation, w, h);
    const r = fmtSvg(baseStrokeRadius(stroke, pts[0][2], minDim));
    return `<circle cx="${fmtSvg(x)}" cy="${fmtSvg(y)}" r="${r}" fill="${col}"${op}/>`;
  }

  if (stroke.tool === "highlighter" || stroke.snapped) {
    const sw = fmtSvg(baseStrokeRadius(stroke, 0.65, minDim) * 2);
    const mapped = pts.map(([nx, ny]) => normToBoard(nx, ny, rotation, w, h));
    const simp = simplifyPts2D(mapped, eps);
    let d = `M${fmtSvg(simp[0][0])} ${fmtSvg(simp[0][1])}`;
    for (let i = 1; i < simp.length; i++) {
      d += `L${fmtSvg(simp[i][0])} ${fmtSvg(simp[i][1])}`;
    }
    return `<path d="${d}" fill="none" stroke="${col}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"${op}/>`;
  }

  // Filled pressure-variable vector ribbon (sub-pixel simplified contour)
  const ribbon = buildStrokeRibbon(stroke, rotation, w, h);
  if (!ribbon) return "";
  const { clean, left, right, radii } = ribbon;
  const sLeft = simplifyPts2D(left, eps);
  const sRight = simplifyPts2D(right, eps);
  let d = `M${fmtSvg(sLeft[0][0])} ${fmtSvg(sLeft[0][1])}`;
  for (let i = 1; i < sLeft.length; i++) {
    d += `L${fmtSvg(sLeft[i][0])} ${fmtSvg(sLeft[i][1])}`;
  }
  for (let i = sRight.length - 1; i >= 0; i--) {
    d += `L${fmtSvg(sRight[i][0])} ${fmtSvg(sRight[i][1])}`;
  }
  d += "Z";
  const c0 = `<circle cx="${fmtSvg(clean[0][0])}" cy="${fmtSvg(clean[0][1])}" r="${fmtSvg(radii[0])}" fill="${col}"${op}/>`;
  const cN = `<circle cx="${fmtSvg(clean[clean.length - 1][0])}" cy="${fmtSvg(clean[clean.length - 1][1])}" r="${fmtSvg(radii[radii.length - 1])}" fill="${col}"${op}/>`;
  return `<path d="${d}" fill="${col}"${op}/>${c0}${cN}`;
}

export function buildPageSvg(page, w, h, view, backdropDataUrl = null) {
  const theme = getTheme(view.theme);
  const bgImg = backdropDataUrl
    ? `<image href="${backdropDataUrl}" x="0" y="0" width="${w}" height="${h}" preserveAspectRatio="xMidYMid meet"/>\n  `
    : "";
  const allStrokes = page.strokes || [];
  const ordered = [
    ...allStrokes.filter(s => s.tool === "highlighter"),
    ...allStrokes.filter(s => s.tool !== "highlighter"),
  ];
  const body = ordered
    .map(s => strokeToSvgElement(s, view.rotation || 0, w, h, view.theme))
    .filter(Boolean)
    .join("\n  ");
  return `<?xml version="1.0" encoding="UTF-8"?>\n` +
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}">\n` +
    `  <rect width="100%" height="100%" fill="${theme.bg}"/>\n` +
    `  ${bgImg}${body}\n</svg>\n`;
}

export function downloadCurrentSvg(store, boardW, boardH) {
  const svg = buildPageSvg(store.page, Math.round(boardW), Math.round(boardH), store.view);
  const blob = new Blob([svg], { type: "image/svg+xml" });
  const a = document.createElement("a");
  a.download = `slate-page-${store.pageIndex + 1}.svg`;
  a.href = URL.createObjectURL(blob);
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
}

export function downloadCurrentPng(store, boardView) {
  const out = document.createElement("canvas");
  out.width = boardView.live.bg.width;
  out.height = boardView.live.bg.height;
  const ctx = out.getContext("2d");
  ctx.drawImage(boardView.live.bg, 0, 0);
  ctx.drawImage(boardView.live.ink, 0, 0);
  const a = document.createElement("a");
  a.download = `slate-page-${store.pageIndex + 1}.png`;
  a.href = out.toDataURL("image/png");
  a.click();
}

export async function copyCurrentPagePng(boardView) {
  if (!navigator.clipboard || typeof ClipboardItem === "undefined") {
    return { ok: false, error: "Clipboard image copy unavailable in this browser" };
  }
  const out = document.createElement("canvas");
  out.width = boardView.live.bg.width;
  out.height = boardView.live.bg.height;
  const ctx = out.getContext("2d");
  ctx.drawImage(boardView.live.bg, 0, 0);
  ctx.drawImage(boardView.live.ink, 0, 0);
  const blob = await new Promise((resolve) => out.toBlob(resolve, "image/png"));
  if (!blob) return { ok: false, error: "Failed to render page PNG" };
  try {
    await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
    return { ok: true };
  } catch (err) {
    return { ok: false, error: err?.message || "Clipboard permission denied" };
  }
}

async function loadImage(url) {
  return new Promise((resolve) => {
    if (!url) return resolve(null);
    const img = new Image();
    img.crossOrigin = "anonymous";
    img.onload = () => resolve(img);
    img.onerror = () => resolve(null);
    img.src = url;
  });
}

// Multi-page crisp lecture PDF export via native browser print-to-PDF sheet
export async function exportDeckPdf(store) {
  const view = store.view;
  const theme = getTheme(view.theme);
  const dw = store.device.width || 1860;
  const dh = store.device.height || 2480;
  const defaultAspect = dw / dh;

  const win = window.open("", "_blank");
  if (!win) {
    alert("Pop-up blocked — please allow pop-ups for 127.0.0.1 to export PDF.");
    return;
  }

  const pageImgs = [];
  let landCount = 0;
  for (const page of store.pages) {
    const rawAspect = (typeof page.aspect === "number" && page.aspect >= 0.35 && page.aspect <= 3.0)
      ? page.aspect
      : defaultAspect;
    const aspect = (view.rotation % 2 === 1) ? (1 / rawAspect) : rawAspect;
    if (aspect >= 1.0) landCount += 1;
    const pageW = aspect >= 1.0 ? 1400 : Math.round(1400 * aspect);
    const pageH = aspect >= 1.0 ? Math.round(1400 / aspect) : 1400;
    const c = document.createElement("canvas");
    c.width = pageW;
    c.height = pageH;
    const ctx = c.getContext("2d");
    const backdrop = await loadImage(page.backdrop);
    renderPageBackground(ctx, pageW, pageH, view.theme, view.template, backdrop, !!view.chalkifySlides);
    for (const ly of (page.layers || [])) {
      if (!ly.src) continue;
      const img = await loadImage(ly.src);
      if (!img || !img.naturalWidth) continue;
      const bx = (ly.x || 0) * pageW;
      const by = (ly.y || 0) * pageH;
      const bw = (ly.w || 0.35) * pageW;
      const bh = (ly.h || 0.2) * pageH;
      const sc = Math.min(bw / img.naturalWidth, bh / img.naturalHeight);
      const dw = img.naturalWidth * sc;
      const dh = img.naturalHeight * sc;
      ctx.drawImage(img, bx + (bw - dw) * 0.5, by + (bh - dh) * 0.5, dw, dh);
    }
    const pageStrokes = page.strokes || [];
    for (const s of pageStrokes) {
      if (s.tool === "highlighter") drawStroke(ctx, s, view.rotation || 0, pageW, pageH, view.theme);
    }
    for (const s of pageStrokes) {
      if (s.tool !== "highlighter") drawStroke(ctx, s, view.rotation || 0, pageW, pageH, view.theme);
    }
    pageImgs.push(c.toDataURL("image/png"));
  }
  const landscape = landCount >= pageImgs.length / 2;

  const title = (store.session?.title || "Slate Lecture").replace(/[<>]/g, "");
  const sheets = pageImgs
    .map(
      (src, i) => `
      <section class="sheet">
        <img src="${src}" alt="Page ${i + 1}" />
        <span class="pg">${i + 1} / ${pageImgs.length}</span>
      </section>`
    )
    .join("");

  win.document.write(`<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8" />
<title>${title}</title>
<style>
  @page { size: ${landscape ? "landscape" : "portrait"}; margin: 0; }
  html, body { margin: 0; padding: 0; background: ${theme.bg}; }
  .sheet {
    position: relative;
    width: 100vw;
    height: 100vh;
    page-break-after: always;
    break-after: page;
    display: flex;
    align-items: center;
    justify-content: center;
    background: ${theme.bg};
    overflow: hidden;
  }
  .sheet:last-child { page-break-after: auto; break-after: auto; }
  .sheet img { max-width: 100%; max-height: 100%; object-fit: contain; display: block; }
  .pg {
    position: absolute; bottom: 12px; right: 16px;
    font: 500 12px -apple-system, system-ui, sans-serif;
    color: ${theme.dark ? "rgba(255,255,255,0.45)" : "rgba(20,24,32,0.45)"};
  }
</style>
</head>
<body>
${sheets}
<script>window.onload = () => setTimeout(() => window.print(), 200);</script>
</body>
</html>`);
  win.document.close();
}
