const STYLES = `
.wb-page {
  --wb-ink: #18181b; --wb-muted: #71717a; --wb-soft: #a1a1aa;
  --wb-line: #e4e4e7; --wb-line-soft: #f4f4f5; --wb-surface: #fff; --wb-canvas: #fafafa;
  --wb-accent: #4f46e5; --wb-spring: cubic-bezier(.34, 1.56, .64, 1);
  display: flex; flex-direction: column; gap: 18px; max-width: 820px; padding: 12px 6px 40px;
  font-size: 14px; line-height: 1.55; color: var(--wb-ink); -webkit-font-smoothing: antialiased;
}
.wb-title { margin: 0; font-size: 22px; font-weight: 650; letter-spacing: -0.01em; display: flex; align-items: center; gap: 10px; }
.wb-title::before { content: ""; width: 10px; height: 10px; border-radius: 3px; background: linear-gradient(135deg, #6366f1, #a855f7); box-shadow: 0 0 0 3px rgba(99, 102, 241, .14); }
.wb-subtitle { margin: -10px 0 0; color: var(--wb-muted); font-size: 13px; }
.wb-hint { margin: 0; color: var(--wb-muted); line-height: 1.6; font-size: 13px; }
.wb-card { position: relative; border: 1px solid var(--wb-line); border-radius: 16px; padding: 18px; display: flex; flex-direction: column; gap: 12px; background: var(--wb-surface); box-shadow: 0 1px 2px rgba(24,24,27,.04), 0 18px 32px -28px rgba(24,24,27,.35); transition: box-shadow .35s ease, border-color .35s ease; }
.wb-card:hover { box-shadow: 0 1px 2px rgba(24,24,27,.05), 0 24px 40px -28px rgba(24,24,27,.45); }
.wb-card[hidden], [hidden] { display: none !important; }
.wb-card-head { display: flex; align-items: center; gap: 10px; }
.wb-card-title { margin: 0; font-size: 15px; font-weight: 600; letter-spacing: -0.005em; display: flex; align-items: center; gap: 8px; }
.wb-card-title::before { content: ""; width: 3px; height: 14px; border-radius: 2px; background: var(--wb-accent); }
.wb-card[data-card="status"] .wb-card-title::before { background: #16a34a; }
.wb-card[data-card="models"] .wb-card-title::before { background: #4f46e5; }
.wb-card[data-card="thinking"] .wb-card-title::before { background: #8b5cf6; }
.wb-card[data-card="keys"] .wb-card-title::before { background: #d97706; }
.wb-card[data-card="login"] .wb-card-title::before { background: #0d9488; }
.wb-dot { width: 9px; height: 9px; border-radius: 50%; background: #d4d4d8; box-shadow: 0 0 0 3px rgba(0,0,0,.03); transition: background .3s ease, transform .45s var(--wb-spring); }
.wb-dot[data-state="ok"] { background: #22c55e; animation: wb-breathe 2.4s ease-in-out infinite; }
.wb-dot[data-state="off"] { background: #a1a1aa; transform: scale(.82); }
@keyframes wb-breathe { 0%, 100% { box-shadow: 0 0 0 3px rgba(34,197,94,.18); } 50% { box-shadow: 0 0 0 6px rgba(34,197,94,.06); } }
.wb-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; }
.wb-row > div { min-width: 0; border: 1px solid var(--wb-line-soft); background: var(--wb-canvas); border-radius: 12px; padding: 10px 12px; display: flex; flex-direction: column; gap: 3px; transition: border-color .25s ease, background .25s ease; }
.wb-row > div:hover { border-color: var(--wb-line); background: #fff; }
.wb-label { color: var(--wb-muted); font-size: 12px; }
.wb-value { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; word-break: break-all; font-size: 13px; }
.wb-field { display: flex; flex-direction: column; gap: 6px; }
.wb-input { border: 1px solid var(--wb-line); border-radius: 10px; padding: 9px 12px; font-family: ui-monospace, monospace; font-size: 13px; width: 100%; box-sizing: border-box; background: var(--wb-surface); color: var(--wb-ink); transition: border-color .2s ease, box-shadow .2s ease; }
.wb-input:focus { outline: none; border-color: #a1a1aa; box-shadow: 0 0 0 3px rgba(24,24,27,.07); }
.wb-input::placeholder { color: var(--wb-soft); }
.wb-actions { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.wb-button { border: 1px solid var(--wb-line); border-radius: 10px; padding: 8px 14px; background: var(--wb-surface); cursor: pointer; font-size: 13px; font-weight: 500; color: var(--wb-ink); transition: transform .16s var(--wb-spring), background .2s ease, border-color .2s ease, box-shadow .2s ease; }
.wb-button:hover { background: var(--wb-canvas); border-color: #d4d4d8; }
.wb-button:active { transform: scale(.97); }
.wb-button:focus-visible { outline: 2px solid var(--wb-accent); outline-offset: 2px; }
.wb-button[data-primary="true"] { background: linear-gradient(180deg, #1f1f23, #111114); border-color: #18181b; color: #fff; box-shadow: 0 1px 0 rgba(255,255,255,.12) inset, 0 10px 18px -12px rgba(24,24,27,.7); }
.wb-button[data-primary="true"]:hover { background: linear-gradient(180deg, #27272a, #18181b); }
.wb-button:disabled { opacity: .55; cursor: not-allowed; transform: none; box-shadow: none; }
.wb-page[data-busy="1"] .wb-button[data-primary="true"] { position: relative; overflow: hidden; }
.wb-page[data-busy="1"] .wb-button[data-primary="true"]::after { content: ""; position: absolute; inset: 0; background: linear-gradient(100deg, transparent 20%, rgba(255,255,255,.22) 50%, transparent 80%); transform: translateX(-100%); animation: wb-sweep 1.1s ease-in-out infinite; }
@keyframes wb-sweep { to { transform: translateX(100%); } }
.wb-message { font-size: 13px; }
.wb-message:empty { display: none; }
.wb-message[data-tone] { padding: 8px 11px; border-radius: 10px; border: 1px solid var(--wb-line-soft); background: var(--wb-canvas); animation: wb-rise .25s ease-out; }
.wb-message[data-tone="error"] { color: #b91c1c; background: #fef2f2; border-color: #fecaca; }
.wb-message[data-tone="ok"] { color: #15803d; background: #f0fdf4; border-color: #bbf7d0; }
@keyframes wb-rise { from { opacity: 0; transform: translateY(-3px); } }
.wb-toolbar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.wb-count { color: var(--wb-muted); font-size: 12px; margin-left: auto; font-variant-numeric: tabular-nums; }
.wb-model-list { display: flex; flex-direction: column; max-height: 380px; overflow: auto; border: 1px solid var(--wb-line-soft); border-radius: 12px; }
.wb-model { display: flex; gap: 10px; align-items: center; padding: 9px 12px; border-bottom: 1px solid var(--wb-line-soft); transition: background .2s ease, box-shadow .2s ease; }
.wb-model:last-child { border-bottom: none; }
.wb-model:hover { background: var(--wb-canvas); }
.wb-model:has(input:checked) { background: #f5f3ff; box-shadow: inset 2px 0 0 #6366f1; }
.wb-model-id { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 13px; }
.wb-model-name { color: var(--wb-muted); font-size: 12px; }
.wb-badge { border: 1px solid transparent; background: var(--wb-canvas); border-radius: 999px; padding: 2px 8px; font-size: 11px; color: #52525b; }
.wb-empty { color: var(--wb-muted); font-size: 13px; padding: 18px; text-align: center; border: 1px dashed var(--wb-line); border-radius: 12px; }
.wb-table { display: flex; flex-direction: column; border: 1px solid var(--wb-line-soft); border-radius: 12px; max-height: 420px; overflow: auto; }
.wb-trow { display: grid; grid-template-columns: minmax(160px, 1.2fr) 90px minmax(200px, 2fr) 120px 90px; gap: 8px; align-items: center; padding: 9px 12px; border-bottom: 1px solid var(--wb-line-soft); transition: background .2s ease; }
.wb-trow:last-child { border-bottom: none; }
.wb-trow:not(.wb-thead):hover { background: var(--wb-canvas); }
.wb-thead { background: var(--wb-canvas); font-size: 12px; color: var(--wb-muted); position: sticky; top: 0; z-index: 1; }
.wb-chips { display: flex; gap: 6px; flex-wrap: wrap; }
.wb-chip { display: inline-flex; align-items: center; gap: 4px; border: 1px solid var(--wb-line); border-radius: 999px; padding: 3px 10px; font-size: 12px; cursor: pointer; transition: border-color .2s ease, background .2s ease, transform .16s var(--wb-spring); }
.wb-chip:hover { border-color: #a1a1aa; }
.wb-chip:active { transform: scale(.96); }
.wb-chip[data-on="true"] { border-color: #18181b; background: #f4f4f5; }
.wb-select { border: 1px solid var(--wb-line); border-radius: 10px; padding: 5px 10px; font-size: 12px; background: var(--wb-surface); color: var(--wb-ink); }
.wb-select:focus { outline: none; border-color: #a1a1aa; box-shadow: 0 0 0 3px rgba(24,24,27,.07); }
.wb-mini { border: 1px solid var(--wb-line); border-radius: 10px; padding: 5px 10px; font-size: 12px; background: var(--wb-surface); cursor: pointer; color: var(--wb-ink); transition: border-color .2s ease, background .2s ease, transform .16s var(--wb-spring); }
.wb-mini:hover { background: var(--wb-canvas); }
.wb-mini:active { transform: scale(.96); }
.wb-mini:disabled { opacity: .5; cursor: not-allowed; }
.wb-muted { color: var(--wb-soft); font-size: 12px; }
.wb-models { display: flex; flex-direction: column; gap: 6px; }
.wb-models .wb-model { cursor: default; }
@media (prefers-reduced-motion: reduce) { .wb-card, .wb-button, .wb-chip, .wb-mini, .wb-dot { transition: none; animation: none !important; } }
`;
const text = (tag, className, content) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content !== undefined) node.textContent = content;
  return node;
};

