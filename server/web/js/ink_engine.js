// Slate Ink Engine: themes, procedural matte grain, One-Euro smoothing,
// velocity+pressure calligraphic ribbon rendering, and Shape Assist recognition.

export const THEMES = {
  slate: {
    label: "Slate",
    bg: "#15181e",
    dark: true,
    grid: "rgba(255,255,255,0.075)",
    palette: ["#f2efe6", "#7cc4fa", "#f9cf6b", "#f88379", "#72e3b4"],
    hiAlpha: 0.27,
    hoverRing: "rgba(255,255,255,0.52)",
  },
  chalkboard: {
    label: "Chalk",
    bg: "#152d25",
    dark: true,
    grid: "rgba(255,255,255,0.085)",
    palette: ["#f5f2e6", "#8ad0ff", "#ffe07d", "#ff9188", "#8ef0b8"],
    hiAlpha: 0.26,
    hoverRing: "rgba(255,255,255,0.52)",
  },
  midnight: {
    label: "Midnight",
    bg: "#0f172a",
    dark: true,
    grid: "rgba(148,163,184,0.12)",
    palette: ["#f8fafc", "#60a5fa", "#fbbf24", "#fb7185", "#34d399"],
    hiAlpha: 0.27,
    hoverRing: "rgba(248,250,252,0.52)",
  },
  paper: {
    label: "Paper",
    bg: "#faf7f0",
    dark: false,
    grid: "rgba(24,32,48,0.09)",
    palette: ["#1b1f27", "#1d4ed8", "#b45309", "#be123c", "#0f766e"],
    hiAlpha: 0.23,
    hoverRing: "rgba(27,31,39,0.45)",
  },
};

export const THEME_ORDER = ["slate", "chalkboard", "midnight", "paper"];
export const TEMPLATES = ["blank", "ruled", "dots", "graph"];
export const TEMPLATE_LABELS = { blank: "Blank", ruled: "Ruled", dots: "Dots", graph: "Graph" };

export function getTheme(name) {
  return THEMES[name] || THEMES.slate;
}

// Cached subtle matte chalk/paper stone grain tile
let _grainPatternDark = null;
let _grainPatternLight = null;

function buildGrainCanvas(alphaWhite, alphaBlack) {
  const c = document.createElement("canvas");
  c.width = 128;
  c.height = 128;
  const ctx = c.getContext("2d");
  const img = ctx.createImageData(128, 128);
  const d = img.data;
  let seed = 133791;
  for (let i = 0; i < d.length; i += 4) {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    const v = (seed >>> 24) & 255;
    if (v > 128) {
      d[i] = 255; d[i + 1] = 255; d[i + 2] = 255; d[i + 3] = Math.round(((v - 128) / 127) * alphaWhite);
    } else {
      d[i] = 0; d[i + 1] = 0; d[i + 2] = 0; d[i + 3] = Math.round(((128 - v) / 128) * alphaBlack);
    }
  }
  ctx.putImageData(img, 0, 0);
  return c;
}

export function getGrainPattern(ctx, isDark) {
  if (isDark) {
    if (!_grainPatternDark) _grainPatternDark = ctx.createPattern(buildGrainCanvas(9, 10), "repeat");
    return _grainPatternDark;
  }
  if (!_grainPatternLight) _grainPatternLight = ctx.createPattern(buildGrainCanvas(4, 7), "repeat");
  return _grainPatternLight;
}

// Coordinate rotation helpers
export function normToBoard(nx, ny, rotation, w, h) {
  let u = nx, v = ny;
  for (let i = 0; i < rotation; i++) {
    const nu = 1 - v;
    v = u;
    u = nu;
  }
  return [u * w, v * h];
}

export function boardToNorm(bx, by, rotation, w, h) {
  let u = Math.max(0, Math.min(1, bx / Math.max(1, w)));
  let v = Math.max(0, Math.min(1, by / Math.max(1, h)));
  for (let i = 0; i < (4 - rotation) % 4; i++) {
    const nu = 1 - v;
    v = u;
    u = nu;
  }
  return [u, v];
}

