#!/usr/bin/env node
import { dirname, resolve } from "node:path";
import { loginToStore, describeCredential, fetchWorkBuddyModels, resolveCredential } from "../core/index.js";
import { loadConfig } from "./config.js";
import { createProxyServer } from "./server.js";
import { sessionFileForUser } from "./keys.js";

const USAGE = `workbuddy-proxy <command> [--config <path>]

  start     启动 OpenAI 兼容反代
  models    打印某个用户凭据可用的模型目录（--user <userId>）
  login     通过浏览器账号登录并保存会话令牌（--user <userId>）
  whoami    打印某个用户的凭据来源（不含密钥）（--user <userId>）

  没有公共密钥：models / login / whoami 都必须用 --user 指定用户。`;

function parseArgs(argv) {
  const [command, ...rest] = argv;
  const options = {};
  for (let index = 0; index < rest.length; index += 1) {
    const token = rest[index];
    if (!token.startsWith("--")) continue;
    const key = token.slice(2);
    const next = rest[index + 1];
    if (next === undefined || next.startsWith("--")) options[key] = true;
    else {
      options[key] = next;
      index += 1;
    }
  }
  return { command, options };
}

/** 按 --user 取该用户自己的凭据；没有 userId 直接报错（没有公共密钥）。 */
function credentialForUser(config, options) {
  const userId = typeof options.user === "string" ? options.user.trim() : "";
  if (!userId) throw new Error("缺少 --user <userId>：没有公共密钥，必须指定用户");
  const owned = config.keys?.byUser?.[userId];
  if (owned && typeof owned.apiKey === "string" && owned.apiKey.trim() !== "") {
    return { mode: "api-key", apiKey: owned.apiKey.trim() };
  }
  if (owned && typeof owned.sessionFile === "string" && owned.sessionFile.trim() !== "") {
    return { mode: "session", sessionFile: owned.sessionFile.trim() };
  }
  throw new Error(`用户 ${userId} 尚未绑定密钥`);
}

async function main() {
  const { command, options } = parseArgs(process.argv.slice(2));
  if (!command || options.help) {
    console.log(USAGE);
    return 0;
  }
  const config = await loadConfig(options.config);

  if (command === "start") {
    const { server } = createProxyServer(config);
    await new Promise((done, fail) => {
      server.once("error", fail);
      server.listen(config.port, config.host, done);
    });
    console.info(JSON.stringify({ at: new Date().toISOString(), event: "proxy.listening", host: config.host, port: config.port, auth: config.auth.mode, tokenRequired: Boolean(config.accessToken) }));
    // 常驻：只有收到信号或服务器关闭才返回，否则 main() 返回后进程会立刻退出。
    for (const signal of ["SIGINT", "SIGTERM"]) {
      process.once(signal, () => {
        console.info(JSON.stringify({ at: new Date().toISOString(), event: "proxy.stopping", signal }));
        server.close(() => process.exit(0));
        setTimeout(() => process.exit(0), 5000).unref();
      });
    }
    await new Promise((done) => server.once("close", done));
    return;
  }

  if (command === "models") {
    const credential = await resolveCredential(credentialForUser(config, options));
    if (options.json) {
      console.log(JSON.stringify(models, null, 2));
      return 0;
    }
    for (const model of models) {
      const thinking = model.reasoning ? `thinking:${model.defaultReasoningEffort ?? "-"}` : "thinking:no";
      console.log(`${model.id}\t${model.name}\tctx=${model.contextWindow}\tmax=${model.maxTokens}\tvision=${model.supportsImages}\t${thinking}`);
    }
    return 0;
  }

  if (command === "login") {
    const userId = typeof options.user === "string" ? options.user.trim() : "";
    if (!userId) throw new Error("缺少 --user <userId>：没有公共密钥，必须指定用户");
    const sessionFile = sessionFileForUser(dirname(config.configPath ?? options.config ?? "."), userId);
    const account = await loginToStore(sessionFile, {
      onAuthUrl: (url, opened) => console.info(`请完成浏览器登录${opened ? "" : "（浏览器未自动打开，请手动访问）"}：${url}`),
    });
    console.info(JSON.stringify({ event: "login.saved", sessionFile, account: account.label }));
    return 0;
  }

  if (command === "whoami") {
    const credential = await resolveCredential(credentialForUser(config, options));
    console.log(JSON.stringify(describeCredential(credential)));
    return 0;
  }

  console.error(`未知命令：${command}\n${USAGE}`);
  return 2;
}

main().then(
  (code) => process.exit(code ?? 0),
  (error) => {
    console.error(`${error.code ?? "error"}: ${error.message}`);
    process.exit(1);
  },
);
