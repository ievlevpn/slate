// Real TeX-to-SVG typesetting powered by vendored offline MathJax v3 (tex-svg.js, Apache-2.0).
// Produces standalone Computer Modern vector <svg> outlines (no external fonts, no <foreignObject>),
// ready for crisp Canvas 2D drawing, theme recoloring, and HiDPI PDF/PNG export.

const _readyCallbacks = [];

export function isMathJaxReady() {
  return !!(window.MathJax && typeof window.MathJax.tex2svg === "function");
}

export function onMathJaxReady(cb) {
  if (isMathJaxReady()) {
    cb();
    return;
  }
  _readyCallbacks.push(cb);
  if (_readyCallbacks.length === 1) {
    const poll = () => {
      if (isMathJaxReady()) {
        const list = _readyCallbacks.splice(0, _readyCallbacks.length);
        for (const fn of list) fn();
      } else {
        setTimeout(poll, 40);
      }
    };
    setTimeout(poll, 30);
  }
}

function cleanTexSource(src) {
  let s = String(src || "").trim();
  if (s.startsWith("$$") && s.endsWith("$$") && s.length >= 4) s = s.slice(2, -2).trim();
  else if (s.startsWith("$") && s.endsWith("$") && s.length >= 2) s = s.slice(1, -1).trim();
  return s;
}

export function renderTexToSvg(tex, color = "#f2efe6", exPx = 18) {
  const clean = cleanTexSource(tex);
  if (!clean) {
    return { svg: '<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"></svg>', width: 1, height: 1, ready: true };
  }
  if (!isMathJaxReady()) {
    return { svg: "", width: 100, height: 40, ready: false };
  }

  const wrapper = window.MathJax.tex2svg(clean, { display: true });
  const svgEl = wrapper.querySelector("svg");
  if (!svgEl) {
    return { svg: "", width: 100, height: 40, ready: true };
  }

  // Compute exact TeX pixel size from MathJax's authentic ex-based dimensions / viewBox
  const vb = (svgEl.getAttribute("viewBox") || "0 0 1000 500").trim().split(/\s+/).map(Number);
  const vbW = Math.max(1, vb[2] || 1000);
  const vbH = Math.max(1, vb[3] || 500);
  // In MathJax SVG output, 1 ex == 442 viewBox units
  const wPx = Math.max(16, Math.round((vbW / 442) * exPx));
  const hPx = Math.max(16, Math.round((vbH / 442) * exPx));

  const clone = svgEl.cloneNode(true);
  clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
  clone.setAttribute("width", String(wPx));
  clone.setAttribute("height", String(hPx));
  clone.removeAttribute("style");
  clone.removeAttribute("role");
  clone.removeAttribute("focusable");

  // Replace currentColor with explicit theme chalk/ink color for standalone Canvas 2D rendering
  let xml = new XMLSerializer().serializeToString(clone);
  xml = xml.replaceAll("currentColor", color);
  // Ensure explicit fill on root <svg> in case any path inherits fill
  xml = xml.replace("<svg ", `<svg fill="${color}" color="${color}" `);
  return { svg: xml, width: wPx, height: hPx, ready: true };
}

// Rasterize MathJax SVG into a crisp HiDPI transparent PNG Blob for server storage & PDF export
export function renderTexToPngBlob(tex, color = "#ffffff", exPx = 44) {
  const { svg, width, height, ready } = renderTexToSvg(tex, color, exPx);
  if (!ready || !svg) {
    return Promise.reject(new Error("MathJax is still loading — try again in a moment"));
  }
  return new Promise((resolve, reject) => {
    const img = new Image();
    const url = URL.createObjectURL(new Blob([svg], { type: "image/svg+xml;charset=utf-8" }));
    img.onload = () => {
      const scale = 2;
      const c = document.createElement("canvas");
      c.width = Math.max(2, width * scale);
      c.height = Math.max(2, height * scale);
      const ctx = c.getContext("2d");
      ctx.scale(scale, scale);
      ctx.drawImage(img, 0, 0, width, height);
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