// One-Euro velocity-adaptive smoothing (removes EMR jitter without lag)
export function smoothScreenPoints(rawPts) {
  const n = rawPts.length;
  if (n <= 2) return rawPts;
  const out = [rawPts[0]];
  let fx = rawPts[0][0];
  let fy = rawPts[0][1];
  let fp = rawPts[0][2];

  const minCutoff = 0.28;
  const beta = 0.045;
  for (let i = 1; i < n - 1; i++) {
    const [x, y, p] = rawPts[i];
    const speed = Math.hypot(x - fx, y - fy);
    const alpha = Math.min(0.92, Math.max(minCutoff, minCutoff + beta * speed));
    fx = fx + alpha * (x - fx);
    fy = fy + alpha * (y - fy);
    fp = fp + 0.45 * (p - fp);
    out.push([fx, fy, fp]);
  }
  out.push(rawPts[n - 1]);
  return out;
}

export function baseStrokeRadius(stroke, pressure, minDim, speedPx = 0) {
  const scale = minDim / 900;
  const base = (stroke.width || 2.8) * scale;
  if (stroke.tool === "highlighter") return Math.max(6 * scale, base * 2.5);
  const p = Math.max(0.05, Math.min(1.0, pressure ?? 0.62));
  if (stroke.tool === "marker") {
    // Bold steady felt-tip marker
    return Math.max(1.8 * scale, base * 1.55 * (0.78 + 0.35 * p)) * 0.5;
  }
  if (stroke.tool === "pencil") {
    // Fine graphite/chalk sketching stroke
    return Math.max(0.75, base * 0.68 * (0.45 + 0.9 * p)) * 0.5;
  }
  // Subtle natural velocity thinning: fast flicks taper gracefully
  const velFactor = Math.max(0.76, 1.0 - Math.min(speedPx, 36) * 0.006);
  const diameter = Math.max(1.0, base * (0.40 + 1.08 * Math.pow(p, 0.82)) * velFactor);
  return diameter * 0.5;
}

// Compute left/right polygon outline for a calligraphic variable-width stroke
export function buildStrokeRibbon(stroke, rotation, boardW, boardH) {
  const pts = stroke.points;
  if (!pts || pts.length < 2) return null;

  const screenPts = pts.map(([nx, ny, p]) => {
    const [x, y] = normToBoard(nx, ny, rotation, boardW, boardH);
    return [x, y, p];
  });
  const smoothed = stroke.snapped ? screenPts : smoothScreenPoints(screenPts);

  // Deduplicate near-identical points so normals stay well-defined
  const clean = [smoothed[0]];
  for (let i = 1; i < smoothed.length; i++) {
    const prev = clean[clean.length - 1];
    if (Math.hypot(smoothed[i][0] - prev[0], smoothed[i][1] - prev[1]) >= 0.6 || i === smoothed.length - 1) {
      clean.push(smoothed[i]);
    }
  }
  if (clean.length < 2) return null;

  const minDim = Math.min(boardW, boardH);
  const left = [];
  const right = [];
  const radii = [];

  for (let i = 0; i < clean.length; i++) {
    const prev = clean[Math.max(0, i - 1)];
    const curr = clean[i];
    const next = clean[Math.min(clean.length - 1, i + 1)];
    let dx = next[0] - prev[0];
    let dy = next[1] - prev[1];
    const len = Math.hypot(dx, dy) || 1;
    dx /= len;
    dy /= len;

    const segDist = i > 0 ? Math.hypot(curr[0] - clean[i - 1][0], curr[1] - clean[i - 1][1]) : 0;
    let r = baseStrokeRadius(stroke, curr[2], minDim, segDist);
    // Gentle taper at stroke entry/release for crisp handwritten ends
    if (!stroke.snapped && clean.length >= 5) {
      if (i === 0) r *= 0.72;
      else if (i === clean.length - 1) r *= 0.68;
    }
    radii.push(r);
    const nx = -dy * r;
    const ny = dx * r;
    left.push([curr[0] + nx, curr[1] + ny]);
    right.push([curr[0] - nx, curr[1] - ny]);
  }
  return { clean, left, right, radii };
}

