import { fetch } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";

/**
 * RAG（RAGFlow）/ SAG（MCP）连接配置与可达性。
 *
 * 口径：配置的权威值不在前端改——`config.yaml` 的 knowledge_search 段是
 * getMoney 安装脚本生成的 managed 段（重装覆盖），`extensions_config.json`
 * 里 SAG 的 url / Authorization 是 `$VAR` 引用。所以这里只读写 `.env`
 * 里的**变量值**，YAML/JSON 继续引用变量：重装和上游同步都不会冲掉改动。
 *
 * 密钥一律不回传明文，只有 `api_key_set` / `auth_envs` 这类"是否已设置"。
 */

export type ProbeLevel = "ok" | "warn" | "error" | "idle";

export type RetrievalProbe = {
  ok: boolean;
  level: ProbeLevel;
  message: string;
};

export type SagServerConfig = {
  name: string;
  enabled: boolean | null;
  transport: string;
  description: string;
  /** 配置里写的原貌，可能是 `$SAG_OFFICIAL_URL`。 */
  url_source: string | null;
  /** 该 URL 引用的环境变量名；字面量时为 null。 */
  url_env: string | null;
  /** 解析后的真实 URL（只用于探活与展示，不回写）。 */
  url_resolved: string | null;
  /** 头名 → 引用的环境变量名，例如 { Authorization: "SAG_OFFICIAL_AUTH" }。 */
  auth_envs: Record<string, string>;
  command: string | null;
  command_exists: boolean | null;
  args: string[];
  env_keys: string[];
  probe: RetrievalProbe;
};

export type RetrievalConfig = {
  env_file: string | null;
  env_file_writable: boolean;
  checked_at: string;
  rag: {
    enabled: boolean | null;
    scope_selection_enabled: boolean | null;
    base_url: string | null;
    /** 配置里写的原貌，可能是 `$RAGFLOW_BASE_URL` 或字面量。 */
    base_url_source: string | null;
    /** 地址引用的环境变量名；字面量时为 null。 */
    base_url_env: string | null;
    /**
     * 地址写到哪里：`env` = 写 .env 里的变量；`config_yaml` = 就地改
     * config.yaml 的 base_url 行（该段由安装脚本生成，重装会覆盖）。
     */
    base_url_write_target: "env" | "config_yaml";
    base_url_config_file: string;
    /** config.yaml 当前是否可写（字面量模式下用它决定输入框是否禁用）。 */
    base_url_config_writable: boolean;
    api_key_env: string | null;
    api_key_set: boolean;
    api_key_editable: boolean;
    dataset_count: number;
    datasets: string[];
    probe: RetrievalProbe;
  };
  sag: { servers: SagServerConfig[] };
};

export type RetrievalConfigPatch = {
  rag?: { api_key?: string; base_url?: string };
  sag?: Record<string, { url?: string; auth?: string }>;
};

export type ConfigEdit = {
  file: string;
  line: number;
  backup: string;
  note: string;
};

export type RetrievalConfigWriteResult = {
  written: string[];
  config_edits: ConfigEdit[];
  backup: string | null;
  env_file: string | null;
  restart_required: boolean;
};

export class RetrievalConfigError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "RetrievalConfigError";
    this.status = status;
  }
}

const ENDPOINT = () => `${getBackendBaseURL()}/api/retrieval/config`;

async function readError(response: Response, fallback: string): Promise<never> {
  const payload = (await response.json().catch(() => null)) as {
    detail?: unknown;
  } | null;
  const detail = payload?.detail;
  const message =
    typeof detail === "string"
      ? detail
      : Array.isArray(detail) && detail.length > 0
        ? JSON.stringify(detail)
        : fallback;
  throw new RetrievalConfigError(message, response.status);
}

export async function getRetrievalConfig(): Promise<RetrievalConfig> {
  const response = await fetch(ENDPOINT(), { cache: "no-store" });
  if (!response.ok)
    await readError(response, `读取检索配置失败（HTTP ${response.status}）`);
  return (await response.json()) as RetrievalConfig;
}

export async function updateRetrievalConfig(
  patch: RetrievalConfigPatch,
): Promise<RetrievalConfigWriteResult> {
  const response = await fetch(ENDPOINT(), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!response.ok)
    await readError(response, `保存检索配置失败（HTTP ${response.status}）`);
  return (await response.json()) as RetrievalConfigWriteResult;
}
