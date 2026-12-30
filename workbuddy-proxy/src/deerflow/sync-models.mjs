#!/usr/bin/env node
/**
 * 从 WorkBuddy 反代（/v1/models）生成 DeerFlow config.yaml 的 models 片段。
 *
 *   node sync-models.mjs --proxy http://192.168.2.28:8520 --token $env:WORKBUDDY_PROXY_TOKEN
 *   node sync-models.mjs --apply <deerflow>/config.yaml
 *   node sync-models.mjs --check <deerflow>/config.yaml
 */
import { copyFileSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const MARK_START = "# >>> workbuddy sync (deerflow/sync-models.mjs 生成，请勿手改) >>>";
const MARK_END = "# <<< workbuddy sync <<<";
const PREFIX = "wb-";
const here = dirname(fileURLToPath(import.meta.url));

export function parseArgs(argv) {
  const options = { proxy: "http://127.0.0.1:8520", legacy: false, json: false };
  for (let index = 0; index < argv.length; index += 1) {
    const token = argv[index];
    if (token === "--legacy" || token === "--json") {
      options[token.slice(2)] = true;
      continue;
    }
    if (!token.startsWith("--")) continue;
    const key = token.slice(2);
    const value = argv[index + 1];
    if (value === undefined || value.startsWith("--")) {
      options[key] = true;
      continue;
    }
    options[key] = value;
    index += 1;
  }
  return options;
}

const USAGE = `用法：node sync-models.mjs [--proxy <url>] [--token <token>] [--user <userId>] [--out <file>]
                            [--apply <config.yaml>] [--check <config.yaml>] [--legacy] [--json]

  --proxy   反代地址，默认 http://127.0.0.1:8520
  --token   反代访问令牌，默认读环境变量 WORKBUDDY_PROXY_TOKEN
  --user    用哪个用户的密钥拉目录（反代没有公共密钥，必须指定；也读 WORKBUDDY_USER）
  --out     把片段写到文件（默认 deerflow/models.workbuddy.yaml）
  --apply   直接改写 DeerFlow 的 config.yaml（带时间戳备份，按标记幂等替换）
  --check   只校验 config.yaml 与线上目录是否一致，不一致时退出码 1
  --embed-token  把反代令牌直接写进 api_key（DeerFlow 由 systemd 托管、注入不了环境变量时用）
  --use     指定 DeerFlow 侧的模型类，默认 langchain_openai:ChatOpenAI
            想要界面显示思考过程时用 deerflow.models.patched_mimo:PatchedChatMiMo
  --legacy  生成旧版字段（supports_thinking + when_thinking_enabled），用于不认 reasoning 契约的版本`;

export function catalogHeaders(options, token) {
  const headers = { authorization: `Bearer ${token}` };
  const user = typeof options.user === "string" ? options.user.trim() : process.env.WORKBUDDY_USER?.trim() ?? "";
  if (user) headers["x-workbuddy-user"] = user;
  return headers;
}

async function fetchCatalog(options) {
  const token = options.token ?? process.env.WORKBUDDY_PROXY_TOKEN;
  if (!token) throw new Error("缺少反代访问令牌：请传 --token 或设置 WORKBUDDY_PROXY_TOKEN");
  const url = `${options.proxy.replace(/\/$/, "")}/v1/models`;
  let response;
  try {
    response = await fetch(url, { headers: catalogHeaders(options, token), signal: AbortSignal.timeout(20_000) });
  } catch (error) {
    throw new Error(`无法连接反代 ${url}：${error.message}`);
  }
  const body = await response.json().catch(() => null);
  if (!response.ok) throw new Error(`反代返回 HTTP ${response.status}：${body?.error?.message ?? "无响应体"}`);
  if (!Array.isArray(body?.data) || body.data.length === 0) throw new Error("反代返回的模型目录为空");
  return { models: body.data, baseUrl: `${options.proxy.replace(/\/$/, "")}/v1` };
}

const quote = (value) => `"${String(value).replace(/\\/g, "\\\\").replace(/"/g, '\\"')}"`;

export const DEFAULT_USE = "langchain_openai:ChatOpenAI";

export function renderModel(model, { baseUrl, legacy, embeddedToken, use = DEFAULT_USE }) {
  const meta = model.workbuddy ?? {};
  const display = `${model.id} (WorkBuddy)`;
  const lines = [
    `- name: ${quote(`${PREFIX}${model.id}`)}`,
    `  display_name: ${quote(display)}`,
    `  use: ${use}`,
    `  model: ${quote(model.id)}`,
    `  base_url: ${baseUrl}`,
    `  api_key: ${embeddedToken ? quote(embeddedToken) : "$WORKBUDDY_PROXY_TOKEN"}`,
  ];
  if (Number.isInteger(meta.context_window)) lines.push(`  context_window: ${meta.context_window}`);
  if (Number.isInteger(meta.max_tokens)) lines.push(`  max_tokens: ${meta.max_tokens}`);
  lines.push(`  supports_vision: ${meta.supports_vision === true}`);
  lines.push("  stream_chunk_timeout: 300");
  lines.push("  request_timeout: 600.0");
  lines.push("  max_retries: 2");

  const thinking = meta.thinking;
  if (!thinking) return lines;
  if (legacy) {
    lines.push("  supports_thinking: true");
    if (thinking.default) {
      lines.push("  when_thinking_enabled:");
      lines.push("    extra_body:");
      lines.push(`      reasoning_effort: ${thinking.default}`);
    }
    return lines;
  }
  lines.push("  reasoning:");
  lines.push(`    thinking: ${thinking.required ? "required" : "optional"}`);
  lines.push("    dialect: openai_extra_body");
  // DeerFlow 要求 effort.values 非空，没有档位的模型（如仅思考模型）只声明 thinking。
  if (Array.isArray(thinking.levels) && thinking.levels.length > 0) {
    lines.push("    effort:");
    lines.push(`      values: [${thinking.levels.join(", ")}]`);
    if (thinking.default) lines.push(`      default: ${thinking.default}`);
    lines.push("      path: reasoning_effort");
  }
  return lines;
}

export function renderBlock(models, context) {
  return [MARK_START, ...models.flatMap((model) => renderModel(model, context)), MARK_END].join("\n") + "\n";
}

function splitMarked(text) {
  const start = text.indexOf(MARK_START);
  const end = text.indexOf(MARK_END);
  if (start === -1 || end === -1 || end < start) return null;
  return { start, end: end + MARK_END.length };
}

function expectedNames(models) {
  return models.map((model) => `${PREFIX}${model.id}`).sort();
}

function configuredNames(text) {
  const marked = splitMarked(text);
  const scope = marked ? text.slice(marked.start, marked.end) : text;
  return [...scope.matchAll(/^\s*- name: "?([^"\s]+)"?/gm)]
    .map((match) => match[1])
    .filter((name) => name.startsWith(PREFIX))
    .sort();
}

function insertIntoModels(text, block) {
  const lines = text.split("\n");
  const modelsLine = lines.findIndex((line) => /^models:\s*$/.test(line));
  if (modelsLine === -1) throw new Error("config.yaml 里找不到顶层的 models: 段落，请手动粘贴片段");
  const firstItem = lines.slice(modelsLine + 1).find((line) => /^\s*- /.test(line));
  const indent = firstItem ? firstItem.match(/^(\s*)- /)[1] : "";
  const indented = block
    .split("\n")
    .filter((line) => line !== "")
    .map((line) => (line.startsWith("#") || line.startsWith("- ") ? `${indent}${line}` : `${indent}${line}`));
  lines.splice(modelsLine + 1, 0, ...indented);
  return lines.join("\n");
}

async function main() {
  const options = parseArgs(process.argv.slice(2));
  if (options.help) {
    console.log(USAGE);
    return 0;
  }

  if (options.check) {
    const target = resolve(options.check);
    const text = readFileSync(target, "utf8");
    const { models } = await fetchCatalog(options);
    const expected = expectedNames(models);
    const actual = configuredNames(text);
    const missing = expected.filter((name) => !actual.includes(name));
    const extra = actual.filter((name) => !expected.includes(name));
    if (missing.length === 0 && extra.length === 0) {
      console.log(`一致：${expected.length} 个 WorkBuddy 模型条目`);
      return 0;
    }
    console.error(`不一致：缺少 [${missing.join(", ") || "无"}]，多余 [${extra.join(", ") || "无"}]`);
    return 1;
  }

  const { models, baseUrl } = await fetchCatalog(options);
  if (options.json) {
    console.log(JSON.stringify(models, null, 2));
    return 0;
  }
  const embeddedToken = options["embed-token"] ? (options.token ?? process.env.WORKBUDDY_PROXY_TOKEN) : undefined;
  if (options["embed-token"] && !embeddedToken) throw new Error("--embed-token 需要同时提供令牌（--token 或 WORKBUDDY_PROXY_TOKEN）");
  const use = typeof options.use === "string" ? options.use : DEFAULT_USE;
  const block = renderBlock(models, { baseUrl, legacy: options.legacy, embeddedToken, use });

  if (options.apply) {
    const target = resolve(options.apply);
    const text = readFileSync(target, "utf8");
    const backup = `${target}.bak.wb-${new Date().toISOString().replace(/[-:T]/g, "").slice(0, 14)}`;
    copyFileSync(target, backup);
    const marked = splitMarked(text);
    const next = marked
      ? text.slice(0, marked.start) + block.trimEnd() + text.slice(marked.end)
      : insertIntoModels(text, block);
    writeFileSync(target, next, "utf8");
    console.log(`已写入 ${target}（备份 ${backup}），共 ${models.length} 个模型`);
    console.log("下一步：在 DeerFlow 进程环境设置 WORKBUDDY_PROXY_TOKEN 并重启 gateway。");
    return 0;
  }

  const out = resolve(options.out ?? join(here, "models.workbuddy.yaml"));
  writeFileSync(out, block, "utf8");
  console.log(`已生成 ${out}（${models.length} 个模型，base_url=${baseUrl}）`);
  console.log("把它粘到 DeerFlow config.yaml 的 models: 段落下方，或在 DeerFlow 主机上执行 --apply。");
  return 0;
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  main().then(
    (code) => process.exit(code ?? 0),
    (error) => {
      console.error(error.message);
      process.exit(1);
    },
  );
}
