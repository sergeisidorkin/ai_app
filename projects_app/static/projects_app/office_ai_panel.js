(function () {
  var state = {
    userToken: "",
    documentToken: "",
    turnId: "",
    context: { selection: "", document_text: "", paragraphs: 0 },
    origins: []
  };

  function byId(id) { return document.getElementById(id); }
  function setStatus(text) { byId("status").textContent = text || ""; }

  function allowedOrigin(origin) {
    if (!origin) return false;
    if (origin === window.location.origin) return true;
    return state.origins.indexOf(origin) !== -1;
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

  function requestContext() {
    if (window.parent && window.parent !== window) {
      window.parent.postMessage({ type: "office-ai-capture-context" }, "*");
    }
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

  function send(preset) {
    if (!state.documentToken) {
      setStatus("Сначала подключите документ.");
      return;
    }
    requestContext();
    var prompt = byId("prompt").value;
    api("/office/ai/turns/", {
      token: state.documentToken,
      body: {
        prompt: prompt,
        preset: preset || "",
        selection: state.context.selection || "",
        document_text: state.context.document_text || ""
      }
    }).then(function (payload) {
      if (!payload.ok) throw new Error(payload.error || "Запрос не принят.");
      state.turnId = payload.turn_id;
      addMessage(prompt || preset || "Запрос", "user");
      var answer = addMessage("");
      setStatus("Контекст открытого документа обновлён (" + (state.context.paragraphs || 0) + " абзацев + выделение).");
      return fetch("/office/ai/stream/" + state.turnId + "/", {
        method: "GET",
        headers: { Authorization: "Bearer " + state.documentToken },
        credentials: "same-origin"
      }).then(function (response) {
        if (!response.ok) throw new Error("Поток ответа недоступен.");
        return readSse(response, function (event) {
          if (event.type === "delta") answer.textContent += event.text || "";
          if (event.type === "status") setStatus(event.text || "");
          if (event.type === "error") setStatus(event.error || "Ошибка");
          if (event.type === "done") setStatus("Готово.");
        });
      });
    }).catch(function (err) {
      setStatus(err.message || "Ошибка");
    });
  }

  window.addEventListener("message", function (event) {
    if (!allowedOrigin(event.origin)) return;
    var data = event.data || {};
    if (data.type === "office-dsh-user" && data.token) {
      state.userToken = data.token;
      setStatus("Панель подключена.");
    }
    if (data.type === "office-ai-document") {
      if (data.token) state.userToken = data.token;
      resolveDocument(data.document_urls || []).catch(function (err) {
        setStatus(err.message || "Ошибка");
      });
    }
    if (data.type === "office-ai-context") {
      state.context = {
        selection: String(data.selection || ""),
        document_text: String(data.document_text || ""),
        paragraphs: Number(data.paragraphs || 0)
      };
      setStatus("Контекст открытого документа обновлён (" + state.context.paragraphs + " абзацев + выделение).");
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
    Array.prototype.forEach.call(document.querySelectorAll("[data-preset]"), function (button) {
      button.addEventListener("click", function () { send(button.getAttribute("data-preset")); });
    });
    requestContext();
  });
})();
