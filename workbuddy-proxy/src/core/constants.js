export const BASE_URL = "https://copilot.tencent.com/v2";
export const CONFIG_URL = "https://copilot.tencent.com/v3/config";
export const CHAT_URL = `${BASE_URL}/chat/completions`;

/** 对外（页面/错误信息）使用的上游名称，不暴露具体厂商。 */
export const DISPLAY_NAME = "上游服务";
export const API_KEY_ENV = "WORKBUDDY_API_KEY";
export const LEGACY_API_KEY_ENV = "CODEBUDDY_API_KEY";

export const STREAM_IDLE_TIMEOUT_MS = 300_000;
export const DISCOVERY_TIMEOUT_MS = 20_000;

export const EFFORTS = ["minimal", "low", "medium", "high", "xhigh", "max"];
export const THINKING_LEVELS = ["off", ...EFFORTS];

export const COMPAT = Object.freeze({
  supportsStore: false,
  supportsDeveloperRole: false,
  supportsReasoningEffort: true,
  maxTokensField: "max_tokens",
  thinkingFormat: "openai",
});

export const DEFAULT_THINKING_LEVEL_MAP = Object.freeze({ off: null });

// Offline fallback rows: [id, displayName, contextWindow, maxTokens, supportsImages].
// Only used when /v3/config omits capacity numbers for an authorized model.
const FALLBACK_ROWS = [
  ["hy3", "Hy3", 192000, 64000, true],
  ["glm-5.2", "GLM-5.2", 1000000, 48000, false],
  ["glm-5.1", "GLM-5.1", 200000, 48000, false],
  ["glm-5v-turbo", "GLM-5v-Turbo", 200000, 64000, true],
  ["minimax-m3-pay", "MiniMax-M3", 512000, 128000, true],
  ["minimax-m2.7", "MiniMax-M2.7", 200000, 48000, true],
  ["kimi-k3-2", "Kimi-K3", 1000000, 32000, true],
  ["kimi-k2.7", "Kimi-K2.7-Code", 256000, 32000, true],
  ["kimi-k2.6", "Kimi-K2.6", 256000, 32000, true],
  ["deepseek-v4-pro", "DeepSeek V4 Pro", 1000000, 50000, true],
  ["deepseek-v4-flash", "DeepSeek V4 Flash", 1000000, 50000, true],
];

export const FALLBACK_MODELS = FALLBACK_ROWS.map(([id, name, contextWindow, maxTokens, supportsImages]) => ({
  id,
  name,
  contextWindow,
  maxTokens,
  supportsImages,
  reasoning: true,
  thinkingLevelMap: { ...DEFAULT_THINKING_LEVEL_MAP },
}));
