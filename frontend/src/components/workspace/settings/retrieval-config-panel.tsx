"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2Icon, RefreshCwIcon } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/core/auth/AuthProvider";
import {
  getRetrievalConfig,
  RetrievalConfigError,
  updateRetrievalConfig,
  type ProbeLevel,
  type RetrievalConfigPatch,
  type RetrievalProbe,
  type SagServerConfig,
} from "@/core/knowledge/retrieval-config-api";

/**
 * 连接配置面板：RAG（RAGFlow）与 SAG（MCP）的"配在哪 / 通不通 / 改一改"。
 *
 * 三件事分开表达，避免"开关点亮了但检索其实不可用"的假绿灯：
 *   1) 配置来源——URL 是字面量还是 `$VAR` 引用；
 *   2) 可达性——真的发一次握手，区分"端口没起 / 鉴权被拒 / 在线"；
 *   3) 写入——只写 `.env` 的变量值，managed 段与 JSON 里的 `$VAR` 原样保留。
 */

const LEVEL_STYLE: Record<ProbeLevel, { className: string; label: string }> = {
  ok: {
    className: "text-emerald-600 dark:text-emerald-400",
    label: "在线",
  },
  warn: {
    className: "text-amber-600 dark:text-amber-400",
    label: "告警",
  },
  error: {
    className: "text-destructive",
    label: "不可达",
  },
  idle: {
    className: "text-muted-foreground",
    label: "未启用",
  },
};

function ProbeBadge({ probe }: { probe: RetrievalProbe }) {
  const style = LEVEL_STYLE[probe.level];
  return (
    <span
      className={`inline-flex items-center gap-1 text-xs ${style.className}`}
    >
      <span aria-hidden className="size-1.5 rounded-full bg-current" />
      {style.label}
      <span className="text-muted-foreground font-normal">
        · {probe.message}
      </span>
    </span>
  );
}

function Field({
  id,
  label,
  value,
  placeholder,
  onChange,
  disabled,
}: {
  id: string;
  label: string;
  value: string;
  placeholder: string;
  onChange: (next: string) => void;
  disabled: boolean;
}) {
  return (
    <label className="block space-y-1" htmlFor={id}>
      <span className="text-muted-foreground text-xs">{label}</span>
      <Input
        autoComplete="off"
        className="h-8 font-mono text-xs"
        disabled={disabled}
        id={id}
        placeholder={placeholder}
        spellCheck={false}
        type="text"
        value={value}
        onChange={(event) => onChange(event.currentTarget.value)}
      />
    </label>
  );
}

function SecretField({
  id,
  label,
  value,
  placeholder,
  onChange,
  disabled,
}: {
  id: string;
  label: string;
  value: string;
  placeholder: string;
  onChange: (next: string) => void;
  disabled: boolean;
}) {
  return (
    <label className="block space-y-1" htmlFor={id}>
      <span className="text-muted-foreground text-xs">{label}</span>
      <Input
        autoComplete="new-password"
        className="h-8 font-mono text-xs"
        disabled={disabled}
        id={id}
        placeholder={placeholder}
        spellCheck={false}
        type="password"
        value={value}
        onChange={(event) => onChange(event.currentTarget.value)}
      />
    </label>
  );
}

function SagServerRow({
  server,
  saving,
  urlDraft,
  authDraft,
  onUrlChange,
  onAuthChange,
}: {
  server: SagServerConfig;
  saving: boolean;
  urlDraft: string;
  authDraft: string;
  onUrlChange: (next: string) => void;
  onAuthChange: (next: string) => void;
}) {
  const authHeader = Object.keys(server.auth_envs)[0] ?? null;
  const authEnv = authHeader ? server.auth_envs[authHeader] : null;

  return (
    <div className="space-y-2 rounded-lg border p-3">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="font-mono text-sm font-medium">{server.name}</span>
        <span className="text-muted-foreground text-xs">
          {server.transport}
          {server.enabled === false ? " · 已禁用" : " · 启用中"}
        </span>
        <ProbeBadge probe={server.probe} />
      </div>

      {server.transport === "http" ? (
        <div className="grid gap-2 sm:grid-cols-2">
          <Field
            disabled={saving || server.url_env === null}
            id={`sag-url-${server.name}`}
            label={
              server.url_env
                ? `URL（写入 .env 的 ${server.url_env}）`
                : "URL（配置里是字面量，不可在此修改）"
            }
            placeholder={server.url_resolved ?? "http://host:port/mcp/"}
            value={urlDraft}
            onChange={onUrlChange}
          />
          {authHeader && authEnv ? (
            <SecretField
              disabled={saving}
              id={`sag-auth-${server.name}`}
              label={`${authHeader}（写入 .env 的 ${authEnv}）`}
              placeholder="留空表示不修改"
              value={authDraft}
              onChange={onAuthChange}
            />
          ) : (
            <p className="text-muted-foreground self-end text-xs">
              该 server 的 {authHeader ?? "认证头"} 没有用 $VAR
              声明，无法在此写入。
            </p>
          )}
        </div>
      ) : (
        <p className="text-muted-foreground font-mono text-xs">
          {server.command ?? "（未配置 command）"}
          {server.args.length > 0 ? ` ${server.args.join(" ")}` : ""}
          {server.command_exists === false ? " —— 启动命令不存在" : ""}
        </p>
      )}
    </div>
  );
}

