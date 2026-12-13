(function () {
  // Локальный Document Server на 127.0.0.1 ходит в локальное приложение.
  // Боевой редактор остаётся на сайте.
  var BRIDGE = (window.location.hostname === "127.0.0.1" || window.location.hostname === "localhost")
    ? "http://127.0.0.1:8000"
    : "https://imcmontanai.ru";
  var state = { userToken: "", documentToken: "", turnId: "", answer: "", timer: 0 };

  function byId(id) { return document.getElementById(id); }

  function setStatus(text) { byId("status").textContent = text || ""; }

  function documentUrls() {
    var info = (window.Asc && window.Asc.plugin && window.Asc.plugin.info) || {};
    var urls = [];
    ["url", "documentUrl", "directUrl", "fileUrl", "documentCallbackUrl"].forEach(function (key) {
      if (info[key]) urls.push(String(info[key]));
    });
    if (document.referrer) urls.push(document.referrer);
    return urls;
  }

  function api(path, options) {
    var headers = { "Content-Type": "application/json" };
    if (options.token) headers.Authorization = "Bearer " + options.token;
    return fetch(BRIDGE + path, {
      method: options.method || "POST",
      headers: headers,
      credentials: "omit",
      body: options.body ? JSON.stringify(options.body) : undefined
    }).then(function (response) {
      return response.json().then(function (payload) {
        payload.httpStatus = response.status;
        return payload;
      });
    });
  }

  function connect() {
    var origin = window.location.origin;
    // Без размеров это обычная вкладка: у всплывающего окна браузер прячет кнопку закрытия.
    var popup = window.open(
      BRIDGE + "/office/dsh/bootstrap/?origin=" + encodeURIComponent(origin),
      "office-dsh-connect"
    );
    if (!popup) setStatus("Браузер заблокировал окно входа.");
  }

  window.addEventListener("message", function (event) {
    if (event.origin !== BRIDGE) return;
    var data = event.data || {};
    if (data.type !== "office-dsh-user" || !data.token) return;
    state.userToken = data.token;
    setStatus("Вход выполнен. Можно отправлять вопрос.");
  });

  function resolveDocument() {
    return api("/office/dsh/resolve/", {
      token: state.userToken,
      body: { document_urls: documentUrls() }
    }).then(function (payload) {
      if (!payload.ok) throw new Error(payload.error || "Документ не привязан к пространству.");
      state.documentToken = payload.document_token;
      return payload;
    });
  }

  function selectedText() {
    return new Promise(function (resolve) {
      if (!window.Asc || !window.Asc.plugin || !window.Asc.plugin.executeMethod) {
        resolve("");
        return;
      }
      window.Asc.plugin.executeMethod(
        "GetSelectedText",
        [{ Numbering: false, Math: false, TableCellSeparator: "\n", ParaSeparator: "\n", TabSymbol: "\t" }],
        function (text) { resolve(text || ""); }
      );
    });
  }

  function poll() {
    if (!state.turnId) return;
    api("/office/dsh/turns/" + state.turnId + "/", { method: "GET", token: state.documentToken })
      .then(function (payload) {
        if (!payload.ok) {
          stopPoll();
          setBusy(false);
          setStatus(payload.error || "Ошибка запроса.");
          return;
        }
        state.answer = payload.answer || "";
        if (payload.status === "running") {
          setStatus(state.answer || "Идёт поиск по файлам пространства…");
          return;
        }
        stopPoll();
        byId("cancel").disabled = true;
        setBusy(false);
        var ready = payload.status === "done" && state.answer;
        byId("replace").disabled = !ready;
        byId("insert").disabled = !ready;
        if (payload.status === "error") setStatus(payload.error || "Ошибка сессии.");
        else if (payload.status === "cancelled") setStatus("Запрос отменён.\n" + state.answer);
        else setStatus(state.answer);
      })
      .catch(function (error) {
        stopPoll();
        setBusy(false);
        setStatus(error.message || "Нет ответа от приложения.");
      });
  }

  function stopPoll() {
    if (state.timer) window.clearInterval(state.timer);
    state.timer = 0;
  }

  function setBusy(busy) {
    ["send", "shorten", "summarize", "translate"].forEach(function (id) {
      byId(id).disabled = busy;
    });
  }

  function send(preset) {
    if (!state.userToken) {
      setStatus("Сначала нажмите «Подключить» и войдите как сотрудник.");
      return;
    }
    setBusy(true);
    selectedText().then(function (selection) {
      return resolveDocument().then(function () {
        return api("/office/dsh/turns/", {
          token: state.documentToken,
          body: { prompt: byId("prompt").value, selection: selection, preset: preset || "" }
        });
      });
    }).then(function (payload) {
      if (!payload.ok) {
        setBusy(false);
        setStatus(payload.error || "Запрос не принят.");
        return;
      }
      state.turnId = payload.turn_id;
      state.answer = "";
      byId("cancel").disabled = false;
      byId("replace").disabled = true;
      byId("insert").disabled = true;
      setStatus("Запрос отправлен.");
      stopPoll();
      state.timer = window.setInterval(poll, 2000);
      poll();
    }).catch(function (error) {
      setBusy(false);
      setStatus(error.message || "Запрос не отправлен.");
    });
  }

  function cancel() {
    if (!state.turnId) return;
    api("/office/dsh/turns/" + state.turnId + "/cancel/", { token: state.documentToken })
      .then(function (payload) {
        stopPoll();
        byId("cancel").disabled = true;
        setStatus((payload && payload.error) || "Запрос отменён.");
      });
  }

  function writeAnswer(below) {
    var text = state.answer || "";
    if (!text || !window.Asc || !window.Asc.plugin) return;
    if (!below) {
      window.Asc.plugin.executeMethod("PasteText", [text]);
      return;
    }
    window.Asc.scope.dshInsert = text;
    window.Asc.plugin.callCommand(function () {
      var doc = Api.GetDocument();
      var range = doc.GetRangeBySelect();
      if (range && range.MoveCursorToPosEnd) range.MoveCursorToPosEnd();
      var paragraph = Api.CreateParagraph();
      paragraph.AddText(Asc.scope.dshInsert);
      doc.InsertContent([paragraph]);
    }, false);
  }

  byId("connect").addEventListener("click", connect);
  byId("send").addEventListener("click", function () { send(""); });
  byId("shorten").addEventListener("click", function () { send("shorten"); });
  byId("summarize").addEventListener("click", function () { send("summarize"); });
  byId("translate").addEventListener("click", function () { send("translate"); });
  byId("cancel").addEventListener("click", cancel);
  byId("replace").addEventListener("click", function () { writeAnswer(false); });
  byId("insert").addEventListener("click", function () { writeAnswer(true); });

  window.Asc = window.Asc || {};
  window.Asc.plugin = window.Asc.plugin || {};
  window.Asc.plugin.init = function () {};
  window.Asc.plugin.button = function () {};
})();
