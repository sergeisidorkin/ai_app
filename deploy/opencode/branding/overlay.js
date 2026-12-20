(() => {
  const PRODUCT = "IMC Montan AI";
  const LAYER_ID = "imc-opencode-brand-layer";

  function applyTitle() {
    if (document.title !== PRODUCT) {
      document.title = PRODUCT;
    }
    const apple = document.querySelector('meta[name="apple-mobile-web-app-title"]');
    if (apple && apple.getAttribute("content") !== PRODUCT) {
      apple.setAttribute("content", PRODUCT);
    }
  }

  function cssVar(name, fallback) {
    const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return value || fallback;
  }

  function layer() {
    let node = document.getElementById(LAYER_ID);
    if (!node) {
      node = document.createElement("div");
      node.id = LAYER_ID;
      node.setAttribute("aria-hidden", "true");
      node.style.cssText = "position:fixed;inset:0;pointer-events:none;z-index:6;";
      document.documentElement.appendChild(node);
    }
    return node;
  }

  function addCover(root, rect, color, pad) {
    if (!rect || rect.width < 8 || rect.height < 4) {
      return;
    }
    const cover = document.createElement("div");
    cover.className = "imc-opencode-wordmark-cover";
    cover.style.cssText = [
      "position:fixed",
      `left:${rect.left - pad}px`,
      `top:${rect.top - pad}px`,
      `width:${rect.width + pad * 2}px`,
      `height:${rect.height + pad * 2}px`,
      `background:${color}`,
    ].join(";");
    root.appendChild(cover);
  }

  function draftHeading() {
    return [...document.querySelectorAll("[data-rune-a11y] h1")].find((node) => {
      const rect = node.getBoundingClientRect();
      return rect.height > 0 && rect.height <= 2;
    });
  }

  function paint() {
    applyTitle();
    const root = layer();
    root.replaceChildren();

    const connectMark = document.querySelector(
      '[data-rune-a11y] [role="img"][aria-label="OpenCode"]',
    );
    if (connectMark) {
      const rect = connectMark.getBoundingClientRect();
      addCover(
        root,
        {
          left: rect.left - 48,
          top: rect.top - 64,
          width: rect.width + 96,
          height: rect.height + 80,
        },
        cssVar("--bg-surface", "#151515"),
        0,
      );
    }

    if (!draftHeading()) {
      return;
    }
    const form = document.querySelector('[data-rune-a11y] [role="form"]');
    if (!form) {
      return;
    }
    const box = form.getBoundingClientRect();
    const height = Math.max(104, Math.min(168, box.width * 0.2));
    addCover(
      root,
      {
        left: box.left,
        top: box.top - 28 - height,
        width: box.width,
        height,
      },
      cssVar("--bg-surface", "#151515"),
      0,
    );
  }

  let painting = false;
  const observer = new MutationObserver(() => {
    if (!painting) {
      schedulePaint();
    }
  });

  function watch() {
    observer.observe(document.documentElement, {
      childList: true,
      subtree: true,
    });
  }

  function schedulePaint() {
    if (painting) {
      return;
    }
    painting = true;
    observer.disconnect();
    try {
      paint();
    } finally {
      watch();
      painting = false;
    }
  }

  watch();
  window.addEventListener("resize", schedulePaint);
  window.setInterval(schedulePaint, 400);
  schedulePaint();
})();
