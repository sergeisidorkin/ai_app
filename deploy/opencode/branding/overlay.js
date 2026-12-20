(() => {
  const PRODUCT = "IMC Montan AI";
  const LAYER_ID = "imc-opencode-brand-layer";
  const LIGHT_CANVAS = "#ffffff";
  const DARK_CANVAS = "#161616";

  function applyTitle() {
    if (document.title !== PRODUCT) {
      document.title = PRODUCT;
    }
    const apple = document.querySelector('meta[name="apple-mobile-web-app-title"]');
    if (apple && apple.getAttribute("content") !== PRODUCT) {
      apple.setAttribute("content", PRODUCT);
    }
  }

  function coverColor() {
    const scheme = document.documentElement.getAttribute("data-scheme");
    const dark =
      scheme === "dark" ||
      (scheme !== "light" && window.matchMedia("(prefers-color-scheme: dark)").matches);
    return dark ? DARK_CANVAS : LIGHT_CANVAS;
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

  function a11yRoot() {
    return document.querySelector("[data-rune-a11y]");
  }

  function draftHeading() {
    return [...document.querySelectorAll("[data-rune-a11y] h1")].find((node) => {
      const rect = node.getBoundingClientRect();
      return rect.height > 0 && rect.height <= 2;
    });
  }

  function promptForm() {
    return document.querySelector('[data-rune-a11y] [role="form"]');
  }

  function hasTranscript() {
    const root = a11yRoot();
    if (!root) {
      return false;
    }
    if (root.querySelector('[aria-label="Хронология"], [aria-label="Timeline"]')) {
      return true;
    }
    const panel = root.querySelector('[role="tabpanel"]');
    return Boolean(panel && panel.querySelector('[role="document"]'));
  }

  function promptDockedAtBottom(form) {
    const box = form.getBoundingClientRect();
    return box.bottom > window.innerHeight - 120;
  }

  function popupOpen() {
    const root = a11yRoot();
    if (!root) {
      return false;
    }
    if (root.querySelector('[role="listbox"], [role="menu"], [role="dialog"]')) {
      return true;
    }
    return Boolean(root.querySelector('[role="combobox"][aria-expanded="true"]'));
  }

  function isDraftScreen() {
    if (!draftHeading() || hasTranscript()) {
      return false;
    }
    const form = promptForm();
    if (!form || promptDockedAtBottom(form)) {
      return false;
    }
    return true;
  }

  function paint() {
    applyTitle();
    const root = layer();
    root.replaceChildren();
    const color = coverColor();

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
        color,
        0,
      );
    }

    if (!isDraftScreen() || popupOpen()) {
      return;
    }
    const form = promptForm();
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
      color,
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
      attributes: true,
      attributeFilter: ["aria-expanded", "data-scheme", "aria-label", "role"],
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
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", schedulePaint);
  window.setInterval(schedulePaint, 400);
  schedulePaint();
})();
