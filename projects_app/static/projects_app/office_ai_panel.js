(function () {
  var state = {
    userToken: "",
    documentToken: "",
    documentUrls: [],
    turnId: "",
    answer: "",
    reasoning: "",
    reasoningStartedAt: 0,
    reasoningEndedAt: 0,
    reasoningTimer: 0,
    macroNote: "",
    context: { selection: "", document_text: "", headings: "", current_paragraph: "", paragraphs: 0 },
    origins: [],
    pending: {},
    heartbeatTimer: 0,
    ready: false,
    busy: false,
    generation: 0,
    streamAbort: null,
    connecting: null,
    waking: null,
    renderTimer: 0,
    current: null,
    models: [],
    model: null,
    modelOpen: false,
    modelsLoading: null,
    modelChain: null,
    desiredModel: null,
    serverModel: null
  };

  function byId(id) { return document.getElementById(id); }
  function setStatus(text) { byId("status").textContent = text || ""; }

  function setProjectFolder(name) {
    var title = byId("project-title");
    var text = String(name || "").trim();
    if (!title || !text) return;
    title.textContent = text;
    title.title = text;
  }

  function setConsoleLink(url) {
    if (!url) return;
    var link = byId("console-link");
    if (link) link.href = url;
    postParent({ type: "office-ai-console-url", url: url });
  }

  function setConsoleSession(sessionId) {
    if (!sessionId) return;
    setConsoleLink("/ai-console/?next=" + encodeURIComponent("/?session=" + sessionId));
  }

  function allowedOrigin(origin) {
    if (!origin) return false;
    if (origin === window.location.origin) return true;
    return state.origins.indexOf(origin) !== -1;
  }

  function parentOrigin() {
    try {
      var origin = new URL(document.referrer).origin;
      if (allowedOrigin(origin) && origin !== window.location.origin) return origin;
    } catch (err) {}
    return "";
  }

  function postParent(payload) {
    var origin = parentOrigin();
    if (!origin || !window.parent || window.parent === window) return false;
    window.parent.postMessage(payload, origin);
    return true;
  }

  function askParent(command, extra, timeoutMs) {
    return new Promise(function (resolve) {
      var requestId = String(Date.now()) + "-" + Math.random().toString(16).slice(2);
      var timer = window.setTimeout(function () {
        delete state.pending[requestId];
        resolve(null);
      }, timeoutMs || 12000);
      state.pending[requestId] = function (payload) {
        window.clearTimeout(timer);
        resolve(payload);
      };
      var message = extra || {};
      message.type = command;
      message.request_id = requestId;
      if (!postParent(message)) {
        window.clearTimeout(timer);
        delete state.pending[requestId];
        resolve(null);
      }
    });
  }

  function api(path, options) {
    var headers = { "Content-Type": "application/json" };
    if (options.token) headers.Authorization = "Bearer " + options.token;
    var method = options.method || "POST";
    return fetch(path, {
      method: method,
      headers: headers,
      credentials: "same-origin",
      body: method === "GET" || !options.body ? undefined : JSON.stringify(options.body)
    }).then(function (response) {
      return response.text().then(function (text) {
        var payload;
        try {
          payload = text ? JSON.parse(text) : {};
        } catch (err) {
          throw new Error("Консоль вернула не JSON.");
        }
        if (!payload || typeof payload !== "object") payload = {};
        payload.httpStatus = response.status;
        return payload;
      });
    });
  }

  function markdownParse(text) {
    var api = window.marked;
    if (!api) return "";
    if (typeof api.parse === "function") return api.parse(text, { breaks: true, gfm: true });
    if (typeof api === "function") return api(text);
    return "";
  }

  function renderMarkdown(text) {
    var source = String(text || "");
    var html = markdownParse(source);
    if (html && window.DOMPurify) return window.DOMPurify.sanitize(html);
    var escaped = source
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    return "<p>" + escaped.replace(/\n/g, "<br>") + "</p>";
  }

  function addUserMessage(text) {
    var node = document.createElement("div");
    node.className = "msg user";
    var bubble = document.createElement("div");
    bubble.className = "bubble";
    bubble.textContent = text || "";
    node.appendChild(bubble);
    byId("log").appendChild(node);
    byId("log").scrollTop = byId("log").scrollHeight;
  }

  function setThinkingOpen(current, open) {
    if (!current) return;
    current.thinking.classList.toggle("open", open);
    if (current.toggle) current.toggle.setAttribute("aria-expanded", open ? "true" : "false");
    paintThoughtMeta(current);
  }

  function formatThoughtDuration(ms) {
    var seconds = Math.max(1, Math.round(Number(ms || 0) / 1000));
    if (seconds < 60) return seconds + "s";
    var minutes = Math.floor(seconds / 60);
    var rest = seconds % 60;
    return rest ? minutes + "m " + rest + "s" : minutes + "m";
  }

  function paintThoughtMeta(current) {
    current = current || state.current;
    if (!current || !current.time) return;
    var open = current.thinking.classList.contains("open");
    var started = current.reasoningStartedAt || 0;
    if (!open || !started) {
      current.time.textContent = "";
      current.time.hidden = true;
      return;
    }
    var end = current.reasoningEndedAt || Date.now();
    current.time.textContent = formatThoughtDuration(end - started);
    current.time.hidden = false;
  }

  function noteReasoningStart() {
    if (!state.reasoningStartedAt) state.reasoningStartedAt = Date.now();
    if (state.current) state.current.reasoningStartedAt = state.reasoningStartedAt;
    if (state.reasoningTimer) return;
    state.reasoningTimer = window.setInterval(function () {
      if (state.reasoningEndedAt) {
        window.clearInterval(state.reasoningTimer);
        state.reasoningTimer = 0;
        return;
      }
      paintThoughtMeta(state.current);
    }, 1000);
  }

  function noteReasoningEnd() {
    if (!state.reasoningStartedAt || state.reasoningEndedAt) return;
    state.reasoningEndedAt = Date.now();
    if (state.current) state.current.reasoningEndedAt = state.reasoningEndedAt;
    if (state.reasoningTimer) {
      window.clearInterval(state.reasoningTimer);
      state.reasoningTimer = 0;
    }
    paintThoughtMeta(state.current);
  }

  function addAssistantMessage() {
    var node = document.createElement("div");
    node.className = "msg assistant";
    var bubble = document.createElement("div");
    bubble.className = "bubble";
    var thinking = document.createElement("div");
    thinking.className = "thinking";
    thinking.hidden = true;
    var toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = "thinking-toggle";
    toggle.setAttribute("aria-expanded", "false");
    var label = document.createElement("span");
    label.className = "thinking-label";
    label.textContent = "Мысль";
    var time = document.createElement("span");
    time.className = "thinking-time";
    time.hidden = true;
    var chevron = document.createElement("span");
    chevron.className = "thinking-chevron";
    chevron.innerHTML = '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M4.5 6.5L8 9.5L11.5 6.5" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"/></svg>';
    toggle.appendChild(label);
    toggle.appendChild(time);
    toggle.appendChild(chevron);
    var wrap = document.createElement("div");
    wrap.className = "thought-wrap";
    var clip = document.createElement("div");
    clip.className = "thought-clip";
    var thought = document.createElement("div");
    thought.className = "thought";
    clip.appendChild(thought);
    wrap.appendChild(clip);
    thinking.appendChild(toggle);
    thinking.appendChild(wrap);
    var body = document.createElement("div");
    body.className = "body";
    body.textContent = "Думаю";
    bubble.appendChild(thinking);
    bubble.appendChild(body);
    node.appendChild(bubble);
    byId("log").appendChild(node);
    byId("log").scrollTop = byId("log").scrollHeight;
    var current = { node: node, thinking: thinking, toggle: toggle, time: time, thought: thought, body: body, reasoningStartedAt: 0, reasoningEndedAt: 0 };
    toggle.addEventListener("click", function () {
      setThinkingOpen(current, !thinking.classList.contains("open"));
    });
    return current;
  }

  function answerForDisplay(text) {
    var raw = String(text || "");
    var without = raw.replace(/```office-js[\s\S]*?```/g, "");
    var open = without.indexOf("```office-js");
    if (open !== -1) without = without.slice(0, open);
    return without.replace(/\n{3,}/g, "\n\n").trim();
  }

  function officeMacros(text) {
    var found = [];
    var pattern = /```office-js\s*([\s\S]*?)```/g;
    var match;
    while ((match = pattern.exec(String(text || "")))) {
      var code = String(match[1] || "").replace(/^\n/, "").replace(/\n$/, "");
      if (code.trim()) found.push(code);
    }
    return found;
  }

  function macroAuthor() {
    return "IMC Montan AI";
  }

  function applyDocumentMacros(answer, generation) {
    var codes = officeMacros(answer);
    if (!codes.length || generation !== state.generation) return Promise.resolve();
    setStatus("Вношу правку в документ.");
    var notes = [];
    var chain = Promise.resolve();
    codes.forEach(function (code, index) {
      chain = chain.then(function () {
        if (generation !== state.generation) return null;
        return askParent("apply-macro", { code: code, author: macroAuthor() }, 30000).then(function (payload) {
          if (!payload) {
            notes.push("Редактор не применил правку " + (index + 1) + ".");
            return null;
          }
          if (!payload.ok) {
            notes.push("Редактор не применил правку: " + (payload.error || "ошибка"));
            return null;
          }
          notes.push(payload.result ? "Правка внесена в документ. " + payload.result : "Правка внесена в документ.");
          return null;
        });
      });
    });
    return chain.then(function () {
      if (generation !== state.generation) return null;
      state.macroNote = notes.join("\n");
      paintAssistant(true);
      setStatus(notes.some(function (item) { return item.indexOf("не применил") !== -1; }) ? "Правка не внесена." : "Правка внесена в документ.");
      return null;
    });
  }

  function paintAssistant(done) {
    if (!state.current) return;
    if (state.reasoning) {
      state.current.thinking.hidden = false;
      state.current.thought.textContent = state.reasoning;
      paintThoughtMeta();
    }
    var shown = answerForDisplay(state.answer);
    if (state.macroNote) shown = shown ? (shown + "\n\n" + state.macroNote) : state.macroNote;
    if (shown) {
      state.current.body.innerHTML = renderMarkdown(shown);
    } else if (!done) {
      state.current.body.textContent = state.reasoning ? "Пишу ответ" : "Думаю";
    }
    byId("log").scrollTop = byId("log").scrollHeight;
  }

  function schedulePaint() {
    if (state.renderTimer) return;
    state.renderTimer = window.setTimeout(function () {
      state.renderTimer = 0;
      paintAssistant(false);
    }, 30);
  }

  function paintAction() {
    var button = byId("action");
    var sendIcon = byId("icon-send");
    var stopIcon = byId("icon-stop");
    var prompt = byId("prompt").value.trim();
    if (state.busy) {
      button.classList.add("stop");
      button.classList.remove("ready");
      button.disabled = false;
      button.setAttribute("aria-label", "Стоп");
      sendIcon.toggleAttribute("hidden", true);
      stopIcon.toggleAttribute("hidden", false);
      return;
    }
    button.classList.remove("stop");
    button.classList.toggle("ready", Boolean(prompt));
    button.setAttribute("aria-label", "Отправить");
    sendIcon.toggleAttribute("hidden", false);
    stopIcon.toggleAttribute("hidden", true);
    button.disabled = !prompt;
  }

  function setBusy(busy) {
    state.busy = busy;
    paintAction();
    paintModelButton();
  }

  function recentModels() {
    try { return JSON.parse(window.localStorage.getItem("office-ai-recent-models") || "[]") || []; }
    catch (err) { return []; }
  }

  function rememberModel(model) {
    if (!model || !model.id) return;
    var next = [{ id: model.id, providerID: model.providerID }].concat(
      recentModels().filter(function (item) {
        return !(item.id === model.id && item.providerID === model.providerID);
      })
    ).slice(0, 5);
    try { window.localStorage.setItem("office-ai-recent-models", JSON.stringify(next)); } catch (err) {}
  }

  function rememberedVariants() {
    try { return JSON.parse(window.localStorage.getItem("office-ai-model-variants") || "{}") || {}; }
    catch (err) { return {}; }
  }

  function rememberVariant(model, variant) {
    if (!model || !model.id) return;
    var next = rememberedVariants();
    var key = model.providerID + "/" + model.id;
    if (variant && variant !== "default") next[key] = variant;
    else delete next[key];
    try { window.localStorage.setItem("office-ai-model-variants", JSON.stringify(next)); } catch (err) {}
  }

  function cachedCatalog() {
    try { return JSON.parse(window.sessionStorage.getItem("office-ai-model-catalog") || "null"); }
    catch (err) { return null; }
  }

  function storeCatalog(payload) {
    if (!payload || !payload.models) return;
    try {
      window.sessionStorage.setItem("office-ai-model-catalog", JSON.stringify({
        current: payload.current || null,
        models: payload.models || []
      }));
    } catch (err) {}
  }

  function variantLabel(variant) {
    var labels = {
      none: "None",
      thinking: "Thinking",
      default: "Default",
      minimal: "Minimal",
      low: "Low",
      medium: "Medium",
      high: "High",
      xhigh: "XHigh",
      max: "Max"
    };
    if (!variant) return "";
    return labels[variant] || (variant.charAt(0).toUpperCase() + variant.slice(1));
  }

  function namedVariant(item, variant) {
    var allowed = (item && item.variants) || [];
    var value = String(variant || "").trim();
    if (value && value !== "default" && allowed.indexOf(value) !== -1) return value;
    return "";
  }

  function shownVariant(item, preferred) {
    var allowed = (item && item.variants) || [];
    var named = namedVariant(item, preferred);
    if (named) return named;
    var remembered = rememberedVariants()[(item && item.providerID) + "/" + (item && item.id)];
    named = namedVariant(item, remembered);
    if (named) return named;
    if (allowed.indexOf("medium") !== -1) return "medium";
    return "";
  }

  function catalogModel(item) {
    if (!item || !item.id) return null;
    var exact = null;
    var byId = null;
    for (var i = 0; i < state.models.length; i += 1) {
      var row = state.models[i];
      if (!row || row.id !== item.id) continue;
      if (item.providerID && row.providerID === item.providerID) {
        exact = row;
        break;
      }
      if (!byId) byId = row;
    }
    return exact || byId;
  }

  function displayModelName(item) {
    var found = catalogModel(item);
    if (found && found.name && found.name !== found.id) return found.name;
    if (item && item.name && item.name !== item.id) return item.name;
    return (found && found.name) || (item && (item.name || item.id)) || "Модель";
  }

  function modelTitle(item, variant) {
    var name = displayModelName(item);
    var effort = variantLabel(variant);
    return effort ? name + " " + effort : name;
  }

  function currentVariantFor(item) {
    if (state.model && item && state.model.id === item.id && state.model.providerID === item.providerID) {
      return shownVariant(item, state.model.variant);
    }
    return shownVariant(item, "");
  }

  function paintModelButton() {
    var button = byId("model-btn");
    var name = byId("model-name");
    var effort = byId("model-effort-label");
    if (!button || !name || !effort) return;
    var item = state.model;
    var variant = item ? shownVariant(item, item.variant) : "";
    name.textContent = displayModelName(item);
    effort.textContent = variantLabel(variant);
    effort.hidden = !effort.textContent;
    button.disabled = state.busy;
    button.setAttribute("aria-expanded", state.modelOpen ? "true" : "false");
  }

  function closeModelMenu() {
    state.modelOpen = false;
    byId("model-menu").hidden = true;
    paintModelButton();
  }

  function modelMatches(item, query) {
    if (!query) return true;
    var hay = ((item.name || "") + " " + (item.id || "") + " " + (item.providerName || "")).toLowerCase();
    return hay.indexOf(query) !== -1;
  }

  function hasIconToken(hay, token) {
    var start = 0;
    while (start <= hay.length) {
      var index = hay.indexOf(token, start);
      if (index === -1) return false;
      var before = index === 0 ? "" : hay.charAt(index - 1);
      var after = hay.charAt(index + token.length) || "";
      var beforeOk = !before || !/[a-z0-9]/.test(before);
      var afterOk = !after || !/[a-z]/.test(after);
      if (beforeOk && afterOk) return true;
      start = index + 1;
    }
    return false;
  }

  function modelIconKey(item) {
    var id = String((item && item.id) || "").toLowerCase();
    var name = String((item && item.name) || "").toLowerCase();
    var hay = id.replace(/[~/]/g, " ") + " " + name;
    var rules = [
      ["anthropic", ["anthropic", "claude", "fable", "haiku", "opus", "sonnet", "mythos"]],
      ["deepseek", ["deepseek"]],
      ["qwen", ["qwen", "qwq", "alibaba"]],
      ["openai", ["openai", "chatgpt", "codex", "gpt", "o1", "o3", "o4"]],
      ["google", ["google", "gemini", "gemma"]],
      ["mistral", ["mistral", "codestral", "devstral", "magistral", "ministral", "pixtral"]],
      ["xai", ["x-ai", "xai", "grok"]],
      ["meta", ["meta-llama", "llama", "meta"]],
      ["moonshotai", ["moonshot", "kimi"]],
      ["zhipuai", ["zhipu", "glm", "z-ai", "zai"]],
      ["minimax", ["minimax"]],
      ["aion", ["aion", "aion-labs"]],
      ["beam", ["beam"]],
      ["amazon", ["amazon", "bedrock", "nova"]],
      ["nvidia", ["nvidia", "nemotron"]],
      ["tencent", ["tencent", "hunyuan"]],
      ["xiaomi", ["xiaomi", "mimo"]],
      ["cohere", ["cohere"]],
      ["perplexity", ["perplexity", "sonar"]],
      ["stepfun", ["stepfun"]],
      ["microsoft", ["microsoft", "phi"]]
    ];
    for (var i = 0; i < rules.length; i += 1) {
      var tokens = rules[i][1];
      for (var j = 0; j < tokens.length; j += 1) {
        if (hasIconToken(hay, tokens[j])) return rules[i][0];
      }
    }
    var parts = id.split("/");
    for (var k = 0; k < parts.length; k += 1) {
      var part = parts[k].replace(/^~/, "");
      if (part && window.OFFICE_AI_ICONS && window.OFFICE_AI_ICONS[part]) return part;
    }
    return "glyph";
  }

  function modelIconNode(item) {
    var icons = window.OFFICE_AI_ICONS || {};
    var spec = icons[modelIconKey(item)] || icons.glyph;
    var wrap = document.createElement("span");
    wrap.className = "icon";
    wrap.setAttribute("aria-hidden", "true");
    if (!spec) return wrap;
    var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 " + spec.view + " " + spec.view);
    svg.setAttribute("fill", "currentColor");
    svg.innerHTML = spec.body;
    wrap.appendChild(svg);
    return wrap;
  }

  function addModelOption(list, item) {
    var selected = state.model && state.model.id === item.id && state.model.providerID === item.providerID;
    var variant = currentVariantFor(item);
    var button = document.createElement("button");
    button.type = "button";
    button.className = "model-option";
    button.setAttribute("role", "option");
    button.setAttribute("aria-selected", selected ? "true" : "false");
    var name = document.createElement("span");
    name.className = "name";
    name.textContent = displayModelName(item);
    button.appendChild(modelIconNode(item));
    button.appendChild(name);
    if (variant) {
      var effort = document.createElement("span");
      effort.className = "effort";
      effort.textContent = variantLabel(variant);
      button.appendChild(effort);
    }
    button.addEventListener("click", function (event) {
      event.stopPropagation();
      chooseModel(item.id, item.providerID, currentVariantFor(item));
    });
    list.appendChild(button);
  }

  function paintEffortBar() {
    var effort = byId("model-effort");
    var variants = (state.model && state.model.variants) || [];
    var active = state.model ? shownVariant(state.model, state.model.variant) : "";
    effort.innerHTML = "";
    if (variants.length) {
      effort.hidden = false;
      variants.forEach(function (variant) {
        var button = document.createElement("button");
        button.type = "button";
        button.textContent = variantLabel(variant);
        button.setAttribute("aria-pressed", active === variant ? "true" : "false");
        button.addEventListener("click", function (event) {
          event.stopPropagation();
          chooseModel(state.model.id, state.model.providerID, variant);
        });
        effort.appendChild(button);
      });
    } else {
      effort.hidden = true;
    }
  }

  function renderModelMenu() {
    var list = byId("model-list");
    var query = (byId("model-search").value || "").trim().toLowerCase();
    var fragment = document.createDocumentFragment();
    var visible = state.models.filter(function (item) { return modelMatches(item, query); });
    if (!query) {
      var recent = recentModels();
      var recentItems = recent.map(function (wanted) {
        return state.models.filter(function (item) {
          return item.id === wanted.id && item.providerID === wanted.providerID;
        })[0];
      }).filter(Boolean);
      if (recentItems.length) {
        var recentTitle = document.createElement("div");
        recentTitle.className = "model-group";
        recentTitle.textContent = "Недавние";
        fragment.appendChild(recentTitle);
        recentItems.forEach(function (item) { addModelOption(fragment, item); });
      }
    }
    var groups = {};
    var order = [];
    visible.forEach(function (item) {
      var key = item.providerName || item.providerID || "";
      if (!groups[key]) {
        groups[key] = [];
        order.push(key);
      }
      groups[key].push(item);
    });
    order.forEach(function (key) {
      var title = document.createElement("div");
      title.className = "model-group";
      title.textContent = key;
      fragment.appendChild(title);
      groups[key].forEach(function (item) { addModelOption(fragment, item); });
    });
    if (!visible.length) {
      var empty = document.createElement("div");
      empty.className = "model-group";
      empty.textContent = "Модели не найдены.";
      fragment.appendChild(empty);
    }
    list.innerHTML = "";
    list.appendChild(fragment);
    paintEffortBar();
  }

  function openModelMenu() {
    if (state.busy) return;
    if (!state.models.length) {
      loadModels().then(function () {
        if (state.models.length && !state.busy) openModelMenu();
      });
      return;
    }
    state.modelOpen = true;
    byId("model-menu").hidden = false;
    byId("model-search").value = "";
    renderModelMenu();
    paintModelButton();
    byId("model-search").focus();
  }

  function applyCatalog(payload) {
    var models = payload && payload.models;
    if (!models || !models.length) return false;
    state.models = models;
    state.model = payload.current || state.model;
    if (state.model) {
      var found = catalogModel(state.model);
      if (found) {
        state.model = {
          id: found.id,
          providerID: found.providerID,
          name: found.name || found.id,
          variant: state.model.variant || "",
          variants: listCopy(found.variants)
        };
      }
      rememberModel(state.model);
      rememberVariant(state.model, namedVariant(state.model, state.model.variant) || shownVariant(state.model, state.model.variant));
      state.serverModel = state.model;
    }
    storeCatalog({ current: state.model, models: state.models });
    paintModelButton();
    if (state.modelOpen) renderModelMenu();
    return true;
  }

  function loadModels(attempt) {
    attempt = attempt || 0;
    if (!state.documentToken) return Promise.resolve();
    if (state.modelsLoading) return state.modelsLoading;
    state.modelsLoading = api("/office/ai/models/", { token: state.documentToken, body: {} }).then(function (payload) {
      if (!payload.ok) throw new Error(payload.error || "Список моделей недоступен.");
      if (!applyCatalog(payload)) throw new Error("Список моделей недоступен.");
      return payload;
    }).catch(function (err) {
      if (state.models.length) return null;
      paintModelButton();
      if (attempt < 2) {
        return new Promise(function (resolve) {
          window.setTimeout(resolve, 700);
        }).then(function () {
          state.modelsLoading = null;
          return loadModels(attempt + 1);
        });
      }
      setStatus((err && err.message) || "Список моделей недоступен.");
      return null;
    }).then(function (payload) {
      if (attempt >= 2 || state.models.length || payload) state.modelsLoading = null;
      return payload;
    });
    return state.modelsLoading;
  }

  function localCurrent(item, variant) {
    return {
      id: item.id,
      providerID: item.providerID,
      name: item.name || item.id,
      variant: variant || "",
      variants: listCopy(item.variants)
    };
  }

  function listCopy(values) {
    return (values || []).slice();
  }

  function chooseModel(modelId, providerId, variant) {
    if (!state.documentToken || state.busy) return;
    var chosen = state.models.filter(function (item) {
      return item.id === modelId && item.providerID === providerId;
    })[0];
    if (!chosen) return;
    var allowed = chosen.variants || [];
    var nextVariant = namedVariant(chosen, variant) || (variant ? shownVariant(chosen, variant) : shownVariant(chosen, ""));
    if (nextVariant && allowed.length && allowed.indexOf(nextVariant) === -1) {
      nextVariant = shownVariant(chosen, "");
    }
    var previous = state.model;
    state.model = localCurrent(chosen, nextVariant);
    rememberModel(state.model);
    rememberVariant(state.model, nextVariant);
    storeCatalog({ current: state.model, models: state.models });
    paintModelButton();
    if (state.modelOpen) renderModelMenu();
    setStatus("Модель: " + modelTitle(state.model, nextVariant));
    var request = { id: modelId, providerID: providerId, variant: nextVariant || "" };
    state.desiredModel = request;
    var chain = state.modelChain || Promise.resolve();
    state.modelChain = chain.catch(function () { return null; }).then(function () {
      if (state.desiredModel !== request) return null;
      return api("/office/ai/models/select/", {
        token: state.documentToken,
        body: { id: modelId, providerID: providerId, variant: nextVariant }
      }).then(function (payload) {
        if (state.desiredModel !== request) return null;
        if (!payload.ok) throw new Error(payload.error || "Модель не переключилась.");
        state.model = payload.current || state.model;
        state.serverModel = state.model;
        if (state.model) {
          rememberModel(state.model);
          rememberVariant(state.model, namedVariant(state.model, state.model.variant) || nextVariant);
        }
        storeCatalog({ current: state.model, models: state.models });
        paintModelButton();
        if (state.modelOpen) renderModelMenu();
        return payload;
      }).catch(function (err) {
        if (state.desiredModel !== request) return null;
        state.model = state.serverModel || previous;
        storeCatalog({ current: state.model, models: state.models });
        paintModelButton();
        if (state.modelOpen) renderModelMenu();
        setStatus((err && err.message) || "Модель не переключилась.");
        return null;
      });
    });
  }

  function awaitModel() {
    // A missing chain means no model switch is in flight. Promise.resolve()
    // would allocate a new promise on every comparison and recurse forever,
    // which freezes the editor as soon as a message is sent.
    var pending = state.modelChain;
    if (!pending) return Promise.resolve();
    return pending.then(function () {
      if (state.modelChain && state.modelChain !== pending) return awaitModel();
      return null;
    });
  }

  function abortStream() {
    if (!state.streamAbort) return;
    state.streamAbort.abort();
    state.streamAbort = null;
  }

  function resolveDocument(urls) {
    return api("/office/ai/resolve/", {
      token: state.userToken,
      body: { document_urls: urls || [] }
    }).then(function (payload) {
      if (!payload.ok) throw new Error(payload.error || "Документ не распознан.");
      state.documentToken = payload.document_token;
      setProjectFolder(payload.project_folder);
      startHeartbeat();
      return payload;
    });
  }

  function wakeConsole() {
    if (!state.documentToken) return Promise.resolve();
    if (state.waking) return state.waking;
    setStatus("Запускаю консоль.");
    state.waking = api("/office/ai/ready/", { token: state.documentToken, body: {} }).then(function (payload) {
      if (!payload.ok) throw new Error(payload.error || "Консоль не запустилась.");
      setProjectFolder(payload.project_folder);
      setConsoleLink(payload.console_url);
      setConsoleSession(payload.session_id);
      setStatus("Консоль подключена.");
      return loadModels().then(function () { return payload; });
    }).catch(function (err) {
      state.waking = null;
      throw err;
    });
    return state.waking;
  }

  function connectConsole(urls) {
    if (urls && urls.length) state.documentUrls = urls;
    if (!state.userToken) {
      setStatus("Войдите в приложение, чтобы открыть консоль.");
      return Promise.resolve();
    }
    if (state.documentToken) return wakeConsole();
    if (state.connecting) {
      return state.connecting.then(function () {
        if (!state.documentToken && state.documentUrls.length) return connectConsole();
        return null;
      });
    }
    setStatus("Подключаю консоль.");
    state.connecting = Promise.resolve(state.documentUrls).then(function (known) {
      if (known && known.length) return known;
      return askParent("get-document-urls").then(function (payload) {
        state.documentUrls = (payload && payload.document_urls) || [];
        return state.documentUrls;
      });
    }).then(function (documentUrls) {
      if (!documentUrls.length) {
        setStatus("Откройте документ проекта.");
        return null;
      }
      return resolveDocument(documentUrls);
    }).then(function (payload) {
      if (!payload) return null;
      return wakeConsole();
    }).catch(function (err) {
      setStatus(err.message || "Ошибка");
    }).then(function (payload) {
      state.connecting = null;
      return payload;
    });
    return state.connecting;
  }

  function readSse(response, onEvent) {
    var reader = response.body.getReader();
    var decoder = new TextDecoder("utf-8");
    var buffer = "";
    function pump() {
      return reader.read().then(function (result) {
        if (result.done) {
          buffer += decoder.decode();
          if (buffer.trim()) flush(buffer);
          return;
        }
        buffer += decoder.decode(result.value, { stream: true });
        var parts = buffer.split("\n\n");
        buffer = parts.pop();
        parts.forEach(flush);
        return pump();
      });
    }
    function flush(block) {
      block.split("\n").forEach(function (line) {
        if (line.indexOf("data:") !== 0) return;
        try { onEvent(JSON.parse(line.slice(5).trim())); } catch (err) {}
      });
    }
    return pump();
  }

  function heartbeat() {
    if (!state.documentToken) return;
    api("/office/ai/heartbeat/", { token: state.documentToken, body: {} }).catch(function () {});
  }

  function startHeartbeat() {
    if (state.heartbeatTimer) return;
    heartbeat();
    state.heartbeatTimer = window.setInterval(heartbeat, 60000);
  }

  function captureContext() {
    return askParent("capture-context").then(function (payload) {
      if (!payload) return state.context;
      state.context = {
        selection: String(payload.selection || ""),
        document_text: String(payload.document_text || ""),
        headings: String(payload.headings || ""),
        current_paragraph: String(payload.current_paragraph || ""),
        paragraphs: Number(payload.paragraphs || 0)
      };
      setStatus("Документ прочитан, жду модель.");
      return state.context;
    }).catch(function () {
      return state.context;
    });
  }

  function failTurn(message) {
    state.ready = false;
    if (state.current) {
      state.current.node.className = "msg error";
      state.current.body.textContent = message || "Ошибка";
    }
    setStatus(message || "Ошибка");
  }

  function stopTurn() {
    if (!state.busy) return;
    state.generation += 1;
    abortStream();
    if (state.turnId && state.documentToken) {
      api("/office/ai/turns/" + state.turnId + "/cancel/", { token: state.documentToken, body: {} }).catch(function () {});
    }
    if (state.current && !state.answer) {
      state.current.body.textContent = "Остановлено.";
    } else {
      paintAssistant(true);
    }
    setStatus("Остановлено.");
    setBusy(false);
  }

  function keepLongerAnswer(text) {
    var incoming = String(text || "");
    if (incoming && incoming.length >= String(state.answer || "").length) {
      state.answer = incoming;
    }
  }

  function applyTurnSnapshot(payload) {
    if (!payload) return false;
    if (payload.status === "done" && payload.answer) state.answer = payload.answer;
    else keepLongerAnswer(payload.answer);
    if (payload.status === "done") {
      state.ready = true;
      noteReasoningEnd();
      paintAssistant(true);
      if (!officeMacros(state.answer).length) setStatus("Готово.");
      return true;
    }
    if (payload.status === "error" || payload.status === "cancelled") {
      noteReasoningEnd();
      if (state.answer) {
        paintAssistant(true);
        setStatus(payload.error || "Ошибка");
      } else {
        failTurn(payload.error || "Ошибка");
      }
      return true;
    }
    return false;
  }

  function recoverTurn(generation, abort) {
    function current() { return generation === state.generation; }
    function poll(attempt) {
      if (!current() || !state.turnId || !state.documentToken) return Promise.resolve(null);
      return api("/office/ai/turns/" + state.turnId + "/", {
        method: "GET",
        token: state.documentToken
      }).then(function (payload) {
        if (!current()) return null;
        if (payload && payload.ok && applyTurnSnapshot(payload)) {
          if (!state.ready) return null;
          return applyDocumentMacros(state.answer, generation);
        }
        if (attempt >= 8) {
          failTurn("Поток ответа оборвался.");
          noteReasoningEnd();
          return null;
        }
        setStatus("Связь с ответом восстанавливается.");
        return new Promise(function (resolve) {
          window.setTimeout(resolve, 1000);
        }).then(function () {
          if (!current()) return null;
          return fetch("/office/ai/stream/" + state.turnId + "/", {
            method: "GET",
            headers: { Authorization: "Bearer " + state.documentToken },
            credentials: "same-origin",
            signal: abort ? abort.signal : undefined
          }).then(function (response) {
            if (!current() || !response.ok) return poll(attempt + 1);
            return readSse(response, function (event) {
              if (!current()) return;
              if (event.type === "delta") {
                if (state.reasoningStartedAt) noteReasoningEnd();
                state.answer = event.replace ? (event.text || "") : (state.answer + (event.text || ""));
                schedulePaint();
              }
              if (event.type === "reasoning") {
                noteReasoningStart();
                state.reasoning = event.replace ? (event.text || "") : (state.reasoning + (event.text || ""));
                schedulePaint();
              }
              if (event.type === "status") setStatus(event.text || "");
              if (event.type === "error") {
                keepLongerAnswer(event.answer);
                if (event.status && event.status !== "running") applyTurnSnapshot(event);
              }
              if (event.type === "done") applyTurnSnapshot({ status: "done", answer: event.answer || state.answer });
            }).then(function () {
              if (!current()) return null;
              if (state.ready) return applyDocumentMacros(state.answer, generation);
              return poll(attempt + 1);
            });
          }).catch(function () {
            return poll(attempt + 1);
          });
        });
      });
    }
    return poll(0);
  }

  function send() {
    if (state.busy) return;
    var prompt = byId("prompt").value.trim();
    if (!prompt) return;
    if (!state.userToken) {
      setStatus("Войдите в приложение, чтобы открыть консоль.");
      return;
    }
    state.answer = "";
    state.reasoning = "";
    state.reasoningStartedAt = 0;
    state.reasoningEndedAt = 0;
    state.macroNote = "";
    if (state.reasoningTimer) {
      window.clearInterval(state.reasoningTimer);
      state.reasoningTimer = 0;
    }
    state.ready = false;
    var generation = state.generation + 1;
    state.generation = generation;
    abortStream();
    var abort = typeof AbortController === "function" ? new AbortController() : null;
    state.streamAbort = abort;
    function current() { return generation === state.generation; }
    state.turnId = "";
    addUserMessage(prompt);
    state.current = addAssistantMessage();
    byId("prompt").value = "";
    byId("prompt").style.height = "40px";
    closeModelMenu();
    setBusy(true);
    setStatus("Читаю открытый документ.");
    awaitModel().then(function () {
      if (!current()) return null;
      return connectConsole();
    }).then(function () {
      if (!current()) return null;
      if (!state.documentToken) throw new Error("Документ проекта ещё не подключён.");
      return captureContext();
    }).then(function () {
      if (!current()) return null;
      setStatus("Отправляю вопрос в консоль.");
      return api("/office/ai/turns/", {
        token: state.documentToken,
        body: {
          prompt: prompt,
          preset: "",
          selection: state.context.selection || "",
          document_text: state.context.document_text || "",
          headings: state.context.headings || "",
          current_paragraph: state.context.current_paragraph || ""
        }
      }).then(function (payload) {
        if (!current()) {
          if (payload.ok && payload.turn_id) {
            api("/office/ai/turns/" + payload.turn_id + "/cancel/", { token: state.documentToken, body: {} }).catch(function () {});
          }
          return null;
        }
        if (!payload.ok) throw new Error(payload.error || "Запрос не принят.");
        state.turnId = payload.turn_id;
        setConsoleSession(payload.session_id);
        setStatus("Жду ответ модели.");
        return fetch("/office/ai/stream/" + state.turnId + "/", {
          method: "GET",
          headers: { Authorization: "Bearer " + state.documentToken },
          credentials: "same-origin",
          signal: abort ? abort.signal : undefined
        }).then(function (response) {
          if (!current()) return null;
          if (!response.ok) throw new Error("Поток ответа недоступен.");
          return readSse(response, function (event) {
            if (!current()) return;
            if (event.type === "delta") {
              if (state.reasoningStartedAt) noteReasoningEnd();
              state.answer = event.replace ? (event.text || "") : (state.answer + (event.text || ""));
              schedulePaint();
            }
            if (event.type === "reasoning") {
              noteReasoningStart();
              state.reasoning = event.replace ? (event.text || "") : (state.reasoning + (event.text || ""));
              schedulePaint();
            }
            if (event.type === "status") setStatus(event.text || "");
            if (event.type === "error") {
              if (event.answer) state.answer = event.answer;
              if (state.answer) paintAssistant(true);
              else failTurn(event.error || "Ошибка");
              if (event.answer) setStatus(event.error || "Ошибка");
            }
            if (event.type === "done") {
              state.answer = event.answer || state.answer;
              state.ready = !event.status || event.status === "done";
              noteReasoningEnd();
              paintAssistant(true);
              if (!officeMacros(state.answer).length) {
                setStatus(state.ready ? "Готово." : (event.error || "Ошибка"));
              }
            }
          }).then(function () {
            if (!current()) return null;
            if (state.ready) return applyDocumentMacros(state.answer, generation);
            return recoverTurn(generation, abort);
          });
        });
      });
    }).catch(function (err) {
      if (!current() || (err && err.name === "AbortError")) return null;
      if (state.turnId) {
        return recoverTurn(generation, abort).catch(function () {
          failTurn(err.message || "Ошибка");
          return null;
        });
      }
      failTurn(err.message || "Ошибка");
      return null;
    }).then(function () {
      if (!current()) return null;
      if (state.streamAbort === abort) state.streamAbort = null;
      setBusy(false);
      return null;
    });
  }

  window.addEventListener("message", function (event) {
    if (!allowedOrigin(event.origin)) return;
    var data = event.data || {};
    if (data.request_id && state.pending[data.request_id]) {
      var done = state.pending[data.request_id];
      delete state.pending[data.request_id];
      done(data);
    }
    if (data.type === "office-ai-document") {
      connectConsole(data.document_urls || []);
    }
    if (data.type === "office-ai-context") {
      state.context = {
        selection: String(data.selection || ""),
        document_text: String(data.document_text || ""),
        headings: String(data.headings || ""),
        current_paragraph: String(data.current_paragraph || ""),
        paragraphs: Number(data.paragraphs || 0)
      };
    }
  });

  document.addEventListener("DOMContentLoaded", function () {
    var originsNode = document.getElementById("office-ai-origins");
    if (originsNode) {
      try { state.origins = JSON.parse(originsNode.textContent) || []; } catch (err) { state.origins = []; }
    }
    var userNode = document.getElementById("office-ai-user");
    if (userNode) {
      try { state.userToken = JSON.parse(userNode.textContent) || ""; } catch (err) { state.userToken = ""; }
    }
    byId("action").addEventListener("click", function () {
      if (state.busy) stopTurn();
      else send();
    });
    byId("model-btn").addEventListener("click", function () {
      if (state.modelOpen) closeModelMenu();
      else openModelMenu();
    });
    byId("model-search").addEventListener("input", renderModelMenu);
    document.addEventListener("click", function (event) {
      if (!state.modelOpen) return;
      if (byId("composer").contains(event.target)) return;
      closeModelMenu();
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") closeModelMenu();
    });
    byId("prompt").addEventListener("keydown", function (event) {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        send();
      }
    });
    byId("prompt").addEventListener("input", function () {
      var field = byId("prompt");
      field.style.height = "40px";
      field.style.height = Math.min(Math.max(field.scrollHeight, 40), 140) + "px";
      paintAction();
    });
    if (window.parent !== window) byId("console-link").hidden = true;
    paintAction();
    var cached = cachedCatalog();
    if (cached && cached.models && cached.models.length) applyCatalog(cached);
    else paintModelButton();
    connectConsole();
  });
})();
