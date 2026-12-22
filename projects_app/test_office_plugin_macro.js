"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const PANEL = path.join(__dirname, "..", "onlyoffice", "ai-panel", "scripts", "panel.js");
const SOURCE = fs.readFileSync(PANEL, "utf8");
const ORIGIN = "https://imcmontanai.ru";

function makeDocument() {
  const paragraphs = [];
  const doc = {
    paragraphs: paragraphs,
    Push(item) {
      paragraphs.push(item);
    },
    IsTrackRevisions() {
      return false;
    },
    SetTrackRevisions() {},
    SetAssistantTrackRevisions() {},
    GetAllParagraphs() {
      return paragraphs;
    },
    GetElementsCount() {
      return paragraphs.length;
    }
  };
  return doc;
}

function runInDocumentServer10(fn, api) {
  const serialized = "var Asc = {}; Asc.scope = {}; var scope = Asc.scope; (" + fn.toString() + ")();";
  if (/\bimport\s+/.test(serialized) || /\bimport\s*\(/.test(serialized)) {
    throw new Error("Security: static import is not allowed");
  }
  const realEval = global.eval;
  let remaining = 1;
  const emptyEval = function () {};
  Object.defineProperty(global, "eval", {
    configurable: true,
    get: function () {
      if (remaining > 0) {
        remaining -= 1;
        return realEval;
      }
      return emptyEval;
    },
    set: function () {}
  });
  try {
    const runner = new Function(
      "Api",
      "command",
      '"use strict"; return eval("\\"use strict\\";\\r\\n" + command);'
    );
    return runner(api, serialized);
  } finally {
    Object.defineProperty(global, "eval", {
      configurable: true,
      writable: true,
      value: realEval
    });
  }
}

function loadPlugin() {
  const replies = [];
  const commands = [];
  const doc = makeDocument();
  const api = {
    GetDocument() {
      return doc;
    },
    CreateParagraph() {
      return {
        text: "",
        AddText(value) {
          this.text += String(value || "");
        },
        GetText() {
          return this.text;
        }
      };
    },
    asc_GetLocalTrackRevisions() {
      return false;
    },
    asc_SetLocalTrackRevisions() {}
  };
  const iframeWindow = {
    postMessage(payload, origin) {
      replies.push({ payload: payload, origin: origin });
    }
  };
  const frame = {
    contentWindow: iframeWindow,
    addEventListener() {},
    src: ""
  };
  const document = {
    readyState: "complete",
    referrer: "",
    getElementById(id) {
      return id === "panel" ? frame : null;
    },
    addEventListener() {},
    querySelectorAll() {
      return [];
    }
  };
  const sandbox = {
    console: console,
    setTimeout: setTimeout,
    clearTimeout: clearTimeout,
    document: document,
    location: { hostname: "office.imcmontanai.ru", href: "https://office.imcmontanai.ru/plugin" },
    addEventListener(type, handler) {
      if (type === "message") sandbox._onMessage = handler;
    },
    Asc: {
      scope: {},
      plugin: {
        info: {},
        executeMethod(name, args, callback) {
          callback("");
        },
        callCommand(fn, close, recalc, callback) {
          commands.push({ recalc: recalc === true, close: close === true });
          try {
            callback(runInDocumentServer10(fn, api));
          } catch (err) {
            callback({ onlyoffice_id_error_message: String(err && err.message ? err.message : err) });
          }
        }
      }
    }
  };
  sandbox.window = sandbox;
  sandbox.parent = sandbox;
  sandbox.Api = api;
  vm.createContext(sandbox);
  vm.runInContext(SOURCE, sandbox);
  return { sandbox: sandbox, replies: replies, commands: commands, doc: doc };
}

function sendMacro(plugin, requestId, code) {
  plugin.sandbox._onMessage({
    origin: ORIGIN,
    data: { type: "apply-macro", request_id: requestId, code: code, author: "IMC Montan AI" }
  });
}

function waitForReply(plugin, requestId, timeoutMs) {
  const started = Date.now();
  return new Promise(function (resolve, reject) {
    (function tick() {
      const hit = plugin.replies.find(function (item) {
        return item.payload && item.payload.type === "office-ai-macro" && item.payload.request_id === requestId;
      });
      if (hit) {
        resolve(hit);
        return;
      }
      if (Date.now() - started > timeoutMs) {
        reject(new Error("macro reply timed out"));
        return;
      }
      setTimeout(tick, 20);
    })();
  });
}

async function runCase(name, code, check) {
  const plugin = loadPlugin();
  sendMacro(plugin, name, code);
  const reply = await waitForReply(plugin, name, 1000);
  check(plugin, reply);
  process.stdout.write(name + " ok\n");
}

async function main() {
  await runCase(
    "inserts paragraph",
    'var oDoc = Api.GetDocument();\nvar oPar = Api.CreateParagraph();\noPar.AddText("Привет");\noDoc.Push(oPar);',
    function (plugin, reply) {
      if (reply.origin !== ORIGIN) throw new Error("reply origin");
      if (!reply.payload.ok) throw new Error("insert failed: " + reply.payload.error);
      if (plugin.commands.length !== 1 || plugin.commands[0].recalc !== true) {
        throw new Error("macro must recalculate");
      }
      if (plugin.doc.paragraphs.length !== 1 || plugin.doc.paragraphs[0].GetText() !== "Привет") {
        throw new Error("paragraph missing");
      }
    }
  );

  await runCase(
    "defines missing oDoc",
    'var oPar = Api.CreateParagraph();\noPar.AddText("Горное дело");\noDoc.Push(oPar);',
    function (plugin, reply) {
      if (!reply.payload.ok) throw new Error("missing oDoc failed: " + reply.payload.error);
      if (plugin.doc.paragraphs.length !== 1 || plugin.doc.paragraphs[0].GetText() !== "Горное дело") {
        throw new Error("paragraph missing after omitted GetDocument");
      }
    }
  );

  await runCase(
    "returns final expression",
    'var oDoc = Api.GetDocument();\nvar oPar = Api.CreateParagraph();\noPar.AddText("Привет");\noDoc.Push(oPar);\n"Inserted " + oDoc.GetElementsCount();',
    function (plugin, reply) {
      if (!reply.payload.ok) throw new Error("result macro failed: " + reply.payload.error);
      if (reply.payload.result !== "Inserted 1") {
        throw new Error("final expression " + reply.payload.result);
      }
      if (plugin.doc.paragraphs.length !== 1) throw new Error("paragraph missing after result");
    }
  );

  await runCase(
    "reports macro error",
    'throw new Error("boom");',
    function (plugin, reply) {
      if (reply.payload.ok) throw new Error("throwing macro reported success");
      if (String(reply.payload.error || "").indexOf("boom") < 0) {
        throw new Error("error text " + reply.payload.error);
      }
      if (plugin.doc.paragraphs.length !== 0) throw new Error("throwing macro changed the document");
    }
  );
}

main().catch(function (err) {
  process.stderr.write(String(err && err.stack ? err.stack : err) + "\n");
  process.exit(1);
});
