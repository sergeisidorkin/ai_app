"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const PANEL = path.join(__dirname, "..", "onlyoffice", "ai-panel", "scripts", "panel.js");
const SOURCE = fs.readFileSync(PANEL, "utf8");
const ORIGIN = "https://imcmontanai.ru";

function loadPlugin(options) {
  const replies = [];
  const methods = [];
  const commands = [];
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
      plugin: {
        info: {},
        executeMethod(name, args, callback) {
          methods.push(name);
          if (options.throwOnExecute) throw new Error("execute boom");
          if (options.hangExecute) return;
          if (name === "ConvertDocument") {
            throw new Error("ConvertDocument must not run");
          }
          if (name === "GetSelectedText") callback("selected");
          else callback("");
        },
        callCommand(fn, close, recalc, callback) {
          commands.push({ recalc: recalc });
          if (options.throwOnCommand) throw new Error("command boom");
          if (options.hangCommand) return;
          callback("first paragraph\nsecond paragraph");
        }
      }
    }
  };
  sandbox.window = sandbox;
  sandbox.parent = sandbox;
  sandbox.Api = {};
  vm.createContext(sandbox);
  vm.runInContext(SOURCE, sandbox);
  return { sandbox: sandbox, replies: replies, methods: methods, commands: commands };
}

function sendCapture(plugin) {
  plugin.sandbox._onMessage({
    origin: ORIGIN,
    data: { type: "capture-context", request_id: "cap-1" }
  });
}

function waitForReply(plugin, timeoutMs) {
  const started = Date.now();
  return new Promise(function (resolve, reject) {
    (function tick() {
      const hit = plugin.replies.find(function (item) {
        return item.payload && item.payload.type === "office-ai-context" && item.payload.request_id === "cap-1";
      });
      if (hit) {
        resolve(hit);
        return;
      }
      if (Date.now() - started > timeoutMs) {
        reject(new Error("capture reply timed out"));
        return;
      }
      setTimeout(tick, 20);
    })();
  });
}

async function runCase(name, options, check) {
  const plugin = loadPlugin(options || {});
  sendCapture(plugin);
  const reply = await waitForReply(plugin, options && options.waitMs ? options.waitMs : 1000);
  check(plugin, reply);
  if (plugin.methods.indexOf("ConvertDocument") >= 0) {
    throw new Error(name + ": ConvertDocument was called");
  }
  process.stdout.write(name + " ok\n");
}

async function main() {
  await runCase("reads paragraphs", {}, function (plugin, reply) {
    if (reply.origin !== ORIGIN) throw new Error("reply origin");
    if (reply.payload.selection !== "selected") throw new Error("selection");
    if (reply.payload.document_text !== "first paragraph\nsecond paragraph") {
      throw new Error("document_text " + reply.payload.document_text);
    }
    if (reply.payload.paragraphs !== 2) throw new Error("paragraphs");
    if (plugin.commands.length !== 1) throw new Error("expected one read command");
    if (plugin.commands[0].recalc !== false) throw new Error("capture must not recalculate");
  });

  await runCase("execute throw still replies", { throwOnExecute: true }, function (plugin, reply) {
    if (reply.payload.document_text !== "first paragraph\nsecond paragraph") {
      throw new Error("fallback text after execute throw");
    }
  });

  await runCase("command throw still replies", { throwOnCommand: true }, function (plugin, reply) {
    if (reply.payload.selection !== "selected") throw new Error("selection after command throw");
    if (reply.payload.document_text !== "") throw new Error("empty text after command throw");
  });

  await runCase("hung execute still replies", { hangExecute: true, waitMs: 9000 }, function (plugin, reply) {
    if (reply.payload.type !== "office-ai-context") throw new Error("hung execute reply");
  });

  await runCase("hung command still replies", { hangCommand: true, waitMs: 4000 }, function (plugin, reply) {
    if (reply.payload.selection !== "selected") throw new Error("selection after hung command");
    if (reply.payload.document_text !== "") throw new Error("hung command text");
  });
}

main().catch(function (err) {
  process.stderr.write(String(err && err.stack ? err.stack : err) + "\n");
  process.exit(1);
});
