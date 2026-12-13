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
  var LIST_KEY = "oo-styles-panel-list-mode";
  var currentName = "";
  var showLook = false;
  var listMode = "all";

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
    return { styles: [], current: "", usedReady: false };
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
    button.style.textTransform = preview.caps ? "uppercase" : "none";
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
    if (listMode === "used" && data.usedReady) {
      styles = styles.filter(function (item) { return item.used; });
    }
    var list = document.getElementById("list");
    list.className = showLook ? "look" : "";
    list.textContent = "";
    if (!styles.length) {
      setStatus(listMode === "used" && data.usedReady
        ? "В документе нет используемых стилей"
        : "В документе нет стилей");
      return;
    }
    if (listMode === "used" && !data.usedReady) {
      setStatus("Не удалось определить используемые стили");
    } else {
      setStatus("");
    }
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
        var markerSize = previewPx(preview.markerSize || preview.size);
        if (markerSize) marker.style.fontSize = markerSize;
        marker.style.fontWeight = preview.markerBold ? "700" : "400";
        marker.style.fontStyle = preview.markerItalic ? "italic" : "normal";
        marker.style.textTransform = preview.markerCaps ? "uppercase" : "none";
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
        } else if (typeof color.ob === "number") {
          r = color.ob;
          g = color.Hc;
          b = color.Db;
        } else {
          return "";
        }
        if (r == null || g == null || b == null) return "";
        if (color.Vf === true || color.Auto === true) return "";
        r = Math.round(r);
        g = Math.round(g);
        b = Math.round(b);
        // background1 without its shade is white and disappears on the white card.
        if (r >= 250 && g >= 250 && b >= 250) return "";
        return "rgb(" + r + "," + g + "," + b + ")";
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

    function firstFont(map, keys) {
      if (!map) return "";
      for (var i = 0; i < keys.length; i++) {
        var value = map[keys[i]];
        if (typeof value === "string" && value.trim()) return value.trim();
      }
      return "";
    }

    function themeFontsOf(doc) {
      var found = null;
      function visit(node, depth, seen) {
        if (found || !node || depth > 5 || seen.indexOf(node) >= 0) return;
        seen.push(node);
        if (node.vea) {
          var major = firstFont(node.vea, ["+mj-lt", "majorHAnsi", "majorAscii"]);
          var minor = firstFont(node.vea, ["+mn-lt", "minorHAnsi", "minorAscii"]);
          if (major || minor) {
            found = { major: major || "Cambria", minor: minor || "Calibri" };
            return;
          }
        }
        visit(node.oq, depth + 1, seen);
        visit(node.uh, depth + 1, seen);
      }
      try {
        var theme = doc.Document && doc.Document.sE && doc.Document.sE();
        visit(theme, 0, []);
      } catch (e) {}
      return found || { major: "Cambria", minor: "Calibri" };
    }

    function ownLatin(fonts, themeFonts) {
      if (!fonts) return "";
      var kind = themeKind(fonts.hAnsiTheme || fonts.asciiTheme || "");
      if (kind === "major") return themeFonts.major;
      if (kind === "minor") return themeFonts.minor;
      var named = fonts.hAnsi || fonts.ascii || "";
      if (named && !themeKind(named)) return String(named).trim();
      return "";
    }

    function latinFromStyle(internal, themeFonts) {
      try {
        var fonts = internal && internal.gb && internal.gb.Mb;
        if (!fonts) return "";
        return ownLatin({
          hAnsi: fonts.ui && fonts.ui.za,
          ascii: fonts.rg && fonts.rg.za,
          hAnsiTheme: fonts.jF,
          asciiTheme: fonts.XE
        }, themeFonts);
      } catch (e) {
        return "";
      }
    }

    function styleChain(style) {
      var chain = [];
      var guard = [];
      var current = style && style.hf;
      while (current && guard.length < 8 && guard.indexOf(current) < 0) {
        guard.push(current);
        chain.push(current);
        var parent = null;
        try {
          if (current.Gl != null && current.Gl !== "" && current.Ba && current.Ba.hf) {
            parent = current.Ba.hf[current.Gl];
          }
        } catch (e) {}
        if (!parent || parent === current) break;
        current = parent;
      }
      return chain;
    }

    function resolvedLatin(style, themeFonts) {
      var chain = styleChain(style);
      var font = "";
      for (var i = chain.length - 1; i >= 0; i--) {
        var own = latinFromStyle(chain[i], themeFonts);
        if (own) font = own;
      }
      return font || themeFonts.minor;
    }

    // yn = all caps, ee = italic, Yc = bold. Undefined means "inherit".
    function resolvedFlag(style, field) {
      var chain = styleChain(style);
      var value = false;
      for (var i = chain.length - 1; i >= 0; i--) {
        var own = null;
        try {
          own = chain[i].gb ? chain[i].gb[field] : null;
        } catch (e) {}
        if (own === true || own === false) value = own;
      }
      return value;
    }

    function resolvedColor(style) {
      var chain = styleChain(style);
      var color = "";
      for (var i = chain.length - 1; i >= 0; i--) {
        var textPr = null;
        try {
          textPr = chain[i].gb;
        } catch (e) {}
        if (!textPr) continue;
        var next = "";
        try {
          // zuh applies the theme color and its shade. GetColor returns only
          // the theme base, so background1 stays white and the shade is lost.
          if (typeof textPr.zuh === "function") next = cssColor(textPr.zuh());
        } catch (e2) {}
        if (!next) {
          try {
            next = cssColor(textPr.va);
          } catch (e3) {}
        }
        if (next) color = next;
      }
      return color;
    }

    function triState(value) {
      if (value === true || value === 1) return true;
      if (value === false || value === 0) return false;
      return null;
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
        caps: false,
        marker: "",
        markerFont: "",
        markerItalic: null,
        markerBold: null,
        markerCaps: null,
        markerSize: 0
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
      var marker = markerOf(data);
      preview.marker = marker.text;
      preview.markerFont = marker.font;
      preview.markerItalic = marker.italic;
      preview.markerBold = marker.bold;
      preview.markerCaps = marker.caps;
      preview.markerSize = marker.size;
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

    function halfPoints(value) {
      if (typeof value !== "number" || !(value > 0)) return 0;
      return value / 2;
    }

    function levelLook(level) {
      var rPr = level && level.rPr || {};
      var font = ownLatin(rPr.rFonts, themeFonts);
      if (!font && rPr.fontFamily && rPr.fontFamily.name) font = String(rPr.fontFamily.name).trim();
      return {
        font: font,
        italic: triState(rPr.i),
        bold: triState(rPr.b),
        caps: triState(rPr.caps),
        size: halfPoints(rPr.sz)
      };
    }

    function markerOf(data) {
      var empty = { text: "", font: "", italic: null, bold: null, caps: null, size: 0 };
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
        var look = levelLook(level);
        if (format === "bullet") {
          var bullet = level.lvlText || "•";
          if (bullet.charCodeAt(0) >= 0xF000) bullet = "•";
          return {
            text: bullet,
            font: look.font,
            italic: look.italic,
            bold: look.bold,
            caps: look.caps,
            size: look.size
          };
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
        return {
          text: text,
          font: look.font || "",
          italic: look.italic,
          bold: look.bold,
          caps: look.caps,
          size: look.size
        };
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

    function collectUsed(doc) {
      try {
        var logic = doc.Document;
        if (!logic || typeof logic.lp !== "function" || typeof logic.np !== "function") return null;
        var manager = logic.np();
        var idToName = {};
        var all = doc.GetAllStyles() || [];
        for (var i = 0; i < all.length; i++) {
          var style = all[i];
          try {
            if (!style || !style.GetName || !style.hf || typeof style.hf.Jc !== "function") continue;
            var id = style.hf.Jc();
            var name = style.GetName();
            if (id && name) idToName[id] = name;
          } catch (e) {}
        }
        var used = {};
        function note(id) {
          var name = id && idToName[id];
          if (name) used[name] = true;
        }
        var defaults = manager.Bd || {};
        var paragraphs = logic.lp() || [];
        var plainRun = false;
        function walk(node, depth) {
          if (!node || depth > 6) return;
          var children = node.aa;
          if (!children || !children.length) return;
          for (var c = 0; c < children.length; c++) {
            var el = children[c];
            if (!el || el === node) continue;
            // A run keeps its character style on la.On. No style means the default font.
            if (el.la && el.la.Mb) {
              if (el.la.On) note(el.la.On);
              else plainRun = true;
              continue;
            }
            if (el.Kb) walk(el.Kb, depth + 1);
            if (el.aa) walk(el, depth + 1);
          }
        }
        for (var p = 0; p < paragraphs.length; p++) {
          var para = paragraphs[p];
          var styleId = null;
          try {
            var direct = para.ah && para.ah.la && para.ah.la.Hb;
            if (direct) styleId = direct.zo;
          } catch (e2) {}
          note(styleId || defaults.Fa);
          if (para.gb && para.gb.On) note(para.gb.On);
          walk(para, 0);
        }
        if (plainRun) note(defaults.D1);
        return used;
      } catch (e) {
        return null;
      }
    }

    var doc = Api.GetDocument();
    var themeFonts = themeFontsOf(doc);
    var usedMap = collectUsed(doc);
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
      var preview = previewOf(style, data);
      preview.font = resolvedLatin(style, themeFonts);
      preview.bold = resolvedFlag(style, "Yc");
      preview.italic = resolvedFlag(style, "ee");
      preview.caps = resolvedFlag(style, "yn");
      var chainColor = resolvedColor(style);
      if (chainColor) preview.color = chainColor;
      if (preview.marker) {
        // Empty numbering run properties inherit the paragraph style.
        // A level that sets its own face, italic, bold or caps keeps them.
        if (!preview.markerFont) preview.markerFont = preview.font;
        if (preview.markerItalic == null) preview.markerItalic = preview.italic;
        if (preview.markerBold == null) preview.markerBold = preview.bold;
        if (preview.markerCaps == null) preview.markerCaps = preview.caps;
      }
      items.push({ name: name, used: !!(usedMap && usedMap[name]), preview: preview });
    }
    var current = "";
    try {
      var paragraph = doc.GetCurrentParagraph();
      if (paragraph && paragraph.GetStyle) {
        var currentStyle = paragraph.GetStyle();
        if (currentStyle && currentStyle.GetName) current = currentStyle.GetName();
      }
    } catch (e) {}
    return JSON.stringify({ styles: items, current: current, usedReady: !!usedMap });
  }

  var startupQueued = false;
  var startupDone = false;

  function refresh() {
    setStatus("Загрузка…");
    window.Asc.plugin.callCommand(readStyles, false, false, function (payload) {
      render(payload);
    });
  }

  function queueStartup(delay) {
    if (startupDone || startupQueued) return;
    startupQueued = true;
    window.setTimeout(function () {
      startupQueued = false;
      if (startupDone) return;
      startupDone = true;
      refresh();
    }, delay);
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
      listMode = window.localStorage.getItem(LIST_KEY) === "used" ? "used" : "all";
    } catch (e) {
      showLook = false;
      listMode = "all";
    }
    document.getElementById("show-look").checked = showLook;
    document.getElementById("list-mode").value = listMode;
  }

  window.Asc.plugin.init = function () {
    loadLook();
    document.getElementById("refresh").addEventListener("click", refresh);
    document.getElementById("list-mode").addEventListener("change", function (event) {
      listMode = event.target.value === "used" ? "used" : "all";
      try {
        window.localStorage.setItem(LIST_KEY, listMode);
      } catch (e) {}
      refresh();
    });
    document.getElementById("show-look").addEventListener("change", function (event) {
      showLook = !!event.target.checked;
      try {
        window.localStorage.setItem(PREVIEW_KEY, showLook ? "1" : "0");
      } catch (e) {}
      refresh();
    });
    window.Asc.plugin.event_onDocumentContentReady = function () {
      queueStartup(700);
    };
    window.setTimeout(function () {
      queueStartup(0);
    }, 1200);
  };
})();
