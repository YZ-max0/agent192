import { WorkBuddyError } from "./errors.js";

/** Split a growing SSE buffer into complete events; the remainder stays buffered. */
export function splitEvents(buffer) {
  const events = [];
  let rest = buffer;
  let boundary;
  while ((boundary = rest.indexOf("\n\n")) !== -1) {
    events.push(rest.slice(0, boundary));
    rest = rest.slice(boundary + 2);
  }
  return { events, rest };
}

/** Concatenate every data: line of one event into a single payload string. */
export function eventPayload(event) {
  const data = event
    .split(/\r?\n/)
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.slice(5).trim())
    .join("");
  return data === "" ? undefined : data;
}

/** Normalize one upstream chunk into the fields a host may care about. */
export function deltaOf(payload) {
  const choice = payload?.choices?.[0];
  const delta = choice?.delta ?? {};
  const reasoning = delta.reasoning_content ?? delta.reasoning ?? delta.reasoning_text;
  return {
    content: typeof delta.content === "string" ? delta.content : undefined,
    reasoning: typeof reasoning === "string" ? reasoning : undefined,
    toolCalls: Array.isArray(delta.tool_calls) ? delta.tool_calls : undefined,
    finishReason: typeof choice?.finish_reason === "string" ? choice.finish_reason : undefined,
    usage: payload?.usage ?? undefined,
  };
}

/**
 * Rewrite one upstream chunk as an OpenAI chat.completion.chunk.
 * Reasoning keeps the DeepSeek/OpenAI-compatible field name so downstream
 * clients that look for reasoning_content keep working regardless of which of
 * the three upstream field names the model used.
 */
export function toOpenAIChunk(payload, { model, id, created } = {}) {
  const chunk = { ...payload, object: "chat.completion.chunk" };
  if (model) chunk.model = model;
  if (id && !chunk.id) chunk.id = id;
  if (created && !chunk.created) chunk.created = created;

  const choice = Array.isArray(chunk.choices) ? chunk.choices[0] : undefined;
  if (choice?.delta) {
    const delta = choice.delta;
    const reasoning = delta.reasoning_content ?? delta.reasoning ?? delta.reasoning_text;
    if (typeof reasoning === "string" && delta.reasoning_content !== reasoning) delta.reasoning_content = reasoning;
    delete delta.reasoning;
    delete delta.reasoning_text;
  }
  return chunk;
}

/** Accumulator for the bridge from a streamed upstream into one completion object. */
export function createAggregate() {
  return { id: undefined, created: undefined, content: "", reasoning: "", toolCalls: new Map(), finishReason: undefined, usage: undefined };
}

/** Fold one upstream chunk into the accumulator. */
export function accumulate(state, payload) {
  if (typeof payload?.id === "string") state.id = payload.id;
  if (Number.isInteger(payload?.created)) state.created = payload.created;
  if (payload?.usage) state.usage = payload.usage;
  const choice = payload?.choices?.[0];
  if (!choice) return state;
  const delta = choice.delta ?? {};
  if (typeof delta.content === "string") state.content += delta.content;
  const reasoning = delta.reasoning_content ?? delta.reasoning ?? delta.reasoning_text;
  if (typeof reasoning === "string") state.reasoning += reasoning;
  for (const call of Array.isArray(delta.tool_calls) ? delta.tool_calls : []) {
    const index = Number.isInteger(call?.index) ? call.index : state.toolCalls.size;
    const current = state.toolCalls.get(index) ?? { id: undefined, type: "function", function: { name: "", arguments: "" } };
    if (typeof call?.id === "string" && call.id) current.id = call.id;
    if (typeof call?.type === "string" && call.type) current.type = call.type;
    if (typeof call?.function?.name === "string") current.function.name += call.function.name;
    if (typeof call?.function?.arguments === "string") current.function.arguments += call.function.arguments;
    state.toolCalls.set(index, current);
  }
  if (typeof choice.finish_reason === "string") state.finishReason = choice.finish_reason;
  return state;
}

/** Render the accumulator as an OpenAI chat.completion object. */
export function finalizeAggregate(state, { model, id, created } = {}) {
  const toolCalls = [...state.toolCalls.entries()].sort((left, right) => left[0] - right[0]).map(([index, call]) => ({
    id: call.id ?? `call_${index}`,
    type: call.type ?? "function",
    function: { name: call.function.name, arguments: call.function.arguments || "{}" },
  }));
  const message = { role: "assistant", content: state.content === "" && toolCalls.length > 0 ? null : state.content };
  if (state.reasoning) message.reasoning_content = state.reasoning;
  if (toolCalls.length > 0) message.tool_calls = toolCalls;
  return {
    id: state.id ?? id ?? `chatcmpl-${Date.now()}`,
    object: "chat.completion",
    created: state.created ?? created ?? Math.floor(Date.now() / 1000),
    model,
    choices: [{ index: 0, message, finish_reason: state.finishReason ?? (toolCalls.length > 0 ? "tool_calls" : "stop") }],
    ...(state.usage ? { usage: state.usage } : {}),
  };
}

/**
 * Yield parsed upstream SSE payloads until [DONE] or end of body.
 * Malformed frames are counted, not thrown: one keep-alive frame must not kill a run.
 */
export async function* upstreamSSE(body, { signal } = {}) {
  const decoder = new TextDecoder();
  let buffer = "";
  let malformed = 0;
  let seen = 0;

  const parse = (event) => {
    const data = eventPayload(event);
    if (!data) return undefined;
    if (data === "[DONE]") return { done: true };
    try {
      return { done: false, payload: JSON.parse(data) };
    } catch {
      malformed += 1;
      return undefined;
    }
  };

  for await (const chunk of body) {
    if (signal?.aborted) break;
    buffer += decoder.decode(chunk, { stream: true });
    const { events, rest } = splitEvents(buffer);
    buffer = rest;
    for (const event of events) {
      const parsed = parse(event);
      if (!parsed) continue;
      if (parsed.done) {
        yield { done: true, malformed };
        return;
      }
      seen += 1;
      yield { done: false, payload: parsed.payload, malformed };
    }
  }

  buffer += decoder.decode();
  const tail = parse(buffer);
  if (tail && !tail.done) {
    seen += 1;
    yield { done: false, payload: tail.payload, malformed };
  }
  if (seen === 0) {
    throw new WorkBuddyError("WorkBuddy 流式响应未包含任何有效数据", "upstream_incomplete_stream", {
      status: 502,
      type: "upstream_error",
    });
  }
  yield { done: true, malformed, truncated: true };
}
