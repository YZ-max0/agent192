import { WorkBuddyError } from "./errors.js";

const OPENAI_FORMATS = new Set([undefined, null, "", "openai", "openai_extra_body", "reasoning_effort"]);

/** Serialize one generic effort level into the dialect the model declares. */
export function serializeEffort(effort, thinkingFormat) {
  const format = typeof thinkingFormat === "string" ? thinkingFormat.toLowerCase() : undefined;
  if (OPENAI_FORMATS.has(format)) return { reasoning_effort: effort };
  if (format === "reasoning" || format === "reasoning-object" || format === "reasoning_object") return { reasoning: { effort } };
  if (format === "thinking" || format === "thinking-object" || format === "thinking_object") {
    return { thinking: { type: "enabled" }, reasoning_effort: effort };
  }
  return { reasoning_effort: effort };
}

export function isOpenAIDialect(thinkingFormat) {
  const format = typeof thinkingFormat === "string" ? thinkingFormat.toLowerCase() : undefined;
  return OPENAI_FORMATS.has(format);
}

/**
 * Decide the upstream reasoning payload for one request.
 * Returns { params, warnings }; throws when the caller explicitly asked for an
 * effort this model does not declare (never silently substitute).
 */
export function resolveReasoning(model, requestedEffort) {
  const warnings = [];
  if (!model?.reasoning) {
    if (requestedEffort && requestedEffort !== "off") {
      warnings.push(`模型 ${model?.id ?? "?"} 不支持思考档位，已忽略 reasoning_effort=${requestedEffort}`);
    }
    return { params: {}, warnings };
  }

  const map = model.thinkingLevelMap ?? {};
  const onlyReasoning = model.onlyReasoning === true || map.off === null;
  const wanted = requestedEffort && requestedEffort !== "default" ? requestedEffort : (model.defaultReasoningEffort ?? "default");

  if (wanted === "off") {
    if (onlyReasoning) {
      throw new WorkBuddyError(`模型 ${model.id} 只能以思考模式运行，不接受关闭思考`, "invalid_reasoning_effort", {
        status: 400, type: "invalid_request_error",
      });
    }
    return { params: {}, warnings };
  }

  if (wanted === "default") {
    if (!model.defaultReasoningEffort) return { params: {}, warnings };
    const value = map[model.defaultReasoningEffort];
    return typeof value === "string" ? { params: serializeEffort(value, model.thinkingFormat), warnings } : { params: {}, warnings };
  }

  const value = Object.hasOwn(map, wanted) ? map[wanted] : undefined;
  if (typeof value !== "string") {
    const supported = Object.entries(map).filter(([, v]) => typeof v === "string").map(([level, v]) => `${level}->${v}`);
    throw new WorkBuddyError(
      `模型 ${model.id} 不支持思考档位 ${wanted}${supported.length ? `；可用：${supported.join(", ")}` : ""}`,
      "invalid_reasoning_effort",
      { status: 400, type: "invalid_request_error" },
    );
  }
  return { params: serializeEffort(value, model.thinkingFormat), warnings };
}
