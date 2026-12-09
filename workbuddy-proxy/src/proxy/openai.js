import { WorkBuddyError } from "../core/errors.js";
import { isOpenAIDialect } from "../core/thinking.js";

/** Public description of one model for GET /v1/models. */
export function toOpenAIModel(model) {
  const levels = Object.entries(model.thinkingLevelMap ?? {})
    .filter(([, value]) => typeof value === "string")
    .map(([level]) => level);
  return {
    id: model.id,
    object: "model",
    created: 0,
    owned_by: "workbuddy",
    workbuddy: {
      context_window: model.contextWindow,
      max_tokens: model.maxTokens,
      supports_vision: model.supportsImages,
      thinking: model.reasoning
        ? {
            levels,
            default: model.defaultReasoningEffort ?? null,
            format: isOpenAIDialect(model.thinkingFormat) ? "openai" : String(model.thinkingFormat),
            required: model.onlyReasoning === true,
          }
        : null,
    },
  };
}

function contentParts(message) {
  if (Array.isArray(message?.content)) return message.content;
  if (Array.isArray(message?.content?.parts)) return message.content.parts;
  return [];
}

function hasImagePart(message) {
  return contentParts(message).some((part) => part && (part.type === "image_url" || part.type === "image" || part.image_url));
}

export function requestHasImages(body) {
  if (!Array.isArray(body?.messages)) return false;
  return body.messages.some(hasImagePart);
}

/** Reject an image request up front instead of letting upstream drop it silently. */
export function assertVisionSupport(model, body) {
  if (requestHasImages(body) && !model.supportsImages) {
    throw new WorkBuddyError(`模型 ${model.id} 不支持图片输入`, "vision_unsupported", { status: 400, type: "invalid_request_error" });
  }
}

/** max_tokens wins over max_completion_tokens; upstream only accepts max_tokens. */
export function requestedMaxTokens(body, model) {
  const requested = body?.max_tokens ?? body?.max_completion_tokens;
  if (requested === undefined || requested === null) return { maxTokens: model.maxTokens, clamped: false };
  const value = Number(requested);
  if (!Number.isInteger(value) || value <= 0) {
    throw new WorkBuddyError(`max_tokens 无效：${requested}`, "invalid_request_error", { status: 400, type: "invalid_request_error" });
  }
  return value > model.maxTokens ? { maxTokens: model.maxTokens, clamped: true, requested: value } : { maxTokens: value, clamped: false };
}

/**
 * Build the upstream body from an inbound OpenAI chat request.
 * The upstream rejects non-stream requests (business code 11101), so the proxy
 * always streams and aggregates when the caller asked for a single response.
 */
export function buildUpstreamBody(body, model, { reasoning = {}, maxTokens }) {
  const upstream = { ...body, model: model.id, max_tokens: maxTokens, stream: true };
  delete upstream.max_completion_tokens;
  delete upstream.reasoning_effort;
  Object.assign(upstream, reasoning);
  if (upstream.stream_options === undefined) upstream.stream_options = { include_usage: true };
  return upstream;
}