export function RetrievalConfigPanel() {
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const isAdmin = user?.system_role === "admin";
  const configQuery = useQuery({
    queryKey: ["retrieval", "config"],
    queryFn: getRetrievalConfig,
    retry: false,
    staleTime: 0,
  });

  const [ragKey, setRagKey] = useState("");
  const [ragUrl, setRagUrl] = useState("");
  const [sagUrl, setSagUrl] = useState<Record<string, string>>({});
  const [sagAuth, setSagAuth] = useState<Record<string, string>>({});

  const config = configQuery.data;
  const servers = useMemo(() => config?.sag.servers ?? [], [config]);

  const patch = useMemo<RetrievalConfigPatch>(() => {
    const next: RetrievalConfigPatch = {};
    const apiKey = ragKey.trim();
    const baseUrl = ragUrl.trim();
    if (apiKey || baseUrl) {
      next.rag = {
        ...(apiKey ? { api_key: apiKey } : {}),
        ...(baseUrl ? { base_url: baseUrl } : {}),
      };
    }
    const sag: Record<string, { url?: string; auth?: string }> = {};
    for (const server of servers) {
      const url = sagUrl[server.name]?.trim();
      const auth = sagAuth[server.name]?.trim();
      if (url || auth) {
        sag[server.name] = {
          ...(url ? { url } : {}),
          ...(auth ? { auth } : {}),
        };
      }
    }
    if (Object.keys(sag).length > 0) next.sag = sag;
    return next;
  }, [ragKey, ragUrl, sagAuth, sagUrl, servers]);

  const dirty = Object.keys(patch).length > 0;

  const mutation = useMutation({
    mutationFn: updateRetrievalConfig,
    onError: (error) => {
      const message =
        error instanceof RetrievalConfigError && error.status === 403
          ? "只有管理员能修改连接配置，当前账号没有写入权限"
          : error instanceof Error
            ? error.message
            : "保存失败";
      toast.error(message);
    },
    onSuccess: (result) => {
      setRagKey("");
      setRagUrl("");
      setSagUrl({});
      setSagAuth({});
      const yamlEdits = result.config_edits.map((edit) => {
        const name = edit.file.split("/").pop() ?? edit.file;
        return `${name}:${edit.line}`;
      });
      const backups = [
        result.backup,
        ...result.config_edits.map((edit) => edit.backup),
      ].filter((name): name is string => Boolean(name));
      toast.success(`已写入 ${[...result.written, ...yamlEdits].join("、")}`, {
        description: `备份 ${backups.join("、")}。改的是 .env / config.yaml，需重启网关进程后生效。`,
      });
      void queryClient.invalidateQueries({ queryKey: ["retrieval", "config"] });
    },
  });

  if (configQuery.isLoading) {
    return (
      <p className="text-muted-foreground text-sm">
        <Loader2Icon className="mr-2 inline size-4 animate-spin" />
        正在检测连接…
      </p>
    );
  }

  const error = configQuery.error;
  if (error instanceof RetrievalConfigError && error.status === 403) {
    return (
      <p className="text-muted-foreground text-sm">
        连接配置需要管理员权限，当前账号无权查看或修改。
      </p>
    );
  }
  if (error) {
    return (
      <p className="text-destructive text-sm">
        {error instanceof Error ? error.message : "读取连接配置失败"}
      </p>
    );
  }
  if (!config) return null;

  // 地址写到哪里，就检查对应的目标是否可写：env 看 .env，字面量看 config.yaml。
  const ragUrlWritable =
    config.rag.base_url_write_target === "env"
      ? config.env_file_writable
      : config.rag.base_url_config_writable;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-medium">连接配置与状态</h3>
        <div className="flex items-center gap-2">
          <span className="text-muted-foreground text-xs">
            检测于 {config.checked_at}
          </span>
          <Button
            className="text-muted-foreground hover:text-foreground h-7 gap-1 px-2 text-xs"
            disabled={configQuery.isFetching}
            size="sm"
            type="button"
            variant="ghost"
            onClick={() => void configQuery.refetch()}
          >
            <RefreshCwIcon
              className={`size-3.5 ${configQuery.isFetching ? "animate-spin" : ""}`}
            />
            重新检测
          </Button>
        </div>
      </div>

      <div className="space-y-2 rounded-lg border p-3">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <span className="text-sm font-medium">RAG（RAGFlow）</span>
          <span className="text-muted-foreground text-xs">
            {config.rag.enabled === false ? "平台已关闭" : "平台已开启"} ·{" "}
            {config.rag.dataset_count} 个数据集
          </span>
          <ProbeBadge probe={config.rag.probe} />
        </div>
        <p className="text-muted-foreground font-mono text-xs">
          {config.rag.base_url ?? "未配置 base_url"}
          {config.rag.api_key_set ? " · API Key 已设置" : " · API Key 未设置"}
        </p>
        <div className="grid gap-2 sm:grid-cols-2">
          <Field
            disabled={mutation.isPending || !isAdmin || !ragUrlWritable}
            id="rag-base-url"
            label={
              config.rag.base_url_env
                ? `地址（写入 .env 的 ${config.rag.base_url_env}）`
                : "地址（直写 config.yaml 的 base_url 行）"
            }
            placeholder={config.rag.base_url ?? "http://host:9380"}
            value={ragUrl}
            onChange={setRagUrl}
          />
          <SecretField
            disabled={
              mutation.isPending ||
              !isAdmin ||
              !config.rag.api_key_editable ||
              !config.env_file_writable
            }
            id="rag-api-key"
            label={
              config.rag.api_key_env
                ? `API Key（写入 .env 的 ${config.rag.api_key_env}）`
                : "API Key（config.yaml 未用 $VAR 引用，不可在此修改）"
            }
            placeholder="留空表示不修改"
            value={ragKey}
            onChange={setRagKey}
          />
        </div>
        <p className="text-muted-foreground text-xs">
          数据集范围（{config.rag.dataset_count} 个）仍在「对话 → 知识库」里选。
          {config.rag.base_url_write_target === "config_yaml"
            ? " 地址当前是 config.yaml 里的字面量，保存会就地改那一行（该段由安装脚本生成，重装会还原）；改成 $RAGFLOW_BASE_URL 后即可改写 .env。"
            : ""}
        </p>
      </div>

      <div className="space-y-2">
        <h3 className="text-sm font-medium">SAG 后端</h3>
        {servers.length === 0 && (
          <p className="text-muted-foreground text-sm">
            extensions_config.json 里没有 SAG 同族 server。
          </p>
        )}
        {servers.map((server) => (
          <SagServerRow
            authDraft={sagAuth[server.name] ?? ""}
            key={server.name}
            saving={mutation.isPending || !config.env_file_writable || !isAdmin}
            server={server}
            urlDraft={sagUrl[server.name] ?? ""}
            onAuthChange={(next) =>
              setSagAuth((current) => ({ ...current, [server.name]: next }))
            }
            onUrlChange={(next) =>
              setSagUrl((current) => ({ ...current, [server.name]: next }))
            }
          />
        ))}
      </div>

      <div className="flex flex-wrap items-center gap-3">
        {isAdmin ? (
          <Button
            disabled={!dirty || mutation.isPending}
            size="sm"
            type="button"
            onClick={() => mutation.mutate(patch)}
          >
            {mutation.isPending ? "保存中…" : "保存到 .env"}
          </Button>
        ) : (
          <span className="text-muted-foreground text-xs">
            连接参数只有管理员能改；当前账号可查看状态，改参数请找管理员。
          </span>
        )}
        <span className="text-muted-foreground text-xs">
          {config.env_file
            ? `写入 ${config.env_file}${config.env_file_writable ? "" : "（当前不可写）"}`
            : "未找到 .env 文件"}
          ；保存前自动备份，改完需重启网关进程生效。
        </span>
      </div>
    </div>
  );
}
