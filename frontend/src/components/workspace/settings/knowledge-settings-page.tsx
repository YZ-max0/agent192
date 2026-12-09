"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2Icon } from "lucide-react";

import { listAgents, updateAgent } from "@/core/agents";
import type { Agent } from "@/core/agents/types";
import { useCapabilityInstallations } from "@/core/capabilities/hooks";
import type { KnowledgeScopeSnapshot } from "@/core/knowledge";
import { listSag2Libraries } from "@/core/knowledge/sag2-api";

import { RetrievalConfigPanel } from "./retrieval-config-panel";

/**
 * 知识来源设置：按 agent 控制 RAG（RAGFlow）与 SAG（本地语料）两个开关。
 *
 * 为什么是 agent 级：`knowledge_scope` 与 `mcp_plugins` 只存在于 agent 配置，
 * 运行时（RunCreateRequest）不接受按对话覆盖。所以这里的开关落到 agent 上，
 * 该 agent 新建的对话全部沿用。
 *
 * SAG 开关的口径：`mcp_plugins === null` 表示"全部 MCP 插件"（含 sag2），
 * 因此关闭时必须把 null 展开成显式 id 列表再剔除 sag2，否则关不掉。
 * 注意 mcp_plugins 存的是 installation_id，不是 server name。
 */
// sag / sag2 / sag_official / sag2_local … 同族命名，避免硬编码单个 server 名。
const SAG_SERVER_PATTERN = /^sag\d*(?:[_-].*)?$/i;
const SAG_SERVER_DISPLAY = "本地语料";

