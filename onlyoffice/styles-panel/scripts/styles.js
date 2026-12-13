(function () {
  var currentName = "";

  function setStatus(text) {
    var el = document.getElementById("status");
    if (el) el.textContent = text || "";
  }

  function asPayload(payload) {
    if (payload && typeof payload === "object" && Array.isArray(payload.names)) {
      return payload;
    }
    if (typeof payload === "string") {
      try {
        var parsed = JSON.parse(payload);
        if (parsed && Array.isArray(parsed.names)) return parsed;
      } catch (e) {}
    }
    return { names: [], current: "" };
  }

  function rank(name) {
    var lower = String(name).toLowerCase();
    if (lower === "normal" || lower === "обычный") return 0;
    if (lower.indexOf("heading") === 0 || lower.indexOf("заголовок") === 0) return 1;
    return 2;
  }

  function render(payload) {
    var data = asPayload(payload);
    currentName = data.current || "";
    var names = data.names.slice().sort(function (a, b) {
      var ra = rank(a);
      var rb = rank(b);
      if (ra !== rb) return ra - rb;
      return String(a).localeCompare(String(b), "ru");
    });
    var list = document.getElementById("list");
    list.textContent = "";
    if (!names.length) {
      setStatus("В документе нет стилей");
      return;
    }
    setStatus(currentName ? "Сейчас: " + currentName : "Нажмите стиль, чтобы применить к абзацу");
    names.forEach(function (name) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "style" + (name === currentName ? " current" : "");
      button.textContent = name;
      button.addEventListener("click", function () {
        applyStyle(name);
      });
      list.appendChild(button);
    });
  }

  function readStyles() {
    var doc = Api.GetDocument();
    var styles = doc.GetAllStyles();
    var names = [];
    var seen = {};
    for (var i = 0; i < styles.length; i++) {
      var style = styles[i];
      if (!style || !style.GetName) continue;
      var name = style.GetName();
      if (!name || seen[name]) continue;
      seen[name] = true;
      names.push(name);
    }
    var current = "";
    try {
      var paragraph = doc.GetCurrentParagraph();
      if (paragraph && paragraph.GetStyle) {
        var currentStyle = paragraph.GetStyle();
        if (currentStyle && currentStyle.GetName) current = currentStyle.GetName();
      }
    } catch (e) {}
    return JSON.stringify({ names: names, current: current });
  }

  function refresh() {
    setStatus("Загрузка…");
    window.Asc.plugin.callCommand(readStyles, false, false, function (payload) {
      render(payload);
    });
  }

  function applyStyle(name) {
    Asc.scope.styleName = name;
    window.Asc.plugin.callCommand(function () {
      var doc = Api.GetDocument();
      var style = doc.GetStyle(Asc.scope.styleName);
      if (!style) return "missing";
      var paragraph = doc.GetCurrentParagraph();
      if (paragraph && paragraph.SetStyle) {
        paragraph.SetStyle(style);
        return "ok";
      }
      var range = doc.GetRangeBySelect();
      if (range && range.SetStyle) {
        range.SetStyle(style);
        return "ok";
      }
      return "no-target";
    }, false, true, function (result) {
      if (result === "missing") setStatus("Стиль не найден");
      else if (result === "no-target") setStatus("Поставьте курсор в абзац");
      refresh();
    });
  }

  window.Asc.plugin.init = function () {
    document.getElementById("refresh").addEventListener("click", refresh);
    window.Asc.plugin.event_onDocumentContentReady = refresh;
    refresh();
  };
})();
