// Zero-dependency offline LaTeX math -> crisp SVG & HiDPI transparent PNG renderer.
// Supports \frac, \sqrt, \sum/\int/\prod/\lim with sub/superscripts, accents (\hat,\bar,\tilde,\vec),
// \mathbb, \mathcal, \mathrm/\text, Greek letters, and standard mathematical symbols.

const SYMBOLS = {
  // Lowercase Greek
  alpha: "α", beta: "β", gamma: "γ", delta: "δ", epsilon: "ϵ", varepsilon: "ε",
  zeta: "ζ", eta: "η", theta: "θ", vartheta: "ϑ", iota: "ι", kappa: "κ",
  lambda: "λ", mu: "μ", nu: "ν", xi: "ξ", pi: "π", varpi: "ϖ", rho: "ρ",
  varrho: "ϱ", sigma: "σ", varsigma: "ς", tau: "τ", upsilon: "υ", phi: "ϕ",
  varphi: "φ", chi: "χ", psi: "ψ", omega: "ω",
  // Uppercase Greek
  Gamma: "Γ", Delta: "Δ", Theta: "Θ", Lambda: "Λ", Xi: "Ξ", Pi: "Π",
  Sigma: "Σ", Upsilon: "Υ", Phi: "Φ", Psi: "Ψ", Omega: "Ω",
  // Operators & relations
  infty: "∞", partial: "∂", nabla: "∇", pm: "±", mp: "∓", times: "×",
  cdot: "·", cdotp: "·", div: "÷", circ: "∘", bullet: "•", star: "⋆",
  le: "≤", leq: "≤", ge: "≥", geq: "≥", ne: "≠", neq: "≠", approx: "≈",
  equiv: "≡", sim: "∼", simeq: "≃", cong: "≅", propto: "∝", ll: "≪", gg: "≫",
  in: "∈", notin: "∉", ni: "∋", subset: "⊂", supset: "⊃", subseteq: "⊆", supseteq: "⊇",
  cup: "∪", cap: "∩", setminus: "∖", emptyset: "∅", varnothing: "∅",
  to: "→", rightarrow: "→", leftarrow: "←", leftrightarrow: "↔", mapsto: "↦",
  Rightarrow: "⇒", Leftarrow: "⇐", Leftrightarrow: "⇔", iff: "⇔", implies: "⇒",
  forall: "∀", exists: "∃", neg: "¬", lnot: "¬", land: "∧", lor: "∨",
  oplus: "⊕", otimes: "⊗", odot: "⊙", perp: "⊥", parallel: "∥", angle: "∠",
  ell: "ℓ", hbar: "ℏ", Re: "ℜ", Im: "ℑ", aleph: "ℵ", wp: "℘",
  dots: "…", ldots: "…", cdots: "⋯", vdots: "⋮", ddots: "⋱",
  langle: "⟨", rangle: "⟩", lfloor: "⌊", rfloor: "⌋", lceil: "⌈", rceil: "⌉",
  "{": "{", "}": "}", ",": " ", ";": " ", ":": " ", "!": "", quad: "  ", qquad: "    ",
  " ": " ", "%": "%", "_": "_", "&": "&", "#": "#",
};

const BIG_OPS = {
  sum: "∑", prod: "∏", int: "∫", iint: "∬", iiint: "∭", oint: "∮",
  bigcup: "⋃", bigcap: "⋂", bigoplus: "⨁", bigotimes: "⨂", lim: "lim",
  sup: "sup", inf: "inf", max: "max", min: "min", argmax: "arg max", argmin: "arg min",
};

const TEXT_FUNCS = new Set([
  "sin", "cos", "tan", "cot", "sec", "csc", "arcsin", "arccos", "arctan",
  "sinh", "cosh", "tanh", "log", "ln", "exp", "det", "dim", "ker", "deg",
  "gcd", "Pr", "Var", "Cov", "Tr", "tr", "diag", "rank", "span", "sgn",
]);