const badges = (model) => {
  const list = [];
  if (model.supportsVision) list.push("视觉");
  if (model.thinking) {
    const levels = model.thinking.levels.length > 0 ? model.thinking.levels.join("/") : "固定";
    list.push(`思考 ${levels}${model.thinking.required ? "（必开）" : ""}`);
  }
  return list;
};

/** 页面上不出现厂商名；要换名字只改这两处。 */
const BRAND = "模型接入";
const PROVIDER = "上游服务";

export default {
  apiVersion: 1,
  module: "workbuddy",
  surfaces: [
    {
      id: "settings",
      slot: "page",
      title: BRAND,
      navigation: { label: BRAND, labelZh: BRAND, icon: "puzzle" },
      mount(root, context) {
        root.replaceChildren();
        const style = document.createElement("style");
        style.textContent = STYLES;
        root.append(style);

        const page = text("div", "wb-page");
        const header = document.createElement("div");
        const title = text("h1", "wb-title", BRAND);
        const headerDot = text("span", "wb-dot");
        headerDot.dataset.state = "idle";
        title.append(headerDot);
        header.append(title);
        header.append(text("p", "wb-subtitle", "凭据、模型与思考档位都在这里管理。改动会先校验再落盘。"));
        page.append(header);

        // —— 状态卡 ——
        const statusCard = text("div", "wb-card");
        statusCard.dataset.card = "status";
        const statusTitle = text("div", "wb-card-head");
        const statusDot = text("span", "wb-dot");
        statusDot.dataset.state = "idle";
        statusTitle.append(text("h2", "wb-card-title", "运行状态"), statusDot);
        statusCard.append(statusTitle);
        const statusRow = text("div", "wb-row");
        statusCard.append(statusRow);
        page.append(statusCard);

        // —— 模型选择卡 ——
        const modelsCard = text("div", "wb-card");
        modelsCard.dataset.card = "models";
        modelsCard.append(text("h2", "wb-card-title", "模型选择"));
        modelsCard.append(text("p", "wb-hint", "停用即从目录移除，直接调用返回 400；保存会同步写回 DeerFlow 配置。"));

        const toolbar = text("div", "wb-toolbar");
        const search = document.createElement("input");
        search.className = "wb-input";
        search.type = "search";
        // 浏览器会把无名的文本框当登录框填账号，这里显式声明用途
        search.name = "wb-model-filter";
        search.autocomplete = "off";
        search.setAttribute("autocapitalize", "off");
        search.setAttribute("autocorrect", "off");
        search.setAttribute("spellcheck", "false");
        search.setAttribute("data-lpignore", "true");
        search.setAttribute("data-1p-ignore", "true");
        search.placeholder = "搜索模型 id 或名称";
        search.style.maxWidth = "260px";
        const selectAll = text("button", "wb-button", "全选");
        const selectNone = text("button", "wb-button", "全不选");
        const saveModels = text("button", "wb-button", "保存并同步");
        saveModels.dataset.primary = "true";
        for (const button of [selectAll, selectNone, saveModels]) button.type = "button";
        const counter = text("span", "wb-count", "已选 0 / 共 0");
        toolbar.append(search, selectAll, selectNone, saveModels, counter);
        modelsCard.append(toolbar);

        const list = text("div", "wb-model-list");
        modelsCard.append(list);
        const modelsMessage = text("div", "wb-message");
        modelsCard.append(modelsMessage);
        page.append(modelsCard);

        // —— 思考强度卡 ——
        const thinkingCard = text("div", "wb-card");
        thinkingCard.dataset.card = "thinking";
        thinkingCard.append(text("h2", "wb-card-title", "思考强度"));
        thinkingCard.append(text("p", "wb-hint", "会话模式优先级高于这里的默认档；保存会同步写回 DeerFlow 配置。"));

        const thinkingToolbar = text("div", "wb-toolbar");
        const globalLabel = text("span", "wb-label", "全局默认档（管理员）");
        const globalSelect = document.createElement("select");
        globalSelect.className = "wb-select";
        const saveThinking = text("button", "wb-button", "保存并同步");
        saveThinking.type = "button";
        saveThinking.dataset.primary = "true";
        const thinkingCounter = text("span", "wb-count", "仅显示已改动项");
        thinkingToolbar.append(globalLabel, globalSelect, saveThinking, thinkingCounter);
        thinkingCard.append(thinkingToolbar);

        const thinkingTable = text("div", "wb-table");
        thinkingCard.append(thinkingTable);
        const thinkingMessage = text("div", "wb-message");
        thinkingCard.append(thinkingMessage);
        page.append(thinkingCard);

        // —— 我的密钥卡 ——
        const keysCard = text("div", "wb-card");
        keysCard.dataset.card = "keys";
        keysCard.append(text("h2", "wb-card-title", "我的密钥"));
        keysCard.append(text("p", "wb-hint", `每人绑定自己的 ${PROVIDER}密钥，密钥只归属个人；页面只显示末 4 位。`));
        const mineLine = text("div", "wb-model", "读取中…");
        const mineInput = document.createElement("input");
        mineInput.type = "password";
        mineInput.className = "wb-input";
        // new-password 才会阻止浏览器填入已保存的登录密码；另外让常见密码管理器跳过
        mineInput.autocomplete = "new-password";
        mineInput.name = "wb-upstream-key";
        mineInput.setAttribute("data-lpignore", "true");
        mineInput.setAttribute("data-1p-ignore", "true");
        mineInput.setAttribute("data-form-type", "other");
        mineInput.setAttribute("spellcheck", "false");
        mineInput.placeholder = `粘贴你的 ${PROVIDER}密钥（cb_… 或 ck_…）`;
        const mineSave = text("button", "wb-button", "保存我的密钥");
        mineSave.type = "button";
        mineSave.dataset.primary = "true";
        const mineDelete = text("button", "wb-mini", "删除我的密钥");
        mineDelete.type = "button";
        const mineTools = text("div", "wb-toolbar");
        mineTools.append(mineInput, mineSave, mineDelete);
        const keysMessage = text("div", "wb-message");
        const adminBox = text("div", "wb-models");
        keysCard.append(mineLine, mineTools, keysMessage, adminBox);
        page.append(keysCard);

        // —— 账号登录卡 ——
        const loginCard = text("div", "wb-card");
        loginCard.dataset.card = "login";
        loginCard.append(text("h2", "wb-card-title", `我的 ${PROVIDER}账号（令牌登录）`));
        loginCard.append(text("p", "wb-hint", "登录只影响你自己的请求；已经填了 Key 时以 Key 为准。"));
        const loginLine = text("div", "wb-model", "未登录");
        const loginStart = text("button", "wb-button", "用浏览器登录");
        loginStart.type = "button";
        loginStart.dataset.primary = "true";
        const loginLogout = text("button", "wb-mini", "退出登录");
        loginLogout.type = "button";
        const loginUrlBox = text("div", "wb-message", "");
        const loginTools = text("div", "wb-toolbar");
        loginTools.append(loginStart, loginLogout);
        loginCard.append(loginLine, loginTools, loginUrlBox);
        loginCard.hidden = true;
        page.append(loginCard);

        // —— 运行状态卡的工具栏（原「API Key」卡已并入「我的密钥」）——
        const refreshButton = text("button", "wb-button", "刷新状态");
        const testButton = text("button", "wb-button", "测试连接");
        for (const button of [refreshButton, testButton]) button.type = "button";
        const statusTools = text("div", "wb-actions");
        statusTools.append(refreshButton, testButton);
        const message = text("div", "wb-message");
        statusCard.append(statusTools, message);
        modelsCard.hidden = true;
        thinkingCard.hidden = true;
        root.append(page);

        let disposed = false;
        let state = { models: [], selected: new Set(), filter: "" };

        const busy = (value) => {
          for (const button of [refreshButton, testButton, selectAll, selectNone, saveModels, saveThinking]) button.disabled = value;
          page.dataset.busy = value ? "1" : "0";
        };
        const say = (target, tone, value) => {
          target.dataset.tone = tone;
          target.textContent = value;
        };
        const row = (labelText, valueText) => {
          const wrapper = document.createElement("div");
          wrapper.append(text("div", "wb-label", labelText));
          wrapper.append(text("div", "wb-value", valueText));
          return wrapper;
        };
        const call = async (action, payload) => {
          busy(true);
          try {
            return await context.callBackend(action, payload ?? {});
          } finally {
            if (!disposed) busy(false);
          }
        };

        const CREDENTIAL_SOURCE_LABEL = {
          user: "你自己的 Key",
          "user-session": "你自己的登录会话",
          none: "无可用凭据",
        };

        const renderStatus = (data) => {
          statusRow.replaceChildren();
          const healthy = Boolean(data?.ok) && !data?.credentialError;
          statusDot.dataset.state = healthy ? "ok" : "off";
          headerDot.dataset.state = healthy ? "ok" : "off";
          if (!data?.ok) {
            statusRow.append(row("状态", data?.message ?? "反代不可用"));
            return;
          }
          const credential = data.credential ?? {};
          const selection = data.models ? `${data.models.count} / ${data.models.total ?? data.models.count}` : "尚未拉取";
          const sourceLabel = CREDENTIAL_SOURCE_LABEL[credential.source] ?? String(credential.source ?? credential.kind ?? "未知");
          statusRow.append(row("凭据来源", sourceLabel));
          statusRow.append(row("密钥指纹", String(credential.fingerprint ?? "-")));
          if (data.credentialError) {
            const problem = text("div", "wb-message");
            problem.dataset.tone = "error";
            problem.textContent = `凭据问题：${String(data.credentialError)}`;
            statusRow.append(problem);
          }
          statusRow.append(row("已启用模型", selection));
          statusRow.append(row("超时", `流空闲 ${Math.round((data.limits?.streamIdleTimeoutMs ?? 0) / 1000)}s / 响应 ${Math.round((data.limits?.responseTimeoutMs ?? 0) / 1000)}s`));
        };

        const renderModels = () => {
          const keyword = state.filter.trim().toLowerCase();
          const visible = state.models.filter((model) => !keyword || model.id.toLowerCase().includes(keyword) || String(model.name ?? "").toLowerCase().includes(keyword));
          list.replaceChildren();
          if (visible.length === 0) {
            list.append(text("div", "wb-empty", state.models.length === 0 ? "还没有加载模型目录" : "没有匹配的模型"));
          }
          for (const model of visible) {
            const line = text("label", "wb-model");
            const box = document.createElement("input");
            box.type = "checkbox";
            box.checked = state.selected.has(model.id);
            box.addEventListener("change", () => {
              if (box.checked) state.selected.add(model.id);
              else state.selected.delete(model.id);
              updateCounter();
            });
            line.append(box, text("span", "wb-model-id", model.id));
            line.append(text("span", "wb-model-name", String(model.name ?? "")));
            for (const badge of badges(model)) line.append(text("span", "wb-badge", badge));
            list.append(line);
          }
          updateCounter();
        };

        const updateCounter = () => {
          counter.textContent = `已选 ${state.selected.size} / 共 ${state.models.length}`;
        };

        const loadModels = async () => {
          try {
            const data = await call("models");
            if (disposed) return;
            if (!data?.ok) {
              say(modelsMessage, "error", data?.message ?? "加载模型目录失败");
              return;
            }
            state.models = data.models ?? [];
            state.selected = new Set(state.models.filter((model) => model.enabled).map((model) => model.id));
            renderModels();
            say(modelsMessage, "ok", `目录共 ${state.models.length} 个模型，当前启用 ${state.selected.size} 个`);
          } catch (error) {
            if (!disposed) say(modelsMessage, "error", `加载模型目录失败：${error?.message ?? error}`);
          }
        };

        const toggleVisible = (checked) => {
          const keyword = state.filter.trim().toLowerCase();
          for (const model of state.models) {
            const matches = !keyword || model.id.toLowerCase().includes(keyword) || String(model.name ?? "").toLowerCase().includes(keyword);
            if (!matches) continue;
            if (checked) state.selected.add(model.id);
            else state.selected.delete(model.id);
          }
          renderModels();
        };

        const saveSelection = async () => {
          try {
            const data = await call("set_models", { enabled: [...state.selected] });
            if (disposed) return;
            if (data?.ok) {
              say(modelsMessage, "ok", data.message ?? "已保存");
              await loadModels();
              await refresh();
            } else {
              say(modelsMessage, "error", data?.message ?? "保存失败");
            }
          } catch (error) {
            if (!disposed) say(modelsMessage, "error", `保存失败：${error?.message ?? error}`);
          }
        };

        const refresh = async () => {
          try {
            const data = await call("status");
            if (disposed) return;
            renderStatus(data);
          } catch (error) {
            if (!disposed) say(message, "error", `读取状态失败：${error?.message ?? error}`);
          }
        };
        const testConnection = async () => {
          try {
            const data = await call("test");
            if (disposed) return;
            say(message, data?.ok ? "ok" : "error", data?.message ?? (data?.ok ? "正常" : "失败"));
          } catch (error) {
            if (!disposed) say(message, "error", `测试失败：${error?.message ?? error}`);
          }
        };
        let thinking = { global: { levels: [], default: null }, rows: [] };

        const renderThinking = () => {
          thinkingTable.replaceChildren();
          const head = text("div", "wb-trow wb-thead");
          head.append(text("span", "", "模型"), text("span", "", "来源"), text("span", "", "允许档位"), text("span", "", "默认档"), text("span", "", ""));
          thinkingTable.append(head);

          if (thinking.rows.length === 0) {
            thinkingTable.append(text("div", "wb-empty", "还没有加载思考设置（反代需支持 /admin/thinking）"));
            return;
          }

          for (const row of thinking.rows) {
            const line = text("div", "wb-trow");
            line.append(text("span", "wb-model-id", row.id));
            const source = row.restore ? "待恢复" : row.dirty ? "已修改" : row.source;
            line.append(text("span", "wb-badge", source));

            const chips = text("div", "wb-chips");
            const allLevels = Array.from(new Set([...row.upstreamLevels, ...row.levels, ...thinking.global.levels]));
            for (const level of allLevels) {
              const chip = document.createElement("label");
              chip.className = "wb-chip";
              chip.dataset.on = row.levels.includes(level) ? "true" : "false";
              const box = document.createElement("input");
              box.type = "checkbox";
              box.checked = row.levels.includes(level);
              box.addEventListener("change", () => {
                const next = new Set(row.levels);
                if (box.checked) next.add(level);
                else next.delete(level);
                if (next.size === 0) {
                  box.checked = true;
                  say(thinkingMessage, "error", "每个模型至少要保留一个档位");
                  return;
                }
                row.levels = [...next];
                if (!row.levels.includes(row.default)) row.default = row.levels[0];
                row.dirty = true;
                row.restore = false;
                renderThinking();
              });
              chip.append(box, document.createTextNode(level));
              chips.append(chip);
            }
            line.append(chips);

            const defaultSelect = document.createElement("select");
            defaultSelect.className = "wb-select";
            for (const level of row.levels) {
              const option = document.createElement("option");
              option.value = level;
              option.textContent = level;
              option.selected = level === row.default;
              defaultSelect.append(option);
            }
            defaultSelect.addEventListener("change", () => {
              row.default = defaultSelect.value;
              row.dirty = true;
              row.restore = false;
              renderThinking();
            });
            line.append(defaultSelect);

            const restoreButton = text("button", "wb-mini", "恢复上游");
            restoreButton.type = "button";
            restoreButton.disabled = row.source !== "override" && !row.dirty;
            restoreButton.addEventListener("click", () => {
              row.restore = true;
              row.dirty = false;
              row.levels = [...row.upstreamLevels.length ? row.upstreamLevels : thinking.global.levels];
              row.default = row.levels[0] ?? null;
              renderThinking();
            });
            line.append(restoreButton);

            thinkingTable.append(line);
          }
        };

        const applyThinkingState = (data) => {
          const previous = new Map(thinking.rows.map((row) => [row.id, row]));
          thinking = {
            global: data.global ?? { levels: [], default: null },
            rows: (data.models ?? []).map((model) => {
              const before = previous.get(model.id);
              const keepEdits = before && (before.dirty || before.restore);
              return {
                id: model.id,
                required: model.required,
                source: model.source,
                upstreamLevels: model.upstreamLevels ?? [],
                levels: keepEdits ? before.levels : [...model.effectiveLevels],
                default: keepEdits ? before.default : model.default ?? model.effectiveLevels[0] ?? null,
                dirty: keepEdits ? before.dirty : false,
                restore: keepEdits ? before.restore : false,
              };
            }),
          };
          globalSelect.replaceChildren();
          const levels = thinking.global.levels.length > 0 ? thinking.global.levels : ["minimal", "low", "medium", "high"];
          for (const level of levels) {
            const option = document.createElement("option");
            option.value = level;
            option.textContent = level;
            option.selected = level === thinking.global.default;
            globalSelect.append(option);
          }
          renderThinking();
        };

        const loadThinking = async () => {
          try {
            const data = await call("thinking");
            if (disposed) return;
            if (!data?.ok) {
              thinkingTable.replaceChildren(text("div", "wb-empty", data?.message ?? "读取思考设置失败"));
              saveThinking.disabled = true;
              return;
            }
            applyThinkingState(data);
            say(thinkingMessage, "ok", `共 ${thinking.rows.length} 个模型，全局默认 ${thinking.global.default ?? "未设置"}`);
          } catch (error) {
            if (!disposed) say(thinkingMessage, "error", `读取思考设置失败：${error?.message ?? error}`);
          }
        };

        const submitThinking = async () => {
          const models = {};
          for (const row of thinking.rows) {
            if (row.restore) models[row.id] = null;
            else if (row.dirty) models[row.id] = { levels: row.levels, default: row.default };
          }
          const payload = {};
          if (globalSelect.value && globalSelect.value !== thinking.global.default) payload.default = globalSelect.value;
          if (Object.keys(models).length > 0) payload.models = models;
          if (!payload.default && !payload.models) {
            say(thinkingMessage, "ok", "没有改动");
            return;
          }
          try {
            const data = await call("set_thinking", payload);
            if (disposed) return;
            if (!data?.ok) {
              say(thinkingMessage, "error", data?.message ?? "保存失败");
              return;
            }
            applyThinkingState(data);
            say(thinkingMessage, "ok", data.message ?? "已保存");
            await loadModels();
            await refresh();
          } catch (error) {
            if (!disposed) say(thinkingMessage, "error", `保存失败：${error?.message ?? error}`);
          }
        };

        let keyState = { isAdmin: false, mine: null, users: [], myUserId: "" };

        const applyAdminVisibility = () => {
          // 这两块是全局配置，只有管理员可见可改；普通用户仍可在会话里选模型/切档位
          modelsCard.hidden = !keyState.isAdmin;
          thinkingCard.hidden = !keyState.isAdmin;
        };

        const renderKeys = () => {
          mineLine.textContent = keyState.mine
            ? `已绑定：${keyState.mine.fingerprint}${keyState.mine.label ? `（${keyState.mine.label}）` : ""}`
            : "未绑定（需先绑定自己的密钥）";
          mineDelete.disabled = !keyState.mine;
          adminBox.replaceChildren();
          if (!keyState.isAdmin) return;
          const title = text("p", "wb-hint", "管理员视图：以下为全部用户的密钥（只显示指纹）");
          adminBox.append(title);
          if (keyState.users.length === 0) adminBox.append(text("div", "wb-empty", "暂无用户密钥"));
          for (const user of keyState.users) {
            adminBox.append(text("div", "wb-model", `${user.userId} · ${user.fingerprint}${user.label ? `（${user.label}）` : ""}`));
          }
        };

        const loadKeys = async () => {
          try {
            const data = await call("keys");
            if (disposed) return;
            if (!data?.ok) {
              mineLine.textContent = data?.message ?? "读取密钥状态失败";
              mineSave.disabled = true;
              return;
            }
            keyState = { ...keyState, ...data, users: data.users ?? [], mine: data.mine ?? null };
            loginCard.hidden = !keyState.myUserId;
            applyAdminVisibility();
            renderKeys();
          } catch (error) {
            if (!disposed) mineLine.textContent = `读取密钥状态失败：${error?.message ?? error}`;
          }
        };

        const submitMine = async (value) => {
          try {
            const data = await call("set_key", value === null ? { apiKey: null } : { apiKey: value });
            if (disposed) return;
            if (!data?.ok) {
              say(keysMessage, "error", data?.message ?? "保存失败");
              return;
            }
            mineInput.value = "";
            keyState = { ...keyState, ...data, users: data.users ?? keyState.users, mine: data.mine ?? null };
            renderKeys();
            say(keysMessage, "ok", data.message ?? "已保存");
          } catch (error) {
            if (!disposed) say(keysMessage, "error", `保存失败：${error?.message ?? error}`);
          }
        };

        let loginTimer = null;

        const stopLoginPolling = () => {
          if (loginTimer) clearInterval(loginTimer);
          loginTimer = null;
        };

        const renderLogin = (status, account) => {
          loginLine.textContent = status === "ok" && account
            ? `已登录：${account.label ?? account.id}`
            : status === "pending"
              ? "等待授权…（在浏览器里完成登录）"
              : status === "expired"
                ? "登录链接已过期，请重新发起"
                : "未登录";
          loginLogout.disabled = status !== "ok";
        };

        const pollLogin = async () => {
          try {
            const data = await call("login_status");
            if (disposed) return stopLoginPolling();
            if (!data?.ok) {
              say(loginUrlBox, "error", data?.message ?? "读取登录状态失败");
              return stopLoginPolling();
            }
            renderLogin(data.status, data.account);
            if (data.status !== "pending") {
              stopLoginPolling();
              loginUrlBox.replaceChildren();
              if (data.status === "ok") {
                say(loginUrlBox, "ok", "登录成功，模型列表已同步");
                await loadModels();
                await loadKeys();
                await refresh();
              }
            }
          } catch (error) {
            say(loginUrlBox, "error", `读取登录状态失败：${error?.message ?? error}`);
            stopLoginPolling();
          }
        };

        const startLogin = async () => {
          try {
            const data = await call("login_start");
            if (disposed) return;
            if (!data?.ok) {
              say(loginUrlBox, "error", data?.message ?? "发起登录失败");
              return;
            }
            loginLine.textContent = "等待授权…";
            loginUrlBox.replaceChildren();
            const link = document.createElement("a");
            link.href = data.authUrl;
            link.target = "_blank";
            link.rel = "noreferrer";
            link.textContent = data.authUrl;
            link.style.wordBreak = "break-all";
            loginUrlBox.append(document.createTextNode("在浏览器打开："), link);
            stopLoginPolling();
            loginTimer = setInterval(() => void pollLogin(), 3000);
          } catch (error) {
            say(loginUrlBox, "error", `发起登录失败：${error?.message ?? error}`);
          }
        };

        const onSearch = () => {
          state.filter = search.value;
          renderModels();
        };

        search.addEventListener("input", onSearch);
        selectAll.addEventListener("click", () => toggleVisible(true));
        selectNone.addEventListener("click", () => toggleVisible(false));
        saveModels.addEventListener("click", saveSelection);
        refreshButton.addEventListener("click", refresh);
        testButton.addEventListener("click", testConnection);

        saveThinking.addEventListener("click", submitThinking);
        mineSave.addEventListener("click", () => {
          if (!mineInput.value.trim()) {
            say(keysMessage, "error", `请先粘贴你的 ${PROVIDER}密钥`);
            return;
          }
          void submitMine(mineInput.value.trim());
        });
        mineDelete.addEventListener("click", () => void submitMine(null));
        loginStart.addEventListener("click", startLogin);
        loginLogout.addEventListener("click", async () => {
          const data = await call("login_logout");
          if (disposed) return;
          if (!data?.ok) {
            say(loginUrlBox, "error", data?.message ?? "退出登录失败");
            return;
          }
          renderLogin("idle");
          say(loginUrlBox, "ok", data.message ?? "已退出登录");
          await loadModels();
          await loadKeys();
        });

        void refresh();
        void loadModels();
        void loadThinking();
        void loadKeys();
        void (async () => {
          try {
            const data = await call("login_status");
            if (disposed || !data?.ok) return;
            renderLogin(data.status, data.account);
          } catch {
            loginCard.hidden = true;
          }
        })();

        return {
          dispose() {
            disposed = true;
            search.removeEventListener("input", onSearch);
            refreshButton.removeEventListener("click", refresh);
            testButton.removeEventListener("click", testConnection);
            saveModels.removeEventListener("click", saveSelection);
            saveThinking.removeEventListener("click", submitThinking);
            stopLoginPolling();
            root.replaceChildren();
          },
        };
      },
    },
  ],
};
