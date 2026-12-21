(function () {
  // Thin OnlyOffice bridge. Chat UI lives in the Django iframe.
  // Local Document Server talks to the local app; production stays on the site.
  var BRIDGE = (window.location.hostname === "127.0.0.1" || window.location.hostname === "localhost")
    ? "http://127.0.0.1:8000"
    : "https://imcmontanai.ru";
  var PANEL = BRIDGE + "/office/ai-panel-ui/";

  function allowedOrigin(origin) {
    return origin === BRIDGE;
  }

  function frameWindow() {
    var frame = document.getElementById("panel");
    return frame && frame.contentWindow;
  }

  function postToPanel(payload) {
    var target = frameWindow();
    if (!target) return;
    target.postMessage(payload, BRIDGE);
  }

  function pushUnique(urls, value) {
    var text = String(value || "").trim();
    if (text && urls.indexOf(text) < 0) urls.push(text);
  }

  function jwtPayload(token) {
    try {
      var parts = String(token || "").split(".");
      if (parts.length < 2 || !parts[1]) return null;
      var payload = parts[1].replace(/-/g, "+").replace(/_/g, "/");
      while (payload.length % 4) payload += "=";
      var binary = atob(payload);
      var bytes = new Uint8Array(binary.length);
      for (var i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
      return JSON.parse(new TextDecoder("utf-8").decode(bytes));
    } catch (err) {
      return null;
    }
  }

  function collectDocToken(urls, value) {
    try {
      var parsed = new URL(String(value || ""), window.location.href);
      var path = parsed.pathname || "";
      if (!/\/apps\/onlyoffice\/(?:callback\/)?(?:track|download)$/.test(path)) {
        return;
      }
      var data = jwtPayload(parsed.searchParams.get("doc"));
      if (!data) return;
      if (data.fileId) pushUnique(urls, "/f/" + String(data.fileId));
      if (data.filePath) pushUnique(urls, String(data.filePath));
    } catch (err) {}
  }

  function documentUrls() {
    var info = (window.Asc && window.Asc.plugin && window.Asc.plugin.info) || {};
    var urls = [];
    ["url", "documentUrl", "directUrl", "fileUrl", "documentCallbackUrl"].forEach(function (key) {
      if (info[key]) pushUnique(urls, info[key]);
    });
    if (document.referrer) pushUnique(urls, document.referrer);
    try {
      if (window.parent && window.parent !== window && window.parent.location) {
        pushUnique(urls, window.parent.location.href);
      }
    } catch (err) {}
    urls.slice().forEach(function (item) { collectDocToken(urls, item); });
    return urls;
  }

  function execute(method, args) {
    return new Promise(function (resolve) {
      if (!window.Asc || !window.Asc.plugin || !window.Asc.plugin.executeMethod) {
        resolve("");
        return;
      }
      window.Asc.plugin.executeMethod(method, args || [], function (value) {
        resolve(value == null ? "" : value);
      });
    });
  }

  function callOffice(fn) {
    return new Promise(function (resolve) {
      if (!window.Asc || !window.Asc.plugin || !window.Asc.plugin.callCommand) {
        resolve("");
        return;
      }
      window.Asc.plugin.callCommand(fn, false, false, function (value) {
        resolve(value == null ? "" : value);
      });
    });
  }

  function paragraphFallback() {
    return callOffice(function () {
      var doc = Api.GetDocument();
      var lines = [];
      var paragraphs = doc.GetAllParagraphs ? doc.GetAllParagraphs() : [];
      for (var i = 0; i < paragraphs.length; i++) {
        lines.push(paragraphs[i].GetText ? paragraphs[i].GetText() : "");
      }
      var tables = doc.GetAllTables ? doc.GetAllTables() : [];
      for (var t = 0; t < tables.length; t++) {
        var table = tables[t];
        var rows = table.GetRowsCount ? table.GetRowsCount() : 0;
        for (var r = 0; r < rows; r++) {
          var cells = [];
          var cols = table.GetRow(r).GetCellsCount ? table.GetRow(r).GetCellsCount() : 0;
          for (var c = 0; c < cols; c++) {
            var cell = table.GetRow(r).GetCell(c);
            var content = cell && cell.GetContent ? cell.GetContent() : null;
            cells.push(content && content.GetText ? content.GetText() : "");
          }
          lines.push(cells.join("\t"));
        }
      }
      return lines.join("\n");
    });
  }

  function captureContext() {
    return Promise.all([
      execute("GetSelectedText", [{ Numbering: false, Math: false, TableCellSeparator: "\n", ParaSeparator: "\n", TabSymbol: "\t" }]),
      execute("GetAllHeadingParagraphs", []),
      execute("GetCurrentParagraph", []),
      execute("ConvertDocument", ["markdown"])
    ]).then(function (parts) {
      var selection = String(parts[0] || "");
      var headings = parts[1];
      var current = parts[2];
      var markdown = parts[3];
      var headingText = Array.isArray(headings)
        ? headings.map(function (item) { return typeof item === "string" ? item : (item && item.GetText ? item.GetText() : String(item || "")); }).join("\n")
        : String(headings || "");
      var currentText = current && current.GetText ? current.GetText() : String(current || "");
      var ready = Promise.resolve(String(markdown || ""));
      if (!markdown) ready = paragraphFallback();
      return ready.then(function (documentText) {
        var paragraphs = String(documentText || "").split(/\n+/).filter(Boolean).length;
        return {
          type: "office-ai-context",
          selection: selection,
          headings: headingText,
          current_paragraph: currentText,
          document_text: String(documentText || ""),
          paragraphs: paragraphs
        };
      });
    });
  }

  function applyEdit(text, mode, selection) {
    var body = String(text || "");
    if (!body || !window.Asc || !window.Asc.plugin) return Promise.resolve(false);
    var review = mode !== "replace" && mode !== "insert";
    window.Asc.scope.aiEdit = body;
    window.Asc.scope.aiSelection = String(selection || "");
    var prepare = review
      ? callOffice(function () {
          var doc = Api.GetDocument();
          if (doc.SetAssistantTrackRevisions) doc.SetAssistantTrackRevisions(true);
        })
      : Promise.resolve();
    return prepare.then(function () {
      if (mode === "replace") {
        window.Asc.plugin.executeMethod("PasteText", [body]);
        return true;
      }
      if (review && window.Asc.scope.aiSelection) {
        return callOffice(function () {
          var doc = Api.GetDocument();
          if (doc.SearchAndReplace) {
            doc.SearchAndReplace({ search: Asc.scope.aiSelection, replace: Asc.scope.aiEdit });
          }
        }).then(function () { return true; });
      }
      if (mode === "insert" || review) {
        return callOffice(function () {
          var doc = Api.GetDocument();
          var range = doc.GetRangeBySelect();
          if (range && range.MoveCursorToPosEnd) range.MoveCursorToPosEnd();
          var paragraph = Api.CreateParagraph();
          paragraph.AddText(Asc.scope.aiEdit);
          doc.InsertContent([paragraph]);
        }).then(function () { return true; });
      }
      window.Asc.plugin.executeMethod("PasteText", [body]);
      return true;
    });
  }

  function reply(requestId, payload) {
    payload.request_id = requestId || "";
    postToPanel(payload);
  }

  window.addEventListener("message", function (event) {
    if (!allowedOrigin(event.origin)) return;
    var data = event.data || {};
    var command = data.type || data.command || "";
    if (command === "get-document-urls" || command === "office-ai-ready") {
      reply(data.request_id, { type: "office-ai-document", document_urls: documentUrls() });
      return;
    }
    if (command === "capture-context" || command === "office-ai-capture-context") {
      captureContext().then(function (payload) {
        reply(data.request_id, payload);
      });
      return;
    }
    if (command === "apply-edit") {
      applyEdit(data.text, data.mode, data.selection).then(function () {
        reply(data.request_id, { type: "office-ai-applied", ok: true });
      });
    }
  });

  function loadPanel() {
    var frame = document.getElementById("panel");
    if (!frame) return;
    frame.src = PANEL;
    frame.addEventListener("load", function () {
      postToPanel({ type: "office-ai-document", document_urls: documentUrls() });
    });
  }

  window.Asc = window.Asc || {};
  window.Asc.plugin = window.Asc.plugin || {};
  window.Asc.plugin.init = function () { loadPanel(); };
  window.Asc.plugin.button = function () {};
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", loadPanel);
  } else {
    loadPanel();
  }
})();