const BB_MAP = {
  A: "𝔸", B: "𝔹", C: "ℂ", D: "𝔻", E: "𝔼", F: "𝔽", G: "𝔾", H: "ℍ",
  I: "𝕀", J: "𝕁", K: "𝕂", L: "𝕃", M: "𝕄", N: "ℕ", O: "𝕆", P: "ℙ",
  Q: "ℚ", R: "ℝ", S: "𝕊", T: "𝕋", U: "𝕌", V: "𝕍", W: "𝕎", X: "𝕏",
  Y: "𝕐", Z: "ℤ", "1": "𝟙",
};

const CAL_MAP = {
  A: "𝒜", B: "ℬ", C: "𝒞", D: "𝒟", E: "ℰ", F: "ℱ", G: "𝒢", H: "ℋ",
  I: "ℐ", J: "𝒥", K: "𝒦", L: "ℒ", M: "ℳ", N: "𝒩", O: "𝒪", P: "𝒫",
  Q: "𝒬", R: "ℛ", S: "𝒮", T: "𝒯", U: "𝒰", V: "𝒱", W: "𝒲", X: "𝒳",
  Y: "𝒴", Z: "𝒵",
};

const ACCENTS = { hat: "^", bar: "¯", overline: "¯", tilde: "~", vec: "→", dot: "·", ddot: "··" };

function tokenize(src) {
  const s = src.trim().replace(/^\$\$|\$\$$/g, "").replace(/^\$|\$$/g, "").trim();
  const toks = [];
  let i = 0;
  while (i < s.length) {
    const ch = s[i];
    if (ch === " " || ch === "\t" || ch === "\n" || ch === "\r") { i++; continue; }
    if (ch === "\\") {
      i++;
      if (i >= s.length) break;
      if (/[a-zA-Z]/.test(s[i])) {
        let j = i;
        while (j < s.length && /[a-zA-Z]/.test(s[j])) j++;
        toks.push({ t: "cmd", v: s.slice(i, j) });
        i = j;
      } else {
        toks.push({ t: "cmd", v: s[i] });
        i++;
      }
      continue;
    }
    if (ch === "{" || ch === "}" || ch === "^" || ch === "_" || ch === "[" || ch === "]") {
      toks.push({ t: ch, v: ch });
      i++;
      continue;
    }
    toks.push({ t: "ch", v: ch });
    i++;
  }
  return toks;
}

function parse(toks) {
  let pos = 0;
  const peek = () => toks[pos];
  const next = () => toks[pos++];

  function parseAtom() {
    const tok = peek();
    if (!tok) return null;
    if (tok.t === "{") {
      next();
      const items = parseSeq("}");
      return { kind: "row", items };
    }
    if (tok.t === "cmd") {
      next();
      const cmd = tok.v;
      if (cmd === "left" || cmd === "right" || cmd === "big" || cmd === "Big" || cmd === "bigg") {
        const delim = peek();
        if (delim) {
          next();
          if (delim.v === ".") return { kind: "sym", text: "", italic: false };
          return { kind: "sym", text: SYMBOLS[delim.v] ?? delim.v, italic: false, tall: true };
        }
        return { kind: "sym", text: "", italic: false };
      }
      if (cmd === "frac" || cmd === "dfrac" || cmd === "tfrac") {
        const num = parseAtom() || { kind: "sym", text: "" };
        const den = parseAtom() || { kind: "sym", text: "" };
        return { kind: "frac", num, den };
      }
      if (cmd === "sqrt") {
        let index = null;
        if (peek()?.t === "[") {
          next();
          index = { kind: "row", items: parseSeq("]") };
        }
        const body = parseAtom() || { kind: "sym", text: "" };
        return { kind: "sqrt", index, body };
      }
      if (cmd === "mathbb" || cmd === "mathcal" || cmd === "mathrm" || cmd === "text" || cmd === "mathbf" || cmd === "operatorname") {
        const arg = parseAtom();
        const raw = flattenText(arg);
        if (cmd === "mathbb") {
          const mapped = [...raw].map(c => BB_MAP[c] || c).join("");
          return { kind: "sym", text: mapped, italic: false };
        }
        if (cmd === "mathcal") {
          const mapped = [...raw].map(c => CAL_MAP[c] || c).join("");
          return { kind: "sym", text: mapped, italic: false };
        }
        return { kind: "sym", text: raw, italic: false, bold: cmd === "mathbf" };
      }
      if (ACCENTS[cmd]) {
        const base = parseAtom() || { kind: "sym", text: "" };
        return { kind: "accent", accent: ACCENTS[cmd], base };
      }
      if (BIG_OPS[cmd]) {
        return { kind: "bigop", text: BIG_OPS[cmd], isWord: /^[a-z]/.test(BIG_OPS[cmd]) };
      }
      if (TEXT_FUNCS.has(cmd)) {
        return { kind: "sym", text: cmd, italic: false, pad: true };
      }
      if (SYMBOLS[cmd] !== undefined) {
        return { kind: "sym", text: SYMBOLS[cmd], italic: false, op: /[=<>≤≥≠≈≡∈∉⊂⊆∪∩→←↔⇒⇔↦±×·÷]/.test(SYMBOLS[cmd]) };
      }
      return { kind: "sym", text: cmd, italic: false };
    }
    if (tok.t === "ch" || tok.t === "[" || tok.t === "]") {
      next();
      const ch = tok.v;
      const isAlpha = /[a-zA-Z]/.test(ch);
      const isOp = /[=+\-<>]/.test(ch);
      return { kind: "sym", text: ch === "-" ? "−" : ch, italic: isAlpha, op: isOp };
    }
    return null;
  }

  function parseWithScripts() {
    let base = parseAtom();
    if (!base) return null;
    let sub = null;
    let sup = null;
    while (peek() && (peek().t === "_" || peek().t === "^")) {
      const kind = next().t;
      const arg = parseAtom();
      if (kind === "_") sub = arg;
      else sup = arg;
    }
    if (sub || sup) return { kind: "script", base, sub, sup };
    return base;
  }

  function parseSeq(stopToken = null) {
    const items = [];
    while (pos < toks.length) {
      if (stopToken && peek().t === stopToken) { next(); break; }
      if (peek().t === "}" && !stopToken) { next(); break; }
      const node = parseWithScripts();
      if (node) items.push(node);
      else next();
    }
    return items;
  }

  return { kind: "row", items: parseSeq() };
}

