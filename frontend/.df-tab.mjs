import fs from "node:fs";
import { chromium } from "@playwright/test";

const OUT = "/mnt/d/01code/.workbuddy/tmp/deerflow/shots";
const BASE = process.env.DF_BASE || "http://localhost:2026";
fs.mkdirSync(OUT, { recursive: true });
const log = [];
const P = (...a) => { const s = a.join(" "); log.push(s); console.log(s); };
const KILL = `*,*::before,*::after{animation:none!important;transition:none!important;}`;

const browser = await chromium.launch({
  channel: "chrome", headless: true,
  args: ["--no-sandbox", "--disable-dev-shm-usage", "--hide-scrollbars"],
});
const ctx = await browser.newContext({ viewport: { width: 1280, height: 720 }, reducedMotion: "reduce" });
await ctx.addInitScript((css) => {
  const put = () => { const s = document.createElement("style"); s.textContent = css; (document.head || document.documentElement).appendChild(s); };
  if (document.head) put(); else document.addEventListener("DOMContentLoaded", put);
}, KILL);
const page = await ctx.newPage();
const bad = [];
page.on("response", (r) => { if (r.status() >= 400) bad.push(r.status() + " " + r.url().replace(BASE, "")); });

async function shot(name, clip) {
  const cdp = await ctx.newCDPSession(page);
  const opts = { format: "png", captureBeyondViewport: false, fromSurface: true };
  if (clip) opts.clip = { ...clip, scale: 1 };
  const { data } = await cdp.send("Page.captureScreenshot", opts);
  fs.writeFileSync(`${OUT}/${name}.png`, Buffer.from(data, "base64"));
  P(`   shot -> ${name}.png`);
  await cdp.detach().catch(() => {});
}

P("== 1) 打开登录页（同源，看背景 mask + favicon 引用）==");
await page.goto(`${BASE}/login`, { waitUntil: "domcontentloaded", timeout: 180000 });
await page.waitForSelector('input[type="email"]', { timeout: 120000 }).catch(() => P("   (表单未出现)"));
await page.waitForTimeout(6000);

P("== 2) 探测 HTML 侧 icon 声明 ==");
const meta = await page.evaluate(() => {
  const links = [...document.querySelectorAll('link[rel]')].map((l) => ({
    rel: l.getAttribute("rel"), href: l.getAttribute("href"), sizes: l.getAttribute("sizes"), type: l.getAttribute("type"),
  })).filter((l) => /icon|manifest/i.test(l.rel || ""));
  return { title: document.title, iconLinks: links };
});
P("   title:", meta.title);
P("   icon links:", JSON.stringify(meta.iconLinks));

P("== 3) 硬判据：浏览器能否解码 favicon.ico（PNG-in-ICO 兼容性）==");
const decode = await page.evaluate(async () => {
  const load = (src) => new Promise((res) => {
    const i = new Image();
    i.onload = () => res({ src, ok: true, w: i.naturalWidth, h: i.naturalHeight });
    i.onerror = () => res({ src, ok: false, w: 0, h: 0 });
    i.src = src;
  });
  const out = [];
  for (const s of ["/favicon.ico", "/apple-icon.png", "/images/bangqi-mark.png"]) out.push(await load(s));
  return out;
});
for (const d of decode) P(`   ${d.ok ? "OK  " : "FAIL"} ${d.src}  ${d.w}x${d.h}`);
P("   [断言] /favicon.ico 被浏览器成功解码:", decode[0].ok ? "PASS" : "FAIL");

P("== 4) 截图登录页（背景 mask 应为 BQ）==");
await shot("40-login-bq-mask");

P("== 5) 注入模拟浏览器标签栏（用真实 /favicon.ico 渲染）==");
await page.evaluate(() => {
  const old = document.getElementById("__tabpreview"); if (old) old.remove();
  const bar = document.createElement("div");
  bar.id = "__tabpreview";
  bar.style.cssText = "position:fixed;left:0;top:0;width:100%;height:210px;z-index:2147483647;background:#dee1e6;font-family:system-ui,'Segoe UI',sans-serif;box-shadow:0 4px 18px rgba(0,0,0,.25);";
  const tabs = document.createElement("div");
  tabs.style.cssText = "display:flex;align-items:flex-end;gap:6px;padding:12px 12px 0 12px;height:46px;box-sizing:border-box;";
  const mkTab = (active, title) => {
    const t = document.createElement("div");
    t.style.cssText = `display:flex;align-items:center;gap:7px;width:180px;height:34px;padding:0 10px;box-sizing:border-box;border-radius:9px 9px 0 0;font-size:12.5px;color:${active ? "#202124" : "#5f6368"};background:${active ? "#fff" : "transparent"};`;
    const i = document.createElement("img");
    i.src = "/favicon.ico"; i.width = 16; i.height = 16; i.style.cssText = "display:block;flex:0 0 16px;";
    const sp = document.createElement("span");
    sp.textContent = title; sp.style.cssText = "overflow:hidden;text-overflow:ellipsis;white-space:nowrap;";
    t.append(i, sp); return t;
  };
  tabs.append(mkTab(true, "磅旗科技"), mkTab(false, "后台 - 磅旗科技"));
  const row = document.createElement("div");
  row.style.cssText = "display:flex;align-items:center;gap:26px;padding:14px 20px;background:#fff;";
  row.innerHTML = '<span style="font-size:12px;color:#5f6368">实际渲染尺寸：</span>';
  for (const s of [16, 32, 48, 64]) {
    const cell = document.createElement("div");
    cell.style.cssText = "display:flex;flex-direction:column;align-items:center;gap:6px;";
    const i = document.createElement("img");
    i.src = "/favicon.ico"; i.width = s; i.height = s; i.style.cssText = "display:block;border:1px solid #eee;border-radius:4px;";
    const l = document.createElement("span");
    l.textContent = s + "px"; l.style.cssText = "font-size:11px;color:#80868b;";
    cell.append(i, l); row.append(cell);
  }
  const pl = document.createElement("div");
  pl.style.cssText = "display:flex;align-items:center;gap:8px;margin-left:auto;font-size:12px;color:#5f6368;";
  pl.innerHTML = '<img src="/apple-icon.png" width="42" height="42" style="display:block;border-radius:9px;box-shadow:0 1px 3px rgba(0,0,0,.2)"><span>iOS 主屏<br>(apple-icon 180)</span>';
  row.append(pl);
  bar.append(tabs, row);
  document.body.append(bar);
  window.scrollTo(0, 0);
});
await page.waitForTimeout(2500);
const rendered = await page.evaluate(() => {
  const imgs = [...document.querySelectorAll('#__tabpreview img')];
  return imgs.map((i) => ({ w: i.width, ok: i.complete && i.naturalWidth > 0 }));
});
P("   预览条内 img 渲染:", JSON.stringify(rendered));
P("   [断言] 全部 img 渲染成功:", rendered.every((r) => r.ok) ? "PASS" : "FAIL");
await shot("41-tab-favicon-preview", { x: 0, y: 0, width: 1280, height: 210 });

P("== 6) 错误响应 ==");
P("   >=400 响应:", bad.length ? bad.slice(0, 10).join(" | ") : "(无)");
P("   [断言] 无 4xx/5xx:", bad.length === 0 ? "PASS" : "FAIL");

fs.writeFileSync(`${OUT}/favicon-verify.log`, log.join("\n"));
await browser.close();
P("== done ==");
