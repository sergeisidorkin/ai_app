"use strict"

// SiliconFlow's chat endpoint accepts a normal completion, then mishandles the
// tool-using request DSH sends. Two failures show up in the UI as llmMs 0:
// a body past ~24KB never returns, and a streamed call that includes tools
// starts an answer and then never sends finish_reason. This preload runs
// inside the DSH node process, shrinks tool schemas only when the body is
// over the limit, and turns those tool calls into one finished completion
// that is re-emitted as SSE so the OpenAI client still sees a stream.

const BODY_LIMIT = 19000
const SILICONFLOW_HOSTS = new Set(["api.siliconflow.com", "api.siliconflow.cn"])

function encodedSize(value) {
  return Buffer.byteLength(JSON.stringify(value))
}

// Keys whose object values are maps of user-chosen names, not schema keywords.
// bash, subagent and subagent_fork all have a parameter literally named
// description; deleting that key makes required: ["description"] unsatisfiable.
const PROPERTY_MAPS = new Set(["properties", "patternProperties", "dependentSchemas"])

function stripSchemaDescriptions(node, inPropertyMap = false) {
  if (Array.isArray(node)) return node.map((item) => stripSchemaDescriptions(item, false))
  if (!node || typeof node !== "object") return node
  const copy = {}
  for (const [key, value] of Object.entries(node)) {
    if (!inPropertyMap && key === "description") continue
    copy[key] = stripSchemaDescriptions(value, !inPropertyMap && PROPERTY_MAPS.has(key))
  }
  return copy
}

function capToolDescriptions(body, maxChars) {
  for (const tool of body.tools || []) {
    const fn = tool && tool.function
    if (!fn || typeof fn.description !== "string" || fn.description.length <= maxChars) continue
    fn.description = fn.description.slice(0, maxChars)
  }
}

function fitToolPayload(body) {
  if (!Array.isArray(body.tools) || body.tools.length === 0) return
  if (encodedSize(body) <= BODY_LIMIT) return
  for (const tool of body.tools) {
    if (tool && tool.function && tool.function.parameters) {
      tool.function.parameters = stripSchemaDescriptions(tool.function.parameters)
    }
  }
  let cap = 240
  while (encodedSize(body) > BODY_LIMIT && cap >= 0) {
    capToolDescriptions(body, cap)
    if (cap === 0) break
    cap = cap <= 40 ? 0 : Math.floor(cap / 2)
  }
}

function isQwenModel(model) {
  return typeof model === "string" && /qwen/i.test(model)
}

function prepareSiliconFlowBody(text) {
  let body
  try {
    body = JSON.parse(text)
  } catch {
    return { text, synthesize: false, changed: false }
  }
  if (!body || typeof body !== "object" || Array.isArray(body)) {
    return { text, synthesize: false, changed: false }
  }
  const wantsStream = body.stream === true
  const hasTools = Array.isArray(body.tools) && body.tools.length > 0
  if (body.enable_thinking === undefined && isQwenModel(body.model)) {
    body.enable_thinking = false
  }
  if (hasTools) fitToolPayload(body)
  const synthesize = wantsStream && hasTools
  if (synthesize) {
    body.stream = false
    delete body.stream_options
  }
  return { text: JSON.stringify(body), synthesize, changed: true }
}

function isSiliconFlowChat(url) {
  try {
    const parsed = new URL(url)
    return SILICONFLOW_HOSTS.has(parsed.hostname.toLowerCase())
      && parsed.pathname.endsWith("/chat/completions")
  } catch {
    return false
  }
}

