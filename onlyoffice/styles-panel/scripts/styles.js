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
    if (!name) return "";
    if (name.charAt(0) === "+" || /^major/i.test(name) || /^minor/i.test(name)) {
      name = /mn|minor/i.test(name) ? "Calibri" : "Cambria";
    }
    var key = name.toLowerCase();
    var stacks = {
      "calibri": '"Calibri", "Carlito", Arial, sans-serif',
      "calibri light": '"Calibri Light", "Calibri", "Carlito", Arial, sans-serif',
      "carlito": '"Carlito", "Calibri", Arial, sans-serif',
      "cambria": '"Cambria", "Caladea", "Times New Roman", Times, serif',
      "caladea": '"Caladea", "Cambria", "Times New Roman", Times, serif',
      "times new roman": '"Times New Roman", Times, serif',
      "liberation serif": '"Liberation Serif", "Times New Roman", Times, serif',
      "georgia": 'Georgia, "Times New Roman", serif',
      "palatino linotype": '"Palatino Linotype", Palatino, serif',
      "book antiqua": '"Book Antiqua", Palatino, serif',
      "garamond": 'Garamond, "Times New Roman", serif',
      "constantia": 'Constantia, "Cambria", serif',
      "arial": 'Arial, "Liberation Sans", sans-serif',
      "liberation sans": '"Liberation Sans", Arial, sans-serif',
      "verdana": 'Verdana, Arial, sans-serif',
      "tahoma": 'Tahoma, Arial, sans-serif',
      "trebuchet ms": '"Trebuchet MS", Arial, sans-serif',
      "segoe ui": '"Segoe UI", Arial, sans-serif',
      "comic sans ms": '"Comic Sans MS", cursive',
      "courier new": '"Courier New", Courier, monospace',
      "liberation mono": '"Liberation Mono", "Courier New", monospace',
      "consolas": 'Consolas, "Courier New", monospace',
      "symbol": "Symbol, sans-serif",
      "wingdings": "Wingdings, sans-serif"
    };
    if (stacks[key]) return stacks[key];
    return '"' + name.replace(/"/g, "") + '", sans-serif';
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
      var preview = item.preview || {};
      var name = document.createElement("span");
      name.className = "name";
      name.textContent = labelFor(item.name);
      if (showLook && preview.marker) {
        var marker = document.createElement("span");
        marker.className = "marker";
        marker.textContent = preview.marker;
        var markerFamily = cssFont(preview.markerFont);
        if (markerFamily) marker.style.fontFamily = markerFamily;
        var markerSize = previewPx(preview.size);
        if (markerSize) marker.style.fontSize = markerSize;
        if (preview.color) marker.style.color = preview.color;
        button.appendChild(marker);
      }
      button.appendChild(name);
      if (showLook) applyLook(name, item);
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

    function themeToken(name) {
      var value = String(name || "").trim();
      if (!value) return "";
      if (value.charAt(0) === "+" || /^major/i.test(value) || /^minor/i.test(value)) return value;
      return "";
    }

    function realFont(name) {
      return themeToken(name) ? "" : String(name || "").trim();
    }

    function styleJson(style) {
      try {
        if (style.ToJSON) return JSON.parse(style.ToJSON(true)) || {};
      } catch (e) {}
      return {};
    }

    function themeKind(token) {
      if (typeof token === "number" && token >= 0 && token <= 7) return token <= 3 ? "major" : "minor";
      var value = String(token == null ? "" : token);
      if (!value) return "";
      if (/^major/i.test(value) || value.indexOf("+mj") === 0) return "major";
      if (/^minor/i.test(value) || value.indexOf("+mn") === 0) return "minor";
      if (/^[0-7]$/.test(value)) return Number(value) <= 3 ? "major" : "minor";
      return "";
    }

    function findThemeMap(doc) {
      try {
        var node = doc.Document && doc.Document.sE && doc.Document.sE();
        for (var depth = 0; node && depth < 4; depth++) {
          if (node.vea && (node.vea["+mj-lt"] || node.vea.majorHAnsi || node.vea["+mn-lt"])) return node.vea;
          if (node.oq) {
            node = node.oq;
            continue;
          }
          if (node.uh) {
            node = node.uh;
            continue;
          }
          break;
        }
      } catch (e) {}
      return null;
    }

    function themeFace(map, kind) {
      var major = (map && (map["+mj-lt"] || map.majorHAnsi || map.majorAscii)) || "Cambria";
      var minor = (map && (map["+mn-lt"] || map.minorHAnsi || map.minorAscii)) || "Calibri";
      if (kind === "major") return major;
      if (kind === "minor") return minor;
      return "";
    }

    function faceOf(data, explicit, map) {
      var fonts = (data && data.rPr && data.rPr.rFonts) || {};
      var kind = themeKind(fonts.hAnsiTheme || fonts.asciiTheme || "");
      if (!kind) kind = themeKind(explicit);
      var fromTheme = themeFace(map, kind);
      if (fromTheme) return fromTheme;
      if (explicit && !themeKind(explicit)) return String(explicit).trim();
      return fonts.hAnsi || fonts.ascii || "";
    }

    function isMarkFont(name) {
      var key = String(name || "").toLowerCase();
      return key === "symbol" || key === "webdings" || key.indexOf("wingdings") === 0;
    }

    function previewOf(style, data) {
      var preview = {
        font: "",
        size: 0,
        bold: false,
        italic: false,
        underline: false,
        strike: false,
        color: "",
        marker: "",
        markerFont: ""
      };
      try {
        var textPr = style.GetTextPr && style.GetTextPr();
        if (textPr) {
          if (textPr.GetFontFamily) preview.font = textPr.GetFontFamily() || "";
          if (textPr.GetFontSize) preview.size = fontPoints(textPr.GetFontSize());
          if (textPr.GetBold) preview.bold = enabled(textPr.GetBold());
          if (textPr.GetItalic) preview.italic = enabled(textPr.GetItalic());
          if (textPr.GetUnderline) preview.underline = enabled(textPr.GetUnderline());
          if (textPr.GetStrikeout) preview.strike = enabled(textPr.GetStrikeout());
          if (textPr.GetColor) preview.color = cssColor(textPr.GetColor());
        }
      } catch (e) {}
      preview.font = faceOf(data, preview.font, themeMap);
      var marker = markerOf(data);
      preview.marker = marker.text;
      preview.markerFont = marker.font;
      return preview;
    }

    function formatNumber(value, format) {
      var number = value > 0 ? value : 1;
      if (format === "upperLetter" || format === "lowerLetter") {
        var letters = "";
        var rest = number;
        while (rest > 0) {
          rest -= 1;
          letters = String.fromCharCode(65 + (rest % 26)) + letters;
          rest = Math.floor(rest / 26);
        }
        return format === "lowerLetter" ? letters.toLowerCase() : letters;
      }
      if (format === "upperRoman" || format === "lowerRoman") {
        var map = [[1000, "m"], [900, "cm"], [500, "d"], [400, "cd"], [100, "c"], [90, "xc"], [50, "l"], [40, "xl"], [10, "x"], [9, "ix"], [5, "v"], [4, "iv"], [1, "i"]];
        var roman = "";
        var left = number > 3999 ? 3999 : number;
        for (var i = 0; i < map.length; i++) {
          while (left >= map[i][0]) {
            roman += map[i][1];
            left -= map[i][0];
          }
        }
        return format === "upperRoman" ? roman.toUpperCase() : roman;
      }
      var text = String(number);
      if (format === "decimalZero" && text.length < 2) text = "0" + text;
      return text;
    }

    function levelByIndex(levels, index) {
      if (!levels) return null;
      for (var i = 0; i < levels.length; i++) {
        var level = levels[i];
        if (!level) continue;
        if (typeof level.ilvl === "number" && level.ilvl === index) return level;
      }
      return levels[index] || null;
    }

    function markerOf(data) {
      var empty = { text: "", font: "" };
      try {
        var numPr = data && data.pPr && data.pPr.numPr;
        var numbering = data && data.numbering;
        if (!numPr || !numbering || numbering.num == null) return empty;
        var numDef = numbering.num[numPr.numId];
        if (!numDef && numbering.num) numDef = numbering.num[String(numPr.numId)];
        if (!numDef) return empty;
        var abstractId = numDef.abstractNumId;
        var abstractNum = numbering.abstractNum && (numbering.abstractNum[abstractId] || numbering.abstractNum[String(abstractId)]);
        var levels = abstractNum && abstractNum.lvl;
        var index = typeof numPr.ilvl === "number" ? numPr.ilvl : 0;
        var level = levelByIndex(levels, index);
        var startOverride = null;
        var overrides = numDef.lvlOverride || [];
        for (var i = 0; i < overrides.length; i++) {
          var override = overrides[i];
          if (!override || override.ilvl !== index) continue;
          if (override.lvl) level = override.lvl;
          if (typeof override.startOverride === "number") startOverride = override.startOverride;
        }
        if (!level) return empty;
        var format = level.numFmt && level.numFmt.val || "";
        if (!format || format === "none") return empty;
        var font = faceOf(level, "", themeMap);
        if (format === "bullet") {
          var bullet = level.lvlText || "•";
          if (bullet.charCodeAt(0) >= 0xF000) bullet = "•";
          return { text: bullet, font: font };
        }
        var template = level.lvlText || "%" + (index + 1) + ".";
        var text = template.replace(/%([1-9])/g, function (_, digit) {
          var levelIndex = parseInt(digit, 10) - 1;
          var source = levelByIndex(levels, levelIndex) || {};
          var sourceFormat = source.numFmt && source.numFmt.val || "decimal";
          var start = levelIndex === index && startOverride != null
            ? startOverride
            : (typeof source.start === "number" ? source.start : 1);
          return formatNumber(start, sourceFormat);
        });
        return { text: text, font: font || "" };
      } catch (e) {
        return empty;
      }
    }

    function styleType(style) {
      try {
        if (style.GetType) return String(style.GetType() || "").toLowerCase();
      } catch (e) {}
      return "";
    }

    function basedOnName(data) {
      var basedOn = data && data.basedOn;
      return typeof basedOn === "string" ? basedOn : "";
    }

    function resolveTheme(font, major, minor) {
      var token = themeToken(font);
      if (!token) return realFont(font);
      return /mn|minor/i.test(token) ? minor : major;
    }

    var doc = Api.GetDocument();
    var themeMap = findThemeMap(doc);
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
      var data = styleJson(style);
      items.push({ name: name, basedOn: basedOnName(data), preview: previewOf(style, data) });
    }
    var minorFont = themeFace(themeMap, "minor");
    var majorFont = themeFace(themeMap, "major");
    function inheritedFont(item, depth) {
      var own = resolveTheme(item.preview.font, majorFont, minorFont);
      if (own) return own;
      if (!item.basedOn || depth > 6) return minorFont;
      for (var n = 0; n < items.length; n++) {
        if (items[n].name === item.basedOn) return inheritedFont(items[n], depth + 1);
      }
      return minorFont;
    }
    for (var r = 0; r < items.length; r++) {
      items[r].preview.font = inheritedFont(items[r], 0);
      if (items[r].preview.marker && !isMarkFont(items[r].preview.markerFont)) {
        items[r].preview.markerFont = items[r].preview.font;
      }
      delete items[r].basedOn;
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
