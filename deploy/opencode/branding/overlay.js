(() => {
  const PRODUCT = "IMC Montan AI";

  function applyTitle() {
    if (document.title !== PRODUCT) {
      document.title = PRODUCT;
    }
    const apple = document.querySelector('meta[name="apple-mobile-web-app-title"]');
    if (apple && apple.getAttribute("content") !== PRODUCT) {
      apple.setAttribute("content", PRODUCT);
    }
  }

  const observer = new MutationObserver(applyTitle);
  observer.observe(document.documentElement, {
    childList: true,
    subtree: true,
  });
  window.setInterval(applyTitle, 400);
  applyTitle();
})();