function completionToSse(payload) {
  const created = payload.created || Math.floor(Date.now() / 1000)
  const id = payload.id || "chatcmpl-siliconflow"
  const model = payload.model || ""
  const choice = (payload.choices && payload.choices[0]) || {}
  const message = choice.message || {}
  const chunks = []
  const push = (delta, finishReason, usage) => {
    const chunk = {
      id,
      object: "chat.completion.chunk",
      created,
      model,
      choices: [{ index: choice.index || 0, delta, finish_reason: finishReason }],
    }
    if (usage) chunk.usage = usage
    chunks.push(chunk)
  }
  push({ role: message.role || "assistant" }, null)
  if (typeof message.reasoning_content === "string" && message.reasoning_content) {
    push({ reasoning_content: message.reasoning_content }, null)
  }
  if (typeof message.content === "string" && message.content) {
    push({ content: message.content }, null)
  }
  if (Array.isArray(message.tool_calls)) {
    message.tool_calls.forEach((call, index) => {
      const fn = (call && call.function) || {}
      push({
        tool_calls: [{
          index: typeof call.index === "number" ? call.index : index,
          id: call.id || "",
          type: call.type || "function",
          function: {
            name: fn.name || "",
            arguments: fn.arguments || "",
          },
        }],
      }, null)
    })
  }
  push({}, choice.finish_reason || "stop", payload.usage)
  return chunks.map((chunk) => `data: ${JSON.stringify(chunk)}\n\n`).join("") + "data: [DONE]\n\n"
}

function requestUrl(input) {
  if (typeof input === "string") return input
  if (input instanceof URL) return input.href
  if (input && typeof input.url === "string") return input.url
  return ""
}

async function readBody(body) {
  if (body == null) return null
  if (typeof body === "string") return body
  if (Buffer.isBuffer(body)) return body.toString("utf8")
  if (body instanceof Uint8Array) return Buffer.from(body).toString("utf8")
  if (typeof body.text === "function") return body.text()
  return null
}

function install(fetchImpl) {
  const base = fetchImpl || globalThis.fetch
  if (typeof base !== "function" || base.__siliconflowWrapped) return base
  const wrapped = async function siliconflowFetch(input, init) {
    const url = requestUrl(input)
    const requestInit = init || {}
    if (!isSiliconFlowChat(url)) return base(input, init)
    const method = String(requestInit.method || (input && input.method) || "GET").toUpperCase()
    if (method !== "POST") return base(input, init)
    let raw = null
    if (requestInit.body != null) raw = await readBody(requestInit.body)
    else if (typeof Request !== "undefined" && input instanceof Request) raw = await input.clone().text()
    if (typeof raw !== "string") return base(input, init)
    const prepared = prepareSiliconFlowBody(raw)
    if (!prepared.changed) return base(input, init)
    const headers = new Headers(requestInit.headers || (input instanceof Request ? input.headers : undefined))
    headers.delete("content-length")
    const nextInit = {
      ...requestInit,
      method: "POST",
      headers,
      body: prepared.text,
    }
    if (input instanceof Request && input.signal && !nextInit.signal) nextInit.signal = input.signal
    const response = await base(url, nextInit)
    if (!prepared.synthesize) return response
    const responseText = await response.text()
    if (!response.ok) {
      return new Response(responseText, {
        status: response.status,
        statusText: response.statusText,
        headers: { "content-type": response.headers.get("content-type") || "application/json" },
      })
    }
    let payload
    try {
      payload = JSON.parse(responseText)
    } catch {
      return new Response(responseText, {
        status: 502,
        headers: { "content-type": "application/json" },
      })
    }
    if (payload && payload.error) {
      return new Response(responseText, {
        status: 400,
        headers: { "content-type": "application/json" },
      })
    }
    return new Response(completionToSse(payload), {
      status: 200,
      headers: {
        "content-type": "text/event-stream; charset=utf-8",
        "cache-control": "no-cache",
      },
    })
  }
  wrapped.__siliconflowWrapped = true
  return wrapped
}