export function drawStroke(ctx, stroke, rotation, boardW, boardH, themeName) {
  const pts = stroke.points;
  if (!pts || pts.length === 0) return;
  const theme = getTheme(themeName);
  const color = theme.palette[(stroke.color || 0) % theme.palette.length];
  const isHi = stroke.tool === "highlighter";
  const minDim = Math.min(boardW, boardH);

  ctx.save();
  ctx.fillStyle = color;
  ctx.strokeStyle = color;
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  if (isHi) ctx.globalAlpha = theme.hiAlpha;
  else if (stroke.tool === "pencil") ctx.globalAlpha = 0.82;

  if (pts.length === 1) {
    const [x, y] = normToBoard(pts[0][0], pts[0][1], rotation, boardW, boardH);
    const r = baseStrokeRadius(stroke, pts[0][2], minDim);
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
    return;
  }

  if (isHi || stroke.snapped) {
    const w = baseStrokeRadius(stroke, 0.65, minDim) * 2;
    ctx.lineWidth = w;
    ctx.beginPath();
    const [x0, y0] = normToBoard(pts[0][0], pts[0][1], rotation, boardW, boardH);
    ctx.moveTo(x0, y0);
    for (let i = 1; i < pts.length; i++) {
      const [xi, yi] = normToBoard(pts[i][0], pts[i][1], rotation, boardW, boardH);
      ctx.lineTo(xi, yi);
    }
    ctx.stroke();
    ctx.restore();
    return;
  }

  const ribbon = buildStrokeRibbon(stroke, rotation, boardW, boardH);
  if (!ribbon) {
    const [x, y] = normToBoard(pts[0][0], pts[0][1], rotation, boardW, boardH);
    ctx.beginPath();
    ctx.arc(x, y, baseStrokeRadius(stroke, pts[0][2], minDim), 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
    return;
  }

  // Subtle soft chalk bloom on dark blackboard themes (skip on tiny thumbnails where it's invisible & costly)
  if (theme.dark && minDim >= 320) {
    ctx.shadowColor = color;
    ctx.shadowBlur = 0.7;
  }

  const { clean, left, right, radii } = ribbon;
  ctx.beginPath();
  ctx.moveTo(left[0][0], left[0][1]);
  for (let i = 1; i < left.length - 1; i++) {
    const mx = (left[i][0] + left[i + 1][0]) * 0.5;
    const my = (left[i][1] + left[i + 1][1]) * 0.5;
    ctx.quadraticCurveTo(left[i][0], left[i][1], mx, my);
  }
  ctx.lineTo(left[left.length - 1][0], left[left.length - 1][1]);
  ctx.lineTo(right[right.length - 1][0], right[right.length - 1][1]);
  for (let i = right.length - 2; i >= 1; i--) {
    const mx = (right[i][0] + right[i - 1][0]) * 0.5;
    const my = (right[i][1] + right[i - 1][1]) * 0.5;
    ctx.quadraticCurveTo(right[i][0], right[i][1], mx, my);
  }
  ctx.lineTo(right[0][0], right[0][1]);
  ctx.closePath();
  ctx.fill();

  // Round start & end caps
  ctx.beginPath();
  ctx.arc(clean[0][0], clean[0][1], radii[0], 0, Math.PI * 2);
  ctx.arc(clean[clean.length - 1][0], clean[clean.length - 1][1], radii[radii.length - 1], 0, Math.PI * 2);
  ctx.fill();

  ctx.restore();
}

export function renderPageBackground(
  ctx,
  boardW,
  boardH,
  themeName,
  template,
  backdropImg,
  chalkifySlides = false
) {
  const theme = getTheme(themeName);
  ctx.fillStyle = theme.bg;
  ctx.fillRect(0, 0, boardW, boardH);

  // Subtle vignette + procedural matte grain
  if (theme.dark) {
    const grad = ctx.createRadialGradient(
      boardW * 0.5, boardH * 0.45, Math.min(boardW, boardH) * 0.14,
      boardW * 0.5, boardH * 0.5, Math.max(boardW, boardH) * 0.78
    );
    grad.addColorStop(0, "rgba(255,255,255,0.028)");
    grad.addColorStop(1, "rgba(0,0,0,0.24)");
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, boardW, boardH);
  }
  const grain = getGrainPattern(ctx, theme.dark);
  if (grain) {
    ctx.fillStyle = grain;
    ctx.fillRect(0, 0, boardW, boardH);
  }

  // Optional slide backdrop (aspect-fit, with optional dark-mode "Chalkify" hue-preserving invert)
  if (backdropImg && backdropImg.complete && backdropImg.naturalWidth > 0) {
    const scale = Math.min(boardW / backdropImg.naturalWidth, boardH / backdropImg.naturalHeight);
    const dw = backdropImg.naturalWidth * scale;
    const dh = backdropImg.naturalHeight * scale;
    ctx.save();
    if (chalkifySlides && theme.dark) {
      ctx.filter = "invert(0.92) hue-rotate(180deg) contrast(1.06) brightness(0.92)";
      ctx.globalCompositeOperation = "screen";
      ctx.globalAlpha = 0.94;
    } else {
      ctx.globalAlpha = theme.dark ? 0.94 : 0.98;
    }
    ctx.drawImage(backdropImg, (boardW - dw) / 2, (boardH - dh) / 2, dw, dh);
    ctx.restore();
  }

  // Ruling template
  if (template && template !== "blank") {
    ctx.save();
    ctx.strokeStyle = theme.grid;
    ctx.fillStyle = theme.grid;
    ctx.lineWidth = 1;
    const step = Math.max(22, Math.round(Math.min(boardW, boardH) / 22));
    if (template === "ruled") {
      ctx.beginPath();
      for (let y = step * 1.5; y < boardH; y += step) {
        ctx.moveTo(0, Math.round(y) + 0.5);
        ctx.lineTo(boardW, Math.round(y) + 0.5);
      }
      ctx.stroke();
    } else if (template === "graph") {
      ctx.beginPath();
      for (let x = step; x < boardW; x += step) {
        ctx.moveTo(Math.round(x) + 0.5, 0);
        ctx.lineTo(Math.round(x) + 0.5, boardH);
      }
      for (let y = step; y < boardH; y += step) {
        ctx.moveTo(0, Math.round(y) + 0.5);
        ctx.lineTo(boardW, Math.round(y) + 0.5);
      }
      ctx.stroke();
    } else if (template === "dots") {
      for (let y = step; y < boardH; y += step) {
        for (let x = step; x < boardW; x += step) {
          ctx.beginPath();
          ctx.arc(x, y, 1.3, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    }
    ctx.restore();
  }
}

// Shape Assist: recognize clean geometric lines, ellipses/circles, and rectangles
export function recognizeShape(points, aspect = 1.0) {
  if (!points || points.length < 8) return null;
  const asp = Math.max(0.35, Math.min(3.0, Number(aspect) || 1.0));
  const invAsp = 1.0 / asp;
  const scaled = points.map(p => [p[0] * asp, p[1], p[2]]);
  const p0 = scaled[0];
  const pN = scaled[scaled.length - 1];
  const avgP = points.reduce((a, p) => a + (p[2] || 0.65), 0) / points.length;

  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
  let pathLen = 0;
  for (let i = 0; i < scaled.length; i++) {
    const [x, y] = scaled[i];
    if (x < minX) minX = x;
    if (x > maxX) maxX = x;
    if (y < minY) minY = y;
    if (y > maxY) maxY = y;
    if (i > 0) pathLen += Math.hypot(x - scaled[i - 1][0], y - scaled[i - 1][1]);
  }
  const bw = maxX - minX;
  const bh = maxY - minY;
  const diag = Math.hypot(bw, bh);
  if (diag < 0.055 || pathLen < 0.06) return null;

  // 1. Straight line check
  const direct = Math.hypot(pN[0] - p0[0], pN[1] - p0[1]);
  if (direct > 0.06 && pathLen / direct < 1.12) {
    let maxDev = 0;
    const dx = (pN[0] - p0[0]) / direct;
    const dy = (pN[1] - p0[1]) / direct;
    for (const pt of scaled) {
      const dev = Math.abs((pt[0] - p0[0]) * dy - (pt[1] - p0[1]) * dx);
      if (dev > maxDev) maxDev = dev;
    }
    if (maxDev / direct < 0.045) {
      let x1 = pN[0], y1 = pN[1];
      // Magnetic snap to horizontal or vertical within 4.5 deg
      const angle = Math.atan2(y1 - p0[1], x1 - p0[0]);
      const snapRad = (4.5 * Math.PI) / 180;
      if (Math.abs(angle) < snapRad || Math.abs(Math.abs(angle) - Math.PI) < snapRad) {
        y1 = p0[1];
      } else if (Math.abs(Math.abs(angle) - Math.PI / 2) < snapRad) {
        x1 = p0[0];
      }
      const out = [];
      for (let i = 0; i <= 24; i++) {
        const t = i / 24;
        out.push([(p0[0] + (x1 - p0[0]) * t) * invAsp, p0[1] + (y1 - p0[1]) * t, avgP]);
      }
      return { kind: "line", points: out };
    }
  }

  // Closed shape check (start & end close relative to bounding diagonal)
  const closeDist = Math.hypot(pN[0] - p0[0], pN[1] - p0[1]);
  if (closeDist < diag * 0.24 && bw > 0.04 && bh > 0.04) {
    const cx = (minX + maxX) * 0.5;
    const cy = (minY + maxY) * 0.5;
    const rx = bw * 0.5;
    const ry = bh * 0.5;

    // 2. Ellipse / Circle check
    let ellErrSum = 0;
    for (const pt of scaled) {
      const nx = (pt[0] - cx) / rx;
      const ny = (pt[1] - cy) / ry;
      ellErrSum += Math.abs(Math.hypot(nx, ny) - 1.0);
    }
    const meanEllErr = ellErrSum / scaled.length;

    // 3. Rectangle check (distance of each point to nearest box edge)
    let rectErrSum = 0;
    for (const pt of scaled) {
      const d = Math.min(
        Math.abs(pt[0] - minX),
        Math.abs(pt[0] - maxX),
        Math.abs(pt[1] - minY),
        Math.abs(pt[1] - maxY)
      );
      rectErrSum += d / diag;
    }
    const meanRectErr = rectErrSum / scaled.length;

    if (meanEllErr < 0.14 && meanEllErr < meanRectErr * 1.15) {
      const isCircle = Math.abs(rx - ry) / Math.max(rx, ry) < 0.16;
      const frx = isCircle ? (rx + ry) * 0.5 : rx;
      const fry = isCircle ? frx : ry;
      const out = [];
      for (let i = 0; i <= 64; i++) {
        const a = (i / 64) * Math.PI * 2;
        out.push([
          Math.max(0, Math.min(1, (cx + frx * Math.cos(a)) * invAsp)),
          Math.max(0, Math.min(1, cy + fry * Math.sin(a))),
          avgP,
        ]);
      }
      return { kind: isCircle ? "circle" : "ellipse", points: out };
    }

    if (meanRectErr < 0.045) {
      const corners = [
        [minX * invAsp, minY],
        [maxX * invAsp, minY],
        [maxX * invAsp, maxY],
        [minX * invAsp, maxY],
        [minX * invAsp, minY],
      ];
      const out = [];
      for (let e = 0; e < 4; e++) {
        const [ax, ay] = corners[e];
        const [bx, by] = corners[e + 1];
        for (let i = 0; i < 12; i++) {
          const t = i / 12;
          out.push([ax + (bx - ax) * t, ay + (by - ay) * t, avgP]);
        }
      }
      out.push([minX, minY, avgP]);
      return { kind: "rectangle", points: out };
    }
  }
  return null;
}