export function KnowledgeSettingsPage() {
  const queryClient = useQueryClient();
  const agentsQuery = useQuery({ queryKey: ["agents"], queryFn: listAgents });
  const librariesQuery = useQuery({
    queryKey: ["sag2", "libraries"],
    queryFn: listSag2Libraries,
  });
  const pluginsQuery = useCapabilityInstallations("mcp");

  const pluginItems = pluginsQuery.data?.items ?? [];

  // 哪些 MCP server 算 SAG：sag / sag2 / sag_official 这类同族命名。
  const sagServers = pluginItems.filter(
    (item) =>
      item.installed &&
      item.selectable !== false &&
      SAG_SERVER_PATTERN.test(item.name),
  );
  // enabled === null 视为未显式关闭；只有 false 才算禁用。
  const sagActiveServers = sagServers.filter((item) => item.enabled !== false);
  const sagActiveIds = sagActiveServers.map((item) => item.id);
  const sagAllIds = sagServers.map((item) => item.id);
  // 被禁用的 server 写进 mcp_plugins 也不会生效（运行时只看 enabled 的 server），
  // 所以「全部 MCP」展开成显式列表时只收启用中的。
  const defaultPluginIds = pluginItems
    .filter(
      (item) =>
        item.installed && item.selectable !== false && item.enabled !== false,
    )
    .map((item) => item.id);

  const mutation = useMutation({
    mutationFn: ({
      name,
      patch,
    }: {
      name: string;
      patch: Record<string, unknown>;
    }) => updateAgent(name, patch as never),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["agents"] });
    },
  });

  const ragEnabled = (agent: Agent) =>
    (agent.knowledge_scope?.mode ?? "all") !== "disabled";

  const sagEnabled = (agent: Agent) => {
    if (sagActiveIds.length === 0) return false;
    const selected = agent.mcp_plugins;
    if (selected === null || selected === undefined) return true;
    return sagActiveIds.some((id) => selected.includes(id));
  };

  const toggleRag = (agent: Agent, next: boolean) => {
    const scope: KnowledgeScopeSnapshot = {
      version: 1,
      mode: next ? "all" : "disabled",
    };
    mutation.mutate({ name: agent.name, patch: { knowledge_scope: scope } });
  };

  const toggleSag = (agent: Agent, next: boolean) => {
    if (sagActiveIds.length === 0) return;
    const base = agent.mcp_plugins ?? defaultPluginIds;
    // 开：把当前所有启用中的 SAG 后端都写进白名单；
    // 关：把同族的 id（含被禁用的历史残留）全部剔除，避免"关了还在"。
    const plugins = next
      ? Array.from(new Set([...base, ...sagActiveIds]))
      : base.filter((id) => !sagAllIds.includes(id));
    mutation.mutate({ name: agent.name, patch: { mcp_plugins: plugins } });
  };

  const libraries = librariesQuery.data?.libraries ?? [];
  const librariesError = librariesQuery.data?.error;

  // 表头/副标题用的标签：优先展示实际启用中的后端名，让"到底在跑哪个"可见。
  const sagBackendLabel =
    sagActiveServers.length > 0
      ? sagActiveServers.map((item) => item.name).join(" + ")
      : SAG_SERVER_DISPLAY;
  const sag2CorpusLabel = sagServers.some((item) => item.name === "sag2")
    ? "sag2 本地语料"
    : "本地语料";
  const sagBlockReason =
    sagServers.length === 0
      ? "未发现 SAG 插件"
      : sagActiveIds.length === 0
        ? "SAG 后端已被禁用"
        : null;

  return (
    <div className="space-y-6">
      <div className="space-y-1">
        <h2 className="text-lg font-semibold">知识库</h2>
        <p className="text-muted-foreground text-sm">
          两套检索来源相互独立：<strong>RAG</strong> 走 RAGFlow 的远端知识库，
          <strong>SAG</strong> 走本机语料库的多跳检索。开关按 agent 保存，该
          agent 新建的对话沿用，无需每次手动设置。
        </p>
      </div>

      <RetrievalConfigPanel />

      <div className="rounded-lg border">
        <table className="w-full text-sm">
          <thead className="bg-muted/40 text-muted-foreground">
            <tr>
              <th className="px-3 py-2 text-left font-medium">Agent</th>
              <th className="px-3 py-2 text-left font-medium">
                RAG（RAGFlow）
              </th>
              <th className="px-3 py-2 text-left font-medium">
                SAG（{sagBackendLabel}）
              </th>
            </tr>
          </thead>
          <tbody>
            {agentsQuery.isLoading && (
              <tr>
                <td className="text-muted-foreground px-3 py-4" colSpan={3}>
                  <Loader2Icon className="mr-2 inline size-4 animate-spin" />
                  正在加载…
                </td>
              </tr>
            )}
            {agentsQuery.isError && (
              <tr>
                <td className="text-destructive px-3 py-4" colSpan={3}>
                  加载 agent 列表失败
                </td>
              </tr>
            )}
            {(agentsQuery.data ?? []).map((agent) => (
              <tr className="border-t" key={agent.name}>
                <td className="px-3 py-2">
                  <div className="font-medium">
                    {agent.display_name || agent.name}
                  </div>
                  <div className="text-muted-foreground text-xs">
                    {agent.name}
                  </div>
                </td>
                <td className="px-3 py-2">
                  <label className="flex items-center gap-2">
                    <input
                      checked={ragEnabled(agent)}
                      disabled={mutation.isPending}
                      type="checkbox"
                      onChange={(event) =>
                        toggleRag(agent, event.currentTarget.checked)
                      }
                    />
                    <span className="text-muted-foreground text-xs">
                      {ragEnabled(agent) ? "开启" : "关闭"}
                    </span>
                  </label>
                </td>
                <td className="px-3 py-2">
                  <label className="flex items-center gap-2">
                    <input
                      checked={sagEnabled(agent)}
                      disabled={mutation.isPending || sagBlockReason !== null}
                      type="checkbox"
                      onChange={(event) =>
                        toggleSag(agent, event.currentTarget.checked)
                      }
                    />
                    <span className="text-muted-foreground text-xs">
                      {sagBlockReason ?? (sagEnabled(agent) ? "开启" : "关闭")}
                    </span>
                  </label>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="text-muted-foreground space-y-1 text-xs">
        {sagServers.length === 0 ? (
          <p>
            没在 extensions_config.json 里发现 SAG MCP server，SAG 开关不可用。
          </p>
        ) : (
          <p>
            已识别的 SAG 后端：
            {sagServers
              .map(
                (item) =>
                  `${item.name}（${item.enabled === false ? "已禁用" : "启用中"}）`,
              )
              .join("、")}
            。开关只对「启用中」的后端生效：被禁用的 server 即使写进 agent
            白名单， 运行时的工具筛选也会把它过滤掉。
          </p>
        )}
      </div>

      <div className="space-y-2">
        <h3 className="text-sm font-medium">
          SAG 话题库（{sag2CorpusLabel}，只读）
        </h3>
        {librariesQuery.isLoading && (
          <p className="text-muted-foreground text-sm">
            <Loader2Icon className="mr-2 inline size-4 animate-spin" />
            正在读取…
          </p>
        )}
        {librariesError && (
          <p className="text-destructive text-sm">
            语料库不可用：{librariesError}
          </p>
        )}
        {!librariesQuery.isLoading &&
          !librariesError &&
          libraries.length === 0 && (
            <p className="text-muted-foreground text-sm">
              语料库暂无内容。在对话里上传文档并选择「存入知识库」后，这里会出现对应的库。
            </p>
          )}
        {libraries.length > 0 && (
          <ul className="space-y-1 text-sm">
            {libraries.map((library) => (
              <li className="flex items-center gap-2" key={library.name}>
                <span className="font-mono">{library.name}</span>
                <span className="text-muted-foreground text-xs">
                  {library.files} 个文件
                </span>
              </li>
            ))}
          </ul>
        )}
        {librariesQuery.data?.corpus && (
          <p className="text-muted-foreground text-xs">
            语料目录：{librariesQuery.data.corpus}
          </p>
        )}
      </div>

      <p className="text-muted-foreground text-xs">
        提示：RAG 的具体数据集范围仍在「对话 →
        知识库」按钮里选择；上面这块语料库列表读的 是 sag2
        的本地目录（子目录即库），仅用于查看和挑库，与当前生效的 SAG 后端无关。
      </p>
    </div>
  );
}