function selfTest() {
  const assert = require("assert")
  const small = prepareSiliconFlowBody(JSON.stringify({
    model: "Qwen/Qwen3.6-27B",
    stream: true,
    messages: [{ role: "user", content: "ping" }],
  }))
  const smallBody = JSON.parse(small.text)
  assert.strictEqual(smallBody.enable_thinking, false)
  assert.strictEqual(smallBody.stream, true)
  assert.strictEqual(small.synthesize, false)

  const glm = JSON.parse(prepareSiliconFlowBody(JSON.stringify({
    model: "zai-org/GLM-5.3",
    stream: true,
    messages: [{ role: "user", content: "ping" }],
  })).text)
  assert.strictEqual(glm.enable_thinking, undefined)
  assert.strictEqual(glm.stream, true)

  const kept = JSON.parse(prepareSiliconFlowBody(JSON.stringify({
    model: "Qwen/Qwen3.6-27B",
    stream: true,
    enable_thinking: true,
    messages: [{ role: "user", content: "ping" }],
  })).text)
  assert.strictEqual(kept.enable_thinking, true)

  const tools = []
  for (let i = 0; i < 27; i += 1) {
    tools.push({
      type: "function",
      function: {
        name: `tool_${i}`,
        description: "word ".repeat(400),
        parameters: {
          type: "object",
          description: "schema annotation",
          properties: {
            command: { type: "string", description: "do the thing ".repeat(80) },
            description: { type: "string", description: "field annotation" },
          },
          required: ["command", "description"],
          additionalProperties: false,
        },
      },
    })
  }
  const fat = {
    model: "Qwen/Qwen3.6-27B",
    stream: true,
    stream_options: { include_usage: true },
    messages: [{ role: "user", content: "ping" }],
    tools,
  }
  assert.ok(encodedSize(fat) > BODY_LIMIT)
  const fitted = prepareSiliconFlowBody(JSON.stringify(fat))
  const fittedBody = JSON.parse(fitted.text)
  assert.ok(encodedSize(fittedBody) <= BODY_LIMIT)
  assert.strictEqual(fitted.synthesize, true)
  assert.strictEqual(fittedBody.stream, false)
  assert.strictEqual(fittedBody.stream_options, undefined)
  assert.strictEqual(fittedBody.enable_thinking, false)
  assert.strictEqual(fittedBody.tools.length, 27)
  assert.strictEqual(fittedBody.tools[3].function.name, "tool_3")
  const fittedParams = fittedBody.tools[0].function.parameters
  assert.strictEqual(fittedParams.description, undefined)
  assert.strictEqual(fittedParams.additionalProperties, false)
  assert.deepStrictEqual(fittedParams.required, ["command", "description"])
  assert.strictEqual(fittedParams.properties.command.type, "string")
  assert.strictEqual(fittedParams.properties.command.description, undefined)
  assert.strictEqual(fittedParams.properties.description.type, "string")
  assert.strictEqual(fittedParams.properties.description.description, undefined)

  const sse = completionToSse({
    id: "chatcmpl-test",
    model: "Qwen/Qwen3.6-27B",
    choices: [{
      index: 0,
      finish_reason: "tool_calls",
      message: {
        role: "assistant",
        content: "",
        reasoning_content: "think",
        tool_calls: [{
          id: "call_1",
          type: "function",
          function: { name: "bash", arguments: "{\"command\":\"pwd\"}" },
        }],
      },
    }],
    usage: { prompt_tokens: 3, completion_tokens: 2, total_tokens: 5 },
  })
  assert.ok(sse.includes("\"reasoning_content\":\"think\""))
  assert.ok(sse.includes("\"name\":\"bash\""))
  assert.ok(sse.includes("\"finish_reason\":\"tool_calls\""))
  assert.ok(sse.includes("\"prompt_tokens\":3"))
  assert.ok(sse.endsWith("data: [DONE]\n\n"))
  assert.strictEqual(isSiliconFlowChat("https://api.siliconflow.com/v1/chat/completions"), true)
  assert.strictEqual(isSiliconFlowChat("https://api.siliconflow.com/v1/models"), false)
  assert.strictEqual(isSiliconFlowChat("https://api.example.com/v1/chat/completions"), false)
}

if (process.execArgv.some((arg) => String(arg).includes("siliconflow-fetch-preload"))) {
  globalThis.fetch = install(globalThis.fetch)
}

if (require.main === module && process.argv.includes("--self-test")) {
  selfTest()
}

module.exports = {
  BODY_LIMIT,
  completionToSse,
  install,
  isSiliconFlowChat,
  prepareSiliconFlowBody,
}
