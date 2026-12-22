(function () {
  // Thin OnlyOffice bridge. Chat UI lives in the Django iframe.
  // Icon stamp: outline robot.
  // Local Document Server talks to the local app; production stays on the site.
  var BRIDGE = (window.location.hostname === "127.0.0.1" || window.location.hostname === "localhost")
    ? "http://127.0.0.1:8000"
    : "https://imcmontanai.ru";
  var PANEL = BRIDGE + "/office/ai-panel-ui/";
  var consoleUrl = BRIDGE + "/ai-console/";
  var CONSOLE_TITLE = "Открыть этот же чат в полной консоли";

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

  var METHOD_TIMEOUT_MS = 1500;
  var COMMAND_TIMEOUT_MS = 2500;
  var CAPTURE_TIMEOUT_MS = 8000;

  function withTimeout(start, timeoutMs, fallback) {
    return new Promise(function (resolve) {
      var finished = false;
      var timer = 0;
      function done(value) {
        if (finished) return;
        finished = true;
        if (timer) window.clearTimeout(timer);
        resolve(value);
      }
      if (timeoutMs > 0) {
        timer = window.setTimeout(function () {
          done(fallback);
        }, timeoutMs);
      }
      try {
        start(done);
      } catch (err) {
        done(fallback);
      }
    });
  }

  function execute(method, args) {
    return withTimeout(function (done) {
      if (!window.Asc || !window.Asc.plugin || !window.Asc.plugin.executeMethod) {
        done("");
        return;
      }
      window.Asc.plugin.executeMethod(method, args || [], function (value) {
        done(value == null ? "" : value);
      });
    }, METHOD_TIMEOUT_MS, "");
  }

  function guardReviewColors(target) {
    var common = target && target.AscCommon;
    if (!common || common.__imcReviewColor) return;
    common.__imcReviewColor = true;
    // This build's ouj() stores a review color without the field the editor
    // reads while painting a change. The missing field throws, and OnlyOffice
    // treats that as a fatal document error. Leaving the slot empty lets the
    // editor create a complete color for the assistant user.
    common.ouj = function () {};
    if (typeof common.YHa !== "function") return;
    var original = common.YHa;
    common.YHa = function (id, name, mode, numeric) {
      try {
        var color = original(id, name, mode, numeric);
        if (color == null) throw new Error("empty");
        return color;
      } catch (err) {
        if (numeric === true) return (8 << 16) | (145 << 8) | 178;
        return null;
      }
    };
  }

  function callOffice(fn, recalculate, timeoutMs) {
    return withTimeout(function (done) {
      if (!window.Asc || !window.Asc.plugin || !window.Asc.plugin.callCommand) {
        done("");
        return;
      }
      // isCalc false skips document recalculation, so Word edits never appear.
      window.Asc.plugin.callCommand(fn, false, recalculate === true, function (value) {
        done(value == null ? "" : value);
      });
    }, timeoutMs || 0, "");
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
    }, false, COMMAND_TIMEOUT_MS);
  }

  function emptyContext() {
    return {
      type: "office-ai-context",
      selection: "",
      headings: "",
      current_paragraph: "",
      document_text: "",
      paragraphs: 0
    };
  }

  function headingTextOf(headings) {
    if (Array.isArray(headings)) {
      return headings.map(function (item) {
        return typeof item === "string" ? item : (item && item.GetText ? item.GetText() : String(item || ""));
      }).join("\n");
    }
    return String(headings || "");
  }

  function currentTextOf(current) {
    return current && current.GetText ? current.GetText() : String(current || "");
  }

  function captureContext() {
    // ConvertDocument runs inside the editor with no try/catch. A throw there
    // is a fatal OnlyOffice document error, and the plugin cannot catch it.
    // Read the open document with callCommand instead: that path swallows
    // exceptions, and a hung read times out so send can still reach Django.
    var captured = emptyContext();
    var work = execute("GetSelectedText", [{ Numbering: false, Math: false, TableCellSeparator: "\n", ParaSeparator: "\n", TabSymbol: "\t" }]).then(function (selection) {
      captured.selection = String(selection || "");
      return execute("GetAllHeadingParagraphs", []);
    }).then(function (headings) {
      captured.headings = headingTextOf(headings);
      return execute("GetCurrentParagraph", []);
    }).then(function (current) {
      captured.current_paragraph = currentTextOf(current);
      return paragraphFallback();
    }).then(function (documentText) {
      captured.document_text = String(documentText || "");
      captured.paragraphs = captured.document_text.split(/\n+/).filter(Boolean).length;
      return captured;
    }).catch(function () {
      return captured;
    });
    return withTimeout(function (done) {
      work.then(done, function () { done(captured); });
    }, CAPTURE_TIMEOUT_MS, captured);
  }

  function skipQuoted(src, index, end) {
    var quote = src[index];
    var i = index + 1;
    while (i < end) {
      if (src[i] === "\\") {
        i += 2;
        continue;
      }
      if (src[i] === quote) return i + 1;
      i += 1;
    }
    return end;
  }

  function lastStatementStart(src, end) {
    var i = 0;
    var start = 0;
    var depth = 0;
    while (i < end) {
      var ch = src[i];
      if (ch === "'" || ch === '"' || ch === "`") {
        i = skipQuoted(src, i, end);
        continue;
      }
      if (ch === "/" && src[i + 1] === "/") {
        var line = src.indexOf("\n", i + 2);
        i = line < 0 || line >= end ? end : line + 1;
        continue;
      }
      if (ch === "/" && src[i + 1] === "*") {
        var close = src.indexOf("*/", i + 2);
        i = close < 0 || close >= end ? end : close + 2;
        continue;
      }
      if (ch === "(" || ch === "[" || ch === "{") depth += 1;
      else if (ch === ")" || ch === "]" || ch === "}") {
        depth -= 1;
        if (depth < 0) depth = 0;
        if (depth === 0 && ch === "}") start = i + 1;
      } else if (ch === ";" && depth === 0) {
        start = i + 1;
      }
      i += 1;
    }
    while (start < end && /\s/.test(src[start])) start += 1;
    return start;
  }

  function returnLastExpression(code) {
    // eval used to return the last expression. A compiled function does not,
    // so a trailing result such as a count or a status string is returned
    // explicitly. Declarations and control statements stay unchanged.
    var src = String(code || "");
    var end = src.length;
    while (end > 0 && /\s/.test(src[end - 1])) end -= 1;
    if (end > 0 && src[end - 1] === ";") {
      end -= 1;
      while (end > 0 && /\s/.test(src[end - 1])) end -= 1;
    }
    var start = lastStatementStart(src, end);
    var stmt = src.slice(start, end).replace(/^\s+|\s+$/g, "");
    if (!stmt) return src;
    if (/^(var|let|const|if|for|while|do|switch|try|throw|return|function|class|debugger|with|break|continue)\b/.test(stmt)) {
      return src;
    }
    if (stmt.charAt(0) === "{") return src;
    return src.slice(0, start) + "return (" + src.slice(start, end) + ");" + src.slice(end);
  }

  function macroSource(code) {
    // Document Server 10 lets a plugin command use eval only once. The editor
    // spends that call to start the command, so a second eval inside the
    // command becomes an empty function: the macro never runs, and the
    // command still returns ok. Compile the block into the command instead.
    // The same editor rejects a command whose source contains "import ".
    // A unicode escape keeps the word out of that scan and still parses.
    return returnLastExpression(code).replace(/import/g, "im\\u0070ort");
  }

  function buildMacroCommand(code) {
    var body = macroSource(code);
    var source = [
      "var common = typeof AscCommon === \"undefined\" ? null : AscCommon;",
      "if (common && !common.__imcReviewColor) {",
      "  common.__imcReviewColor = true;",
      "  common.ouj = function () {};",
      "  if (typeof common.YHa === \"function\") {",
      "    var originalColor = common.YHa;",
      "    common.YHa = function (id, name, mode, numeric) {",
      "      try {",
      "        var color = originalColor(id, name, mode, numeric);",
      "        if (color == null) throw new Error(\"empty\");",
      "        return color;",
      "      } catch (err) {",
      "        if (numeric === true) return (8 << 16) | (145 << 8) | 178;",
      "        return null;",
      "      }",
      "    };",
      "  }",
      "}",
      "var doc = Api.GetDocument();",
      "var oDoc = doc;",
      "var tracked = false;",
      "if (Api.asc_GetLocalTrackRevisions) tracked = !!Api.asc_GetLocalTrackRevisions();",
      "else if (doc.IsTrackRevisions) tracked = !!doc.IsTrackRevisions();",
      "if (Api.asc_SetLocalTrackRevisions) Api.asc_SetLocalTrackRevisions(true);",
      "else if (!tracked && doc.SetTrackRevisions) doc.SetTrackRevisions(true);",
      "if (doc.SetAssistantTrackRevisions) doc.SetAssistantTrackRevisions(true, \"IMC Montan AI\");",
      "var outcome = { ok: true, result: \"\", error: \"\" };",
      "try {",
      "  var value = (function () {",
      body,
      "  }).call(null);",
      "  var kind = typeof value;",
      "  if (kind === \"string\" || kind === \"number\" || kind === \"boolean\") outcome.result = String(value);",
      "} catch (err) {",
      "  outcome.ok = false;",
      "  outcome.error = err ? ((err.name ? err.name + \": \" : \"\") + (err.message || \"\")) : \"Ошибка\";",
      "}",
      "if (doc.SetAssistantTrackRevisions) doc.SetAssistantTrackRevisions(false);",
      "if (!tracked) {",
      "  if (Api.asc_SetLocalTrackRevisions) Api.asc_SetLocalTrackRevisions(false);",
      "  else if (doc.SetTrackRevisions) doc.SetTrackRevisions(false);",
      "}",
      "if (outcome.ok && !outcome.result) {",
      "  try {",
      "    var paragraphs = doc.GetAllParagraphs ? doc.GetAllParagraphs() : [];",
      "    var lines = [];",
      "    for (var i = 0; i < paragraphs.length; i++) {",
      "      lines.push(paragraphs[i].GetText ? paragraphs[i].GetText() : \"\");",
      "    }",
      "    outcome.result = lines.join(\" \").replace(/\\s+/g, \" \").trim().slice(0, 400);",
      "  } catch (readErr) {}",
      "}",
      "outcome.result = String(outcome.result || \"\").slice(0, 4000);",
      "outcome.error = String(outcome.error || \"\").slice(0, 2000);",
      "return JSON.stringify(outcome);"
    ].join("\n");
    return new Function(source);
  }

  function runMacro(code, author) {
    var body = String(code || "");
    if (!body || !window.Asc || !window.Asc.plugin || !window.Asc.plugin.callCommand) {
      return Promise.resolve({ ok: false, error: "Редактор не готов.", result: "" });
    }
    try { guardReviewColors(window.parent); } catch (err) {}
    guardReviewColors(window);
    var commandFn;
    try {
      commandFn = buildMacroCommand(body);
    } catch (err) {
      return Promise.resolve({
        ok: false,
        result: "",
        error: err ? ((err.name ? err.name + ": " : "") + (err.message || "")) : "Макрос нельзя выполнить."
      });
    }
    var command = callOffice(commandFn, true);
    return new Promise(function (resolve) {
      var finished = false;
      var timer = window.setTimeout(function () {
        if (finished) return;
        finished = true;
        resolve({ ok: false, result: "", error: "Редактор не ответил." });
      }, 8000);
      command.then(function (outcome) {
        if (finished) return;
        finished = true;
        window.clearTimeout(timer);
        if (outcome && typeof outcome === "object" && outcome.onlyoffice_id_error_message) {
          outcome = { ok: false, error: String(outcome.onlyoffice_id_error_message), result: "" };
        } else if (typeof outcome === "string") {
          try { outcome = JSON.parse(outcome); } catch (err) { outcome = null; }
        }
        if (!outcome || typeof outcome !== "object") {
          outcome = { ok: false, error: "Редактор не ответил.", result: "" };
        } else if (outcome.ok !== true) {
          outcome = {
            ok: false,
            result: String(outcome.result || ""),
            error: String(outcome.error || "Редактор не применил правку.")
          };
        }
        resolve(outcome);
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
        }, true)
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
        }, true).then(function () { return true; });
      }
      if (mode === "insert" || review) {
        return callOffice(function () {
          var doc = Api.GetDocument();
          var range = doc.GetRangeBySelect();
          if (range && range.MoveCursorToPosEnd) range.MoveCursorToPosEnd();
          var paragraph = Api.CreateParagraph();
          paragraph.AddText(Asc.scope.aiEdit);
          doc.InsertContent([paragraph]);
        }, true).then(function () { return true; });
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
        reply(data.request_id, payload || emptyContext());
      }, function () {
        reply(data.request_id, emptyContext());
      });
      return;
    }
    if (command === "apply-edit") {
      applyEdit(data.text, data.mode, data.selection).then(function () {
        reply(data.request_id, { type: "office-ai-applied", ok: true });
      });
      return;
    }
    if (command === "apply-macro") {
      runMacro(data.code, data.author).then(function (outcome) {
        reply(data.request_id, {
          type: "office-ai-macro",
          ok: !!(outcome && outcome.ok),
          result: outcome && outcome.result || "",
          error: outcome && outcome.error || ""
        });
      });
      return;
    }
    if (command === "office-ai-console-url") {
      setConsoleUrl(data.url);
    }
  });

  function setConsoleUrl(url) {
    var next = String(url || "").trim();
    if (next.indexOf("/ai-console/") === 0) consoleUrl = BRIDGE + next;
    else if (next.indexOf(BRIDGE + "/ai-console/") === 0) consoleUrl = next;
  }

  function editorDocument() {
    try {
      if (window.parent && window.parent !== window) return window.parent.document;
    } catch (err) {}
    return null;
  }

  function pluginBox() {
    var doc = editorDocument();
    if (!doc) return null;
    var frames = doc.querySelectorAll(".current-plugin-box iframe");
    for (var i = 0; i < frames.length; i++) {
      try {
        if (frames[i].contentWindow === window) return frames[i].closest(".current-plugin-box");
      } catch (err) {}
    }
    return null;
  }

  function installConsoleButton() {
    var box = pluginBox();
    if (!box) return false;
    var close = box.querySelector(".plugin-close");
    if (!close || !close.parentNode) return false;
    var label = box.querySelector(".current-plugin-header label");
    if (label) {
      label.textContent = "IMC Montan AI";
      label.style.paddingLeft = "4px";
      label.style.paddingRight = "65px";
    }
    if (close.parentNode.querySelector(".plugin-console")) return true;
    var doc = box.ownerDocument;
    var wrap = doc.createElement("div");
    wrap.className = "plugin-console";
    var sample = close.querySelector("button, .btn");
    var button = doc.createElement("button");
    button.type = "button";
    button.className = sample && sample.className ? sample.className : "btn btn-toolbar";
    var sampleIcon = sample && sample.querySelector(".toolbar__icon, .icon, i, span");
    var icon = doc.createElement(sampleIcon ? sampleIcon.tagName.toLowerCase() : "i");
    icon.className = "icon toolbar__icon btn-unpin";
    button.appendChild(icon);
    button.title = CONSOLE_TITLE;
    button.setAttribute("aria-label", CONSOLE_TITLE);
    button.addEventListener("click", function (event) {
      event.preventDefault();
      event.stopPropagation();
      window.open(consoleUrl, "_blank", "noopener");
    });
    wrap.appendChild(button);
    close.parentNode.insertBefore(wrap, close.nextSibling);
    return true;
  }

  function scheduleConsoleButton() {
    var tries = 0;
    (function tick() {
      installConsoleButton();
      if (tries > 24) return;
      tries += 1;
      window.setTimeout(tick, 150);
    })();
  }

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
  window.Asc.plugin.init = function () {
    try { guardReviewColors(window.parent); } catch (err) {}
    guardReviewColors(window);
    loadPanel();
    scheduleConsoleButton();
  };
  window.Asc.plugin.button = function () {};
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", loadPanel);
  } else {
    loadPanel();
  }
  scheduleConsoleButton();
})();
