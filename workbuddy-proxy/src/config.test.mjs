import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { loadConfig } from "../src/proxy/config.js";

async function writeConfig(content) {
  const dir = await mkdtemp(join(tmpdir(), "wb-config-"));
  const path = join(dir, "config.json");
  await writeFile(path, JSON.stringify(content), "utf8");
  return path;
}

test("默认值为 null 时，配置文件里的数组不会让合并崩溃", async () => {
  const path = await writeConfig({ models: { enabled: ["a", "b"] } });
  const config = await loadConfig(path);
  assert.deepEqual(config.models.enabled, ["a", "b"]);
  assert.equal(config.models.whitelist, null, "未指定的默认值保持 null");
  assert.equal(config.port, 8520);
  assert.equal(config.configPath, path);
});

test("嵌套对象按字段合并，数组整体替换", async () => {
  const path = await writeConfig({ upstream: { rewrite: { brands: ["DeerFlow"] } }, models: { hide: ["x"] } });
  const config = await loadConfig(path);
  assert.deepEqual(config.upstream.rewrite.brands, ["DeerFlow"]);
  assert.equal(config.upstream.rewrite.enabled, true, "未覆盖的字段保留默认");
  assert.deepEqual(config.models.hide, ["x"]);
  assert.deepEqual(config.models.add, [], "数组默认值不被污染");
});

test("空 enabled 数组表示全部停用（不能被默认值吞掉）", async () => {
  const path = await writeConfig({ models: { enabled: [] } });
  const config = await loadConfig(path);
  assert.deepEqual(config.models.enabled, []);
});

test("端口非法时拒绝启动", async () => {
  const path = await writeConfig({ port: 70000 });
  await assert.rejects(() => loadConfig(path), (error) => error.code === "config_invalid");
});

test("监听非回环地址但没有令牌时拒绝启动", async () => {
  const path = await writeConfig({ host: "0.0.0.0" });
  await assert.rejects(() => loadConfig(path), (error) => error.code === "config_invalid");
});

test("配置文件不存在时报可读错误", async () => {
  await assert.rejects(() => loadConfig(join(tmpdir(), "wb-missing-config.json")), (error) => error.code === "config_invalid");
});
