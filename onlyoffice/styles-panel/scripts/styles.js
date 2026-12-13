(function () {
  // Same labels as the Home ribbon: ru.json DE.Controllers.Main txtStyle_*.
  // The ribbon takes the internal English name, replaces spaces with "_",
  // and reads txtStyle_<key>. Custom styles keep the name stored in the file.
  var STYLE_LABELS = {
    "Normal": "Обычный",
    "No Spacing": "Без интервала",
    "Heading 1": "Заголовок 1",
    "Heading 2": "Заголовок 2",
    "Heading 3": "Заголовок 3",
    "Heading 4": "Заголовок 4",
    "Heading 5": "Заголовок 5",
    "Heading 6": "Заголовок 6",
    "Heading 7": "Заголовок 7",
    "Heading 8": "Заголовок 8",
    "Heading 9": "Заголовок 9",
    "Title": "Название",
    "Subtitle": "Подзаголовок",
    "Quote": "Цитата",
    "Intense Quote": "Выделенная цитата",
    "List Paragraph": "Абзац списка",
    "footnote text": "Текст сноски",
    "Caption": "Название",
    "endnote text": "Текст концевой сноски",
    "Default Paragraph Font": "Стандартный шрифт абзаца",
    "No List": "Нет списка",
    "Intense Emphasis": "Сильное выделение",
    "Intense Reference": "Сильная ссылка",
    "Subtle Emphasis": "Слабое выделение",
    "Emphasis": "Выделение",
    "Strong": "Строгий",
    "Subtle Reference": "Слабая ссылка",
    "Book Title": "Название книги",
    "footnote reference": "Текст сноски",
    "endnote reference": "Текст концевой сноски",
    "TOC Heading": "Заголовок оглавления"
  };

  var labelsByLower = {};
  Object.keys(STYLE_LABELS).forEach(function (name) {
    labelsByLower[name.toLowerCase()] = STYLE_LABELS[name];
  });

  var PREVIEW_KEY = "oo-styles-panel-show-look";
  var currentName = "";
  var showLook = false;

  function labelFor(name) {
    if (STYLE_LABELS[name]) return STYLE_LABELS[name];
    var lower = String(name || "").toLowerCase();
    return labelsByLower[lower] || name;
  }

  function setStatus(text) {
    var el = document.getElementById("status");
    if (!el) return;
    el.textContent = text || "";
    el.className = text ? "visible" : "";
  }

  function asPayload(payload) {
    if (payload && typeof payload === "object" && Array.isArray(payload.styles)) {
      return payload;
    }
    if (typeof payload === "string") {
      try {
        var parsed = JSON.parse(payload);
        if (parsed && Array.isArray(parsed.styles)) return parsed;
      } catch (e) {}
    }
    return { styles: [], current: "" };
  }

  function rank(item) {
    var name = String(item.name || "").toLowerCase();
    if (name === "normal") return [0, 0, ""];
    var heading = /^heading (\d+)$/.exec(name);
    if (heading) return [1, parseInt(heading[1], 10), ""];
    return [2, 0, labelFor(item.name)];
  }

  function cssFont(family) {
    var name = String(family || "").trim();
    if (!name || name.charAt(0) === "+") return "";
    return '"' + name.replace(/"/g, "") + '", "Helvetica Neue", Helvetica, Arial, sans-serif';
  }

  function previewPx(points) {
    if (!points || points <= 0) return "";
    var px = Math.round(points * 96 / 72);
    if (px < 12) px = 12;
    if (px > 22) px = 22;
    return px + "px";
  }

  function applyLook(button, item) {
    var preview = item.preview || {};
    var family = cssFont(preview.font);
    if (family) button.style.fontFamily = family;
    var size = previewPx(preview.size);
    if (size) button.style.fontSize = size;
    button.style.fontWeight = preview.bold ? "700" : "400";
    button.style.fontStyle = preview.italic ? "italic" : "normal";
    var decoration = [];
    if (preview.underline) decoration.push("underline");
    if (preview.strike) decoration.push("line-through");
    button.style.textDecoration = decoration.join(" ") || "none";
    if (preview.color) button.style.color = preview.color;
  }

  function render(payload) {
    var data = asPayload(payload);
    currentName = data.current || "";
    var styles = data.styles.slice().sort(function (a, b) {
      var ra = rank(a);
      var rb = rank(b);
      if (ra[0] !== rb[0]) return ra[0] - rb[0];
      if (ra[1] !== rb[1]) return ra[1] - rb[1];
      return String(ra[2]).localeCompare(String(rb[2]), "ru");
    });
    var list = document.getElementById("list");
    list.className = showLook ? "look" : "";
    list.textContent = "";
    if (!styles.length) {
      setStatus("В документе нет стилей");
      return;
    }
    setStatus("");
    styles.forEach(function (item) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "style" + (item.name === currentName ? " current" : "");
      button.textContent = labelFor(item.name);
      if (showLook) applyLook(button, item);
      button.addEventListener("click", function () {
        applyStyle(item.name);
      });
      list.appendChild(button);
    });
  }

  function readStyles() {
    function cssColor(color) {
      try {
        if (!color) return "";
        var r;
        var g;
        var b;
        if (typeof color.GetR === "function") {
          r = color.GetR();
          g = color.GetG();
          b = color.GetB();
        } else if (typeof color.r === "number") {
          r = color.r;
          g = color.g;
          b = color.b;
        } else {
          return "";
        }
        if (r == null || g == null || b == null) return "";
        return "rgb(" + Math.round(r) + "," + Math.round(g) + "," + Math.round(b) + ")";
      } catch (e) {
        return "";
      }
    }

    function enabled(value) {
      return value === true || value === 1 || value === "single";
    }

    function fontPoints(size) {
      if (typeof size !== "number" || !(size > 0)) return 0;
      // Builder API measures font size in half-points (22 = 11 pt).
      return size >= 16 ? size / 2 : size;
    }

    function previewOf(style) {
      var preview = {
        font: "",
        size: 0,
        bold: false,
        italic: false,
        underline: false,
        strike: false,
        color: ""
      };
      try {
        var textPr = style.GetTextPr && style.GetTextPr();
        if (!textPr) return preview;
        if (textPr.GetFontFamily) preview.font = textPr.GetFontFamily() || "";
        if (textPr.GetFontSize) preview.size = fontPoints(textPr.GetFontSize());
        if (textPr.GetBold) preview.bold = enabled(textPr.GetBold());
        if (textPr.GetItalic) preview.italic = enabled(textPr.GetItalic());
        if (textPr.GetUnderline) preview.underline = enabled(textPr.GetUnderline());
        if (textPr.GetStrikeout) preview.strike = enabled(textPr.GetStrikeout());
        if (textPr.GetColor) preview.color = cssColor(textPr.GetColor());
      } catch (e) {}
      return preview;
    }

    function styleType(style) {
      try {
        if (style.GetType) return String(style.GetType() || "").toLowerCase();
      } catch (e) {}
      return "";
    }

    var doc = Api.GetDocument();
    var styles = doc.GetAllStyles();
    var items = [];
    var seen = {};
    for (var i = 0; i < styles.length; i++) {
      var style = styles[i];
      if (!style || !style.GetName) continue;
      var type = styleType(style);
      if (type === "table" || type === "numbering") continue;
      var name = style.GetName();
      if (!name || seen[name]) continue;
      seen[name] = true;
      items.push({ name: name, preview: previewOf(style) });
    }
    var current = "";
    try {
      var paragraph = doc.GetCurrentParagraph();
      if (paragraph && paragraph.GetStyle) {
        var currentStyle = paragraph.GetStyle();
        if (currentStyle && currentStyle.GetName) current = currentStyle.GetName();
      }
    } catch (e) {}
    return JSON.stringify({ styles: items, current: current });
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
      var type = "";
      try {
        if (style.GetType) type = String(style.GetType() || "").toLowerCase();
      } catch (e) {}
      if (type === "character") {
        var selected = doc.GetRangeBySelect();
        if (selected && selected.SetStyle) {
          selected.SetStyle(style);
          return "ok";
        }
        return "no-selection";
      }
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
      else if (result === "no-selection") setStatus("Выделите текст для этого стиля");
      else if (result === "no-target") setStatus("Поставьте курсор в абзац");
      refresh();
    });
  }

  function loadLook() {
    try {
      showLook = window.localStorage.getItem(PREVIEW_KEY) === "1";
    } catch (e) {
      showLook = false;
    }
    document.getElementById("show-look").checked = showLook;
  }

  window.Asc.plugin.init = function () {
    loadLook();
    document.getElementById("refresh").addEventListener("click", refresh);
    document.getElementById("show-look").addEventListener("change", function (event) {
      showLook = !!event.target.checked;
      try {
        window.localStorage.setItem(PREVIEW_KEY, showLook ? "1" : "0");
      } catch (e) {}
      refresh();
    });
    window.Asc.plugin.event_onDocumentContentReady = refresh;
    refresh();
  };
})();
