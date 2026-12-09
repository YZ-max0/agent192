import { EFFORTS, THINKING_LEVELS } from "../core/constants.js";

function mergeThinking(model, override) {
  if (override.thinking === false) return { ...model, reasoning: false };

  const rawMap = override.reasoningEfforts ?? override.reasoning_efforts;
  if (rawMap && typeof rawMap === "object" && !Array.isArray(rawMap)) {
    const thinkingLevelMap = {};
    for (const level of THINKING_LEVELS) {
      thinkingLevelMap[level] = Object.hasOwn(rawMap, level) && (typeof rawMap[level] === "string" || rawMap[level] === null)
        ? rawMap[level]
        : null;
    }
    const wanted = override.thinking?.default ?? override.defaultReasoningEffort ?? model.defaultReasoningEffort;
    return {
      ...model,
      reasoning: true,
      onlyReasoning: thinkingLevelMap.off === null,
      thinkingLevelMap,
      ...(typeof thinkingLevelMap[wanted] === "string" ? { defaultReasoningEffort: wanted } : {}),
      ...(typeof override.thinking?.format === "string" ? { thinkingFormat: override.thinking.format } : {}),
    };
  }

  const spec = override.thinking;
  if (!spec || typeof spec !== "object" || !Array.isArray(spec.levels)) return model;

  // levels 是通用档位名（minimal/low/medium/high/xhigh/max），映射到自身。
  const levels = spec.levels.filter((level) => EFFORTS.includes(level));
  const thinkingLevelMap = { off: spec.required === true ? null : null };
  for (const level of THINKING_LEVELS) {
    if (level === "off") continue;
    thinkingLevelMap[level] = levels.includes(level) ? level : null;
  }
  const wanted = typeof spec.default === "string" ? spec.default : model.defaultReasoningEffort;
  return {
    ...model,
    reasoning: true,
    onlyReasoning: spec.required === true,
    thinkingLevelMap,
    ...(typeof thinkingLevelMap[wanted] === "string" ? { defaultReasoningEffort: wanted } : {}),
    ...(typeof spec.format === "string" ? { thinkingFormat: spec.format } : {}),
  };
}

function mergeModel(model, override) {
  const merged = {
    ...model,
    ...(typeof override.context_window === "number" ? { contextWindow: override.context_window } : {}),
    ...(typeof override.max_tokens === "number" ? { maxTokens: override.max_tokens } : {}),
    ...(typeof override.supports_vision === "boolean" ? { supportsImages: override.supports_vision } : {}),
    ...(typeof override.display_name === "string" ? { name: override.display_name } : {}),
  };
  return mergeThinking(merged, override);
}

function addedModel(entry) {
  const base = { id: entry.id, name: entry.display_name ?? entry.id, contextWindow: entry.context_window, maxTokens: entry.max_tokens, supportsImages: entry.supports_vision === true, reasoning: false };
  if (!Number.isInteger(base.contextWindow) || !Number.isInteger(base.maxTokens)) return undefined;
  return mergeThinking(base, entry);
}

/**
 * 上游只声明了「必须思考」却没有任何档位表时，补一份默认档位：
 * 不发 reasoning_effort 时上游会把思考并进正文，指定档位才会走独立思考通道。
 */
function applyDefaultThinking(model, spec) {
  if (!spec || typeof spec !== "object" || model.reasoning !== true) return model;
  const hasLevels = Object.values(model.thinkingLevelMap ?? {}).some((value) => typeof value === "string");
  if (hasLevels) return model;
  return mergeThinking(model, { thinking: spec });
}

/**
 * 应用管理员对模型表的手工覆盖（对应插件设置里的“添加/编辑/删除模型”与“恢复在线目录”）：
 * 删掉 hide 或留下 whitelist 之外的不再出现；overrides 逐字段覆盖；add 追加目录里没有的模型。
 */
export function applyModelOverrides(models, options = {}) {
  const hide = new Set(options.hide ?? []);
  // enabled 是模型选择的权威字段：null/缺省 = 不过滤；[] = 全部停用；[...] = 只保留这些。
  // whitelist 是旧字段，只有非空时才作为过滤条件（空数组在旧语义里表示“不过滤”）。
  const selection = options.enabled !== undefined && options.enabled !== null
    ? options.enabled
    : Array.isArray(options.whitelist) && options.whitelist.length > 0
      ? options.whitelist
      : null;
  const whitelist = Array.isArray(selection) ? new Set(selection) : undefined;
  const overrides = options.overrides ?? {};
  const warnings = [];

  const result = [];
  for (const model of models) {
    if (hide.has(model.id)) continue;
    if (whitelist && !whitelist.has(model.id)) continue;
    const override = overrides[model.id];
    const merged = override && typeof override === "object" ? mergeModel(model, override) : model;
    result.push(applyDefaultThinking(merged, options.defaultThinking));
  }

  for (const entry of options.add ?? []) {
    if (typeof entry?.id !== "string" || entry.id.trim() === "") continue;
    if (result.some((model) => model.id === entry.id)) {
      warnings.push(`models.add 里的 ${entry.id} 已存在于线上目录，已忽略`);
      continue;
    }
    const built = addedModel(entry);
    if (!built) {
      warnings.push(`models.add 里的 ${entry.id} 缺少 context_window / max_tokens，已忽略`);
      continue;
    }
    result.push(built);
  }

  const known = new Set(models.map((model) => model.id));
  for (const id of whitelist ?? []) if (!known.has(id)) warnings.push(`models.enabled 里的 ${id} 不在当前凭据目录内`);
  for (const id of Object.keys(overrides)) if (!known.has(id)) warnings.push(`models.overrides 里的 ${id} 不在当前凭据目录内`);

  return { models: result, warnings };
}
