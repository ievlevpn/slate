// Crisp variable-width SVG, HiDPI PNG, and multi-page Lecture Notes PDF exporter.

import {
  baseStrokeRadius,
  buildStrokeRibbon,
  drawStroke,
  getTheme,
  normToBoard,
  renderPageBackground,
} from "./ink_engine.js";

function strokeToSvgElement(stroke, rotation, w, h, themeName) {
  const pts = stroke.points || [];
  if (!pts.length) return "";
  const theme = getTheme(themeName);
  const col = theme.palette[(stroke.color || 0) % theme.palette.length];
  const op = stroke.tool === "highlighter" ? ` opacity="${theme.hiAlpha}"` : "";
  const minDim = Math.min(w, h);

  if (pts.length === 1) {
    const [x, y] = normToBoard(pts[0][0], pts[0][1], rotation, w, h);
    const r = baseStrokeRadius(stroke, pts[0][2], minDim).toFixed(2);
    return `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${r}" fill="${col}"${op}/>`;
  }

  if (stroke.tool === "highlighter" || stroke.snapped) {
    const sw = (baseStrokeRadius(stroke, 0.65, minDim) * 2).toFixed(2);
    const [x0, y0] = normToBoard(pts[0][0], pts[0][1], rotation, w, h);
    let d = `M ${x0.toFixed(1)} ${y0.toFixed(1)}`;
    for (let i = 1; i < pts.length; i++) {
      const [xi, yi] = normToBoard(pts[i][0], pts[i][1], rotation, w, h);
      d += ` L ${xi.toFixed(1)} ${yi.toFixed(1)}`;
    }
    return `<path d="${d}" fill="none" stroke="${col}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"${op}/>`;
  }

  // Filled pressure-variable vector ribbon
  const ribbon = buildStrokeRibbon(stroke, rotation, w, h);
  if (!ribbon) return "";
  const { clean, left, right, radii } = ribbon;
  let d = `M ${left[0][0].toFixed(1)} ${left[0][1].toFixed(1)}`;
  for (let i = 1; i < left.length; i++) {
    d += ` L ${left[i][0].toFixed(1)} ${left[i][1].toFixed(1)}`;
  }
  for (let i = right.length - 1; i >= 0; i--) {
    d += ` L ${right[i][0].toFixed(1)} ${right[i][1].toFixed(1)}`;
  }
  d += " Z";
  const c0 = `<circle cx="${clean[0][0].toFixed(1)}" cy="${clean[0][1].toFixed(1)}" r="${radii[0].toFixed(2)}" fill="${col}"/>`;
  const cN = `<circle cx="${clean[clean.length - 1][0].toFixed(1)}" cy="${clean[clean.length - 1][1].toFixed(1)}" r="${radii[radii.length - 1].toFixed(2)}" fill="${col}"/>`;
  return `<path d="${d}" fill="${col}"/>${c0}${cN}`;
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
  for (const page of store.pages) {
    const rawAspect = (typeof page.aspect === "number" && page.aspect >= 0.35 && page.aspect <= 3.0)
      ? page.aspect
      : defaultAspect;
    const aspect = (view.rotation % 2 === 1) ? (1 / rawAspect) : rawAspect;
    const pageW = aspect >= 1.0 ? 1400 : Math.round(1400 * aspect);
    const pageH = aspect >= 1.0 ? Math.round(1400 / aspect) : 1400;
    const c = document.createElement("canvas");
    c.width = pageW;
    c.height = pageH;
    const ctx = c.getContext("2d");
    const backdrop = await loadImage(page.backdrop);
    renderPageBackground(ctx, pageW, pageH, view.theme, view.template, backdrop);
    const pageStrokes = page.strokes || [];
    for (const s of pageStrokes) {
      if (s.tool === "highlighter") drawStroke(ctx, s, view.rotation || 0, pageW, pageH, view.theme);
    }
    for (const s of pageStrokes) {
      if (s.tool !== "highlighter") drawStroke(ctx, s, view.rotation || 0, pageW, pageH, view.theme);
    }
    pageImgs.push(c.toDataURL("image/png"));
  }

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