function flattenText(node) {
  if (!node) return "";
  if (node.kind === "sym" || node.kind === "bigop") return node.text || "";
  if (node.kind === "row") return (node.items || []).map(flattenText).join("");
  return "";
}

// Measure & layout AST boxes (baseline at y = 0, asc > 0 above, desc > 0 below)
const FONT_SERIF = "'STIX Two Math', 'Cambria Math', 'Times New Roman', Georgia, serif";

function measureCharW(text, size, italic, bold) {
  let w = 0;
  for (const ch of text) {
    if (ch === " ") w += size * 0.28;
    else if (/[il1|.,:;!']/.test(ch)) w += size * 0.34;
    else if (/[mwMW∑∏∫∞⇔⇒]/.test(ch)) w += size * 0.82;
    else if (/[A-Z]/.test(ch)) w += size * 0.68;
    else w += size * (italic ? 0.56 : 0.58);
  }
  return w * (bold ? 1.05 : 1.0);
}

function layout(node, size) {
  if (!node) return { w: 0, asc: size * 0.7, desc: size * 0.2, draw: () => "" };

  if (node.kind === "sym") {
    const padL = node.op ? size * 0.22 : (node.pad ? size * 0.1 : 0);
    const padR = node.op ? size * 0.22 : (node.pad ? size * 0.14 : 0);
    const tw = measureCharW(node.text, size, node.italic, node.bold);
    const w = padL + tw + padR;
    const asc = size * (node.tall ? 0.92 : 0.76);
    const desc = size * (node.tall ? 0.30 : 0.24);
    return {
      w, asc, desc,
      draw: (x, y, col) => {
        const style = `${node.italic ? "font-style:italic;" : ""}${node.bold ? "font-weight:700;" : ""}`;
        return `<text x="${(x + padL).toFixed(1)}" y="${y.toFixed(1)}" font-family="${FONT_SERIF}" font-size="${size.toFixed(1)}" fill="${col}" style="${style}">${escXml(node.text)}</text>`;
      },
    };
  }

  if (node.kind === "bigop") {
    const s = node.isWord ? size * 0.96 : size * 1.48;
    const tw = measureCharW(node.text, s, false, false);
    const pad = size * 0.12;
    const w = tw + pad * 2;
    const asc = node.isWord ? size * 0.78 : size * 1.05;
    const desc = node.isWord ? size * 0.24 : size * 0.42;
    const dy = node.isWord ? 0 : size * 0.16;
    return {
      w, asc, desc, isBigOp: true,
      draw: (x, y, col) =>
        `<text x="${(x + pad).toFixed(1)}" y="${(y + dy).toFixed(1)}" font-family="${FONT_SERIF}" font-size="${s.toFixed(1)}" fill="${col}">${escXml(node.text)}</text>`,
    };
  }

  if (node.kind === "row") {
    const boxes = (node.items || []).map(it => layout(it, size));
    let w = 0, asc = size * 0.72, desc = size * 0.22;
    for (const b of boxes) {
      w += b.w;
      asc = Math.max(asc, b.asc);
      desc = Math.max(desc, b.desc);
    }
    return {
      w, asc, desc,
      draw: (x, y, col) => {
        let cx = x;
        let out = "";
        for (const b of boxes) {
          out += b.draw(cx, y, col);
          cx += b.w;
        }
        return out;
      },
    };
  }

  if (node.kind === "frac") {
    const subSize = Math.max(12, size * 0.78);
    const nb = layout(node.num, subSize);
    const db = layout(node.den, subSize);
    const pad = size * 0.16;
    const barW = Math.max(nb.w, db.w) + pad * 2;
    const axis = size * 0.28;
    const gap = size * 0.14;
    const asc = axis + gap + nb.desc + nb.asc;
    const desc = Math.max(size * 0.25, -axis + gap + db.asc + db.desc);
    const strokeW = Math.max(1.2, size * 0.055);
    return {
      w: barW + size * 0.12, asc, desc,
      draw: (x, y, col) => {
        const bx = x + size * 0.06;
        const barY = y - axis;
        const numY = barY - gap - nb.desc;
        const denY = barY + gap + db.asc;
        return (
          nb.draw(bx + (barW - nb.w) * 0.5, numY, col) +
          `<line x1="${bx.toFixed(1)}" y1="${barY.toFixed(1)}" x2="${(bx + barW).toFixed(1)}" y2="${barY.toFixed(1)}" stroke="${col}" stroke-width="${strokeW.toFixed(2)}" stroke-linecap="round"/>` +
          db.draw(bx + (barW - db.w) * 0.5, denY, col)
        );
      },
    };
  }

  if (node.kind === "sqrt") {
    const bb = layout(node.body, size);
    const idxB = node.index ? layout(node.index, size * 0.55) : null;
    const radW = size * 0.58;
    const padTop = size * 0.16;
    const padR = size * 0.12;
    const sw = Math.max(1.3, size * 0.055);
    const topYRel = -(bb.asc + padTop);
    const botYRel = bb.desc * 0.85;
    const w = radW + bb.w + padR;
    const asc = bb.asc + padTop + sw;
    const desc = Math.max(bb.desc, botYRel);
    return {
      w, asc, desc,
      draw: (x, y, col) => {
        const x0 = x + size * 0.05;
        const x1 = x + radW * 0.35;
        const x2 = x + radW * 0.62;
        const x3 = x + radW;
        const x4 = x + radW + bb.w + padR * 0.6;
        const yTop = y + topYRel;
        const yBot = y + botYRel;
        const yMid = y - size * 0.18;
        const path = `M${x0.toFixed(1)} ${yMid.toFixed(1)} L${x1.toFixed(1)} ${yMid.toFixed(1)} L${x2.toFixed(1)} ${yBot.toFixed(1)} L${x3.toFixed(1)} ${yTop.toFixed(1)} L${x4.toFixed(1)} ${yTop.toFixed(1)}`;
        const idxSvg = idxB ? idxB.draw(x0, yMid - size * 0.18, col) : "";
        return (
          idxSvg +
          `<path d="${path}" fill="none" stroke="${col}" stroke-width="${sw.toFixed(2)}" stroke-linejoin="round" stroke-linecap="round"/>` +
          bb.draw(x + radW + size * 0.04, y, col)
        );
      },
    };
  }

  if (node.kind === "accent") {
    const bb = layout(node.base, size);
    const accH = size * 0.28;
    return {
      w: bb.w, asc: bb.asc + accH, desc: bb.desc,
      draw: (x, y, col) => {
        const acx = x + bb.w * 0.5;
        const acy = y - bb.asc - size * 0.02;
        return (
          bb.draw(x, y, col) +
          `<text x="${acx.toFixed(1)}" y="${acy.toFixed(1)}" text-anchor="middle" font-family="${FONT_SERIF}" font-size="${(size * 0.72).toFixed(1)}" fill="${col}">${escXml(node.accent)}</text>`
        );
      },
    };
  }

  if (node.kind === "script") {
    const bb = layout(node.base, size);
    const scSize = Math.max(11, size * 0.66);
    const subB = node.sub ? layout(node.sub, scSize) : null;
    const supB = node.sup ? layout(node.sup, scSize) : null;

    if (bb.isBigOp && (subB || supB)) {
      const colW = Math.max(bb.w, subB ? subB.w : 0, supB ? supB.w : 0) + size * 0.12;
      const supGap = size * 0.06;
      const subGap = size * 0.08;
      const asc = bb.asc + (supB ? supGap + supB.asc + supB.desc : 0);
      const desc = bb.desc + (subB ? subGap + subB.asc + subB.desc : 0);
      return {
        w: colW, asc, desc,
        draw: (x, y, col) => {
          let out = bb.draw(x + (colW - bb.w) * 0.5, y, col);
          if (supB) out += supB.draw(x + (colW - supB.w) * 0.5, y - bb.asc - supGap - supB.desc, col);
          if (subB) out += subB.draw(x + (colW - subB.w) * 0.5, y + bb.desc + subGap + subB.asc, col);
          return out;
        },
      };
    }

    const scW = Math.max(subB ? subB.w : 0, supB ? supB.w : 0);
    const supShift = size * 0.44;
    const subShift = size * 0.28;
    const asc = Math.max(bb.asc, supB ? supShift + supB.asc : 0);
    const desc = Math.max(bb.desc, subB ? subShift + subB.desc : 0);
    return {
      w: bb.w + scW + size * 0.05, asc, desc,
      draw: (x, y, col) => {
        let out = bb.draw(x, y, col);
        const sx = x + bb.w + size * 0.02;
        if (supB) out += supB.draw(sx, y - supShift, col);
        if (subB) out += subB.draw(sx, y + subShift, col);
        return out;
      },
    };
  }

  return { w: 0, asc: size * 0.7, desc: size * 0.2, draw: () => "" };
}

function escXml(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function renderTexToSvg(tex, color = "#f2efe6", fontSize = 44) {
  const ast = parse(tokenize(tex || ""));
  const box = layout(ast, fontSize);
  const padX = Math.round(fontSize * 0.35);
  const padY = Math.round(fontSize * 0.28);
  const w = Math.max(40, Math.ceil(box.w + padX * 2));
  const h = Math.max(36, Math.ceil(box.asc + box.desc + padY * 2));
  const baseY = padY + box.asc;
  const inner = box.draw(padX, baseY, color);
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">${inner}</svg>`;
  return { svg, width: w, height: h };
}

// Rasterize SVG into a crisp HiDPI transparent PNG Blob for server asset storage & PDF export
export function renderTexToPngBlob(tex, color = "#ffffff", fontSize = 64) {
  const { svg, width, height } = renderTexToSvg(tex, color, fontSize);
  return new Promise((resolve, reject) => {
    const img = new Image();
    const url = URL.createObjectURL(new Blob([svg], { type: "image/svg+xml;charset=utf-8" }));
    img.onload = () => {
      const scale = 2;
      const c = document.createElement("canvas");
      c.width = width * scale;
      c.height = height * scale;
      const ctx = c.getContext("2d");
      ctx.scale(scale, scale);
      ctx.drawImage(img, 0, 0);
      URL.revokeObjectURL(url);
      c.toBlob((blob) => {
        if (blob) resolve({ blob, width, height });
        else reject(new Error("PNG render failed"));
      }, "image/png");
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error("SVG decode failed"));
    };
    img.src = url;
  });
}
