"use strict";

const fs = require("fs");
const path = require("path");

const PANEL = path.join(__dirname, "static", "projects_app", "office_ai_panel.js");
const SOURCE = fs.readFileSync(PANEL, "utf8");
const MATCH = SOURCE.match(/function awaitModel\(\) \{[\s\S]*?\n  \}/);

if (!MATCH) {
  throw new Error("awaitModel() is missing from office_ai_panel.js");
}

function loadAwaitModel(state) {
  return new Function("state", MATCH[0] + "\nreturn awaitModel;")(state);
}

function withTimer(promise, timeoutMs) {
  return new Promise(function (resolve, reject) {
    const timer = setTimeout(function () {
      reject(new Error("awaitModel did not settle"));
    }, timeoutMs);
    promise.then(function (value) {
      clearTimeout(timer);
      resolve(value);
    }, function (err) {
      clearTimeout(timer);
      reject(err);
    });
  });
}

async function main() {
  const idle = { modelChain: null };
  const started = Date.now();
  await withTimer(loadAwaitModel(idle)(), 200);
  if (Date.now() - started > 200) {
    throw new Error("idle awaitModel was slow");
  }
  process.stdout.write("idle model chain resolves ok\n");

  let release = null;
  const first = new Promise(function (resolve) {
    release = resolve;
  });
  const switching = { modelChain: first };
  let settled = false;
  const waiting = loadAwaitModel(switching)().then(function () {
    settled = true;
  });
  await new Promise(function (resolve) {
    setTimeout(resolve, 30);
  });
  if (settled) {
    throw new Error("awaitModel resolved before the model switch finished");
  }
  release();
  await withTimer(waiting, 200);
  process.stdout.write("pending model chain waits ok\n");

  let releaseFirst = null;
  let releaseSecond = null;
  const earlier = new Promise(function (resolve) {
    releaseFirst = resolve;
  });
  const later = new Promise(function (resolve) {
    releaseSecond = resolve;
  });
  const chained = { modelChain: earlier };
  let chainedSettled = false;
  const chainedWait = loadAwaitModel(chained)().then(function () {
    chainedSettled = true;
  });
  chained.modelChain = later;
  releaseFirst();
  await new Promise(function (resolve) {
    setTimeout(resolve, 30);
  });
  if (chainedSettled) {
    throw new Error("awaitModel ignored the newer model switch");
  }
  releaseSecond();
  await withTimer(chainedWait, 200);
  process.stdout.write("replaced model chain waits ok\n");
}

main().catch(function (err) {
  process.stderr.write(String(err && err.stack ? err.stack : err) + "\n");
  process.exit(1);
});
