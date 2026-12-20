(function () {
  var state = {
    userToken: "",
    documentToken: "",
    turnId: "",
    answer: "",
    context: { selection: "", document_text: "", headings: "", current_paragraph: "", paragraphs: 0 },
    origins: [],
    pending: {},
    heartbeatTimer: 0,
    ready: false
  };

  function byId(id) { return document.getElementById(id); }
  function setStatus(text) { byId("status").textContent = text || ""; }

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

  function askParent(command, extra) {
    return new Promise(function (resolve) {
      var requestId = String(Date.now()) + "-" + Math.random().toString(16).slice(2);
      var timer = window.setTimeout(function () {
        delete state.pending[requestId];
        resolve(null);
      }, 4000);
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
    return fetch(path, {
      method: options.method || "POST",
      headers: headers,
      credentials: "same-origin",
      body: options.body ? JSON.stringify(options.body) : undefined
    }).then(function (response) {
      return response.json().then(function (payload) {
        payload.httpStatus = response.status;
        return payload;
      });
    });
  }

  function addMessage(text, kind) {
    var node = document.createElement("div");
    node.className = "msg" + (kind ? " " + kind : "");
    node.textContent = text || "";
    byId("log").appendChild(node);
    byId("log").scrollTop = byId("log").scrollHeight;
    return node;
  }

  function connect() {
    var popup = window.open(
      "/office/ai/bootstrap/?origin=" + encodeURIComponent(window.location.origin),
      "office-ai-connect"
    );
    if (!popup) setStatus("Браузер заблокировал окно входа.");
  }

  function resolveDocument(urls) {
    return api("/office/ai/resolve/", {
      token: state.userToken,
      body: { document_urls: urls || [] }
    }).then(function (payload) {
      if (!payload.ok) throw new Error(payload.error || "Документ не распознан.");
      state.documentToken = payload.document_token;
      startHeartbeat();
      setStatus("Документ проекта подключён.");
      return payload;
    });
  }

  function readSse(response, onEvent) {
    var reader = response.body.getReader();
    var decoder = new TextDecoder();
    var buffer = "";
    function pump() {
      return reader.read().then(function (result) {
        if (result.done) return;
        buffer += decoder.decode(result.value, { stream: true });
        var parts = buffer.split("\n\n");
        buffer = parts.pop();
        parts.forEach(function (block) {
          block.split("\n").forEach(function (line) {
            if (line.indexOf("data:") !== 0) return;
            try { onEvent(JSON.parse(line.slice(5).trim())); } catch (err) {}
          });
        });
        return pump();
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
      setStatus("Контекст открытого документа обновлён (" + state.context.paragraphs + " абзацев + выделение).");
      return state.context;
    });
  }

  function send(preset) {
    if (!state.userToken) {
      setStatus("Сначала нажмите «Подключить» и войдите как сотрудник.");
      return;
    }
    var start = state.documentToken
      ? Promise.resolve()
      : askParent("get-document-urls").then(function (payload) {
          return resolveDocument((payload && payload.document_urls) || []);
        });
    start.then(captureContext).then(function () {
      var prompt = byId("prompt").value;
      return api("/office/ai/turns/", {
        token: state.documentToken,
        body: {
          prompt: prompt,
          preset: preset || "",
          selection: state.context.selection || "",
          document_text: state.context.document_text || "",
          headings: state.context.headings || "",
          current_paragraph: state.context.current_paragraph || ""
        }
      }).then(function (payload) {
        if (!payload.ok) throw new Error(payload.error || "Запрос не принят.");
        state.turnId = payload.turn_id;
        state.answer = "";
        state.ready = false;
        addMessage(prompt || preset || "Запрос", "user");
        var answer = addMessage("");
        return fetch("/office/ai/stream/" + state.turnId + "/", {
          method: "GET",
          headers: { Authorization: "Bearer " + state.documentToken },
          credentials: "same-origin"
        }).then(function (response) {
          if (!response.ok) throw new Error("Поток ответа недоступен.");
          return readSse(response, function (event) {
            if (event.type === "delta") {
              state.answer += event.text || "";
              answer.textContent = state.answer;
            }
            if (event.type === "status") setStatus(event.text || "");
            if (event.type === "error") {
              state.ready = false;
              if (event.answer) {
                state.answer = event.answer;
                answer.textContent = state.answer;
              }
              setStatus(event.error || "Ошибка");
            }
            if (event.type === "done") {
              state.answer = event.answer || state.answer;
              answer.textContent = state.answer;
              state.ready = !event.status || event.status === "done";
              setStatus(state.ready ? "Готово." : (event.error || "Ошибка"));
            }
          });
        });
      });
    }).catch(function (err) {
      setStatus(err.message || "Ошибка");
    });
  }

  function apply(mode) {
    if (!state.ready || !state.answer) {
      setStatus("Сначала дождитесь успешного ответа.");
      return;
    }
    askParent("apply-edit", {
      text: state.answer,
      mode: mode,
      selection: state.context.selection || ""
    }).then(function () {
      setStatus(mode === "review" ? "Правка вставлена в режиме рецензирования." : "Правка вставлена в документ.");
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
    if (data.type === "office-dsh-user" && data.token) {
      state.userToken = data.token;
      setStatus("Панель подключена.");
    }
    if (data.type === "office-ai-document") {
      if (data.token) state.userToken = data.token;
      if (state.userToken) {
        resolveDocument(data.document_urls || []).catch(function (err) {
          setStatus(err.message || "Ошибка");
        });
      }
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
    byId("connect").addEventListener("click", connect);
    byId("send").addEventListener("click", function () { send(""); });
    byId("cancel").addEventListener("click", function () {
      if (!state.turnId || !state.documentToken) return;
      api("/office/ai/turns/" + state.turnId + "/cancel/", { token: state.documentToken });
    });
    byId("review").addEventListener("click", function () { apply("review"); });
    byId("replace").addEventListener("click", function () { apply("replace"); });
    byId("insert").addEventListener("click", function () { apply("insert"); });
    Array.prototype.forEach.call(document.querySelectorAll("[data-preset]"), function (button) {
      button.addEventListener("click", function () { send(button.getAttribute("data-preset")); });
    });
    askParent("get-document-urls");
  });
})();
