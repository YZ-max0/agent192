const STYLES = `
.wb-page { display: flex; flex-direction: column; gap: 20px; max-width: 760px; padding: 8px 4px 32px; font-size: 14px; }
.wb-title { margin: 0; font-size: 20px; font-weight: 600; }
.wb-hint { margin: 0; color: #71717a; line-height: 1.6; }
.wb-card { border: 1px solid #e4e4e7; border-radius: 12px; padding: 16px; display: flex; flex-direction: column; gap: 12px; background: #fff; }
.wb-card-title { margin: 0; font-size: 15px; font-weight: 600; }
.wb-row { display: flex; gap: 12px; flex-wrap: wrap; }
.wb-row > div { min-width: 180px; }
.wb-label { color: #71717a; font-size: 12px; }
.wb-value { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; word-break: break-all; }
.wb-field { display: flex; flex-direction: column; gap: 6px; }
.wb-input { border: 1px solid #d4d4d8; border-radius: 8px; padding: 8px 10px; font-family: ui-monospace, monospace; font-size: 13px; width: 100%; box-sizing: border-box; }
.wb-actions { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.wb-button { border: 1px solid #d4d4d8; border-radius: 8px; padding: 8px 14px; background: #fff; cursor: pointer; font-size: 13px; }
.wb-button[data-primary="true"] { background: #18181b; border-color: #18181b; color: #fff; }
.wb-button:disabled { opacity: .55; cursor: not-allowed; }
.wb-message { font-size: 13px; min-height: 20px; }
.wb-message[data-tone="error"] { color: #b91c1c; }
.wb-message[data-tone="ok"] { color: #15803d; }
.wb-toolbar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.wb-count { color: #71717a; font-size: 12px; margin-left: auto; }
.wb-model-list { display: flex; flex-direction: column; max-height: 380px; overflow: auto; border: 1px solid #f4f4f5; border-radius: 8px; }
.wb-model { display: flex; gap: 10px; align-items: center; padding: 8px 10px; border-bottom: 1px solid #f4f4f5; }
.wb-model:last-child { border-bottom: none; }
.wb-model-id { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 13px; }
.wb-model-name { color: #71717a; font-size: 12px; }
.wb-badge { border: 1px solid #e4e4e7; border-radius: 999px; padding: 1px 8px; font-size: 11px; color: #52525b; }
.wb-empty { color: #71717a; font-size: 13px; padding: 12px; }
.wb-table { display: flex; flex-direction: column; border: 1px solid #f4f4f5; border-radius: 8px; max-height: 420px; overflow: auto; }
.wb-trow { display: grid; grid-template-columns: minmax(160px, 1.2fr) 90px minmax(200px, 2fr) 120px 90px; gap: 8px; align-items: center; padding: 8px 10px; border-bottom: 1px solid #f4f4f5; }
.wb-trow:last-child { border-bottom: none; }
.wb-thead { background: #fafafa; font-size: 12px; color: #71717a; }
.wb-chips { display: flex; gap: 6px; flex-wrap: wrap; }
.wb-chip { display: inline-flex; align-items: center; gap: 4px; border: 1px solid #e4e4e7; border-radius: 999px; padding: 2px 8px; font-size: 12px; cursor: pointer; }
.wb-chip[data-on="true"] { border-color: #18181b; background: #f4f4f5; }
.wb-select { border: 1px solid #d4d4d8; border-radius: 8px; padding: 4px 8px; font-size: 12px; background: #fff; }
.wb-mini { border: 1px solid #d4d4d8; border-radius: 8px; padding: 4px 8px; font-size: 12px; background: #fff; cursor: pointer; }
.wb-muted { color: #a1a1aa; font-size: 12px; }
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

export default {
  apiVersion: 1,
  module: "workbuddy",
  surfaces: [
    {
      id: "settings",
      slot: "page",
      title: "WorkBuddy",
      navigation: { label: "WorkBuddy", labelZh: "WorkBuddy", icon: "puzzle" },
      mount(root, context) {
        root.replaceChildren();
        const style = document.createElement("style");
        style.textContent = STYLES;
        root.append(style);

        const page = text("div", "wb-page");
        page.append(text("h1", "wb-title", "WorkBuddy"));
        page.append(text("p", "wb-hint", "这里维护反代的 API Key，并决定在线模型里哪些允许被使用。改动都走反代的管理接口：保存前先验证，通过才落盘并热生效，无需重启任何服务。"));

        // —— 状态卡 ——
        const statusCard = text("div", "wb-card");
        statusCard.append(text("h2", "wb-card-title", "运行状态"));
        const statusRow = text("div", "wb-row");
        statusCard.append(statusRow);
        page.append(statusCard);

        // —— 模型选择卡 ——
        const modelsCard = text("div", "wb-card");
        modelsCard.append(text("h2", "wb-card-title", "模型选择"));
        modelsCard.append(text("p", "wb-hint", "被停用的模型会从反代目录里移除：DeerFlow 不再显示，直接调用也会返回 400。保存后自动重写 DeerFlow 的 config.yaml（热加载生效）。"));

        const toolbar = text("div", "wb-toolbar");
        const search = document.createElement("input");
        search.className = "wb-input";
        search.type = "search";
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
        thinkingCard.append(text("h2", "wb-card-title", "思考强度"));
        thinkingCard.append(text("p", "wb-hint", "上游只有收到 reasoning_effort 才把思考放进独立通道。这里决定每个模型允许哪些档、默认哪档；会话里的模式选择（flash/thinking/pro/ultra）优先级更高。保存后会同步写回 DeerFlow 的 config.yaml。"));

        const thinkingToolbar = text("div", "wb-toolbar");
        const globalLabel = text("span", "wb-label", "全局默认档");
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
        keysCard.append(text("h2", "wb-card-title", "我的密钥"));
        keysCard.append(text("p", "wb-hint", "每个用户使用自己的 WorkBuddy Key。未绑定时按反代配置回落公共 Key；密钥只保存在反代，页面只显示末 4 位。"));
        const mineLine = text("div", "wb-model", "读取中…");
        const mineInput = document.createElement("input");
        mineInput.type = "password";
        mineInput.className = "wb-input";
        mineInput.placeholder = "粘贴你的 WorkBuddy Key（cb_… 或 ck_…）";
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

        // —— Key 卡 ——
        const keyCard = text("div", "wb-card");
        keyCard.append(text("h2", "wb-card-title", "API Key"));
        const field = text("div", "wb-field");
        const label = text("label", "wb-label", "WorkBuddy API Key");
        const input = document.createElement("input");
        input.className = "wb-input";
        input.type = "password";
        input.autocomplete = "off";
        input.placeholder = "ck_...（留空则不改动）";
        field.append(label, input);
        keyCard.append(field);

        const actions = text("div", "wb-actions");
        const refreshButton = text("button", "wb-button", "刷新状态");
        const testButton = text("button", "wb-button", "测试连接");
        const saveButton = text("button", "wb-button", "保存并热切换");
        saveButton.dataset.primary = "true";
        for (const button of [refreshButton, testButton, saveButton]) {
          button.type = "button";
          actions.append(button);
        }
        keyCard.append(actions);
        const message = text("div", "wb-message");
        keyCard.append(message);
        page.append(keyCard);
        root.append(page);

        let disposed = false;
        let state = { models: [], selected: new Set(), filter: "" };

        const busy = (value) => {
          for (const button of [refreshButton, testButton, saveButton, selectAll, selectNone, saveModels, saveThinking]) button.disabled = value;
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

        const renderStatus = (data) => {
          statusRow.replaceChildren();
          if (!data?.ok) {
            statusRow.append(row("状态", data?.message ?? "反代不可用"));
            return;
          }
          const credential = data.credential ?? {};
          const selection = data.models ? `${data.models.count} / ${data.models.total ?? data.models.count}` : "尚未拉取";
          statusRow.append(row("凭据来源", String(credential.source ?? credential.kind ?? "未知")));
          statusRow.append(row("密钥指纹", String(credential.fingerprint ?? "-")));
          statusRow.append(row("已启用模型", selection));
          statusRow.append(row("配置文件", String(data.configPath ?? "-")));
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
        const saveKey = async () => {
          const apiKey = input.value.trim();
          if (!apiKey) {
            say(message, "error", "请先填入新的 API Key");
            return;
          }
          try {
            const data = await call("save_key", { apiKey });
            if (disposed) return;
            if (data?.ok) {
              input.value = "";
              say(message, "ok", data.message ?? "已保存");
              await refresh();
              await loadModels();
            } else {
              say(message, "error", data?.message ?? "保存失败");
            }
          } catch (error) {
            if (!disposed) say(message, "error", `保存失败：${error?.message ?? error}`);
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

        let keyState = { isAdmin: false, mine: null, users: [], myUserId: "", fallback: "default" };

        const renderKeys = () => {
          mineLine.textContent = keyState.mine
            ? `已绑定：${keyState.mine.fingerprint}${keyState.mine.label ? `（${keyState.mine.label}）` : ""}`
            : `未绑定（当前${keyState.fallback === "reject" ? "会被拒绝" : "使用公共 Key"}）`;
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
        saveButton.addEventListener("click", saveKey);

        saveThinking.addEventListener("click", submitThinking);
        mineSave.addEventListener("click", () => {
          if (!mineInput.value.trim()) {
            say(keysMessage, "error", "请先粘贴你的 WorkBuddy Key");
            return;
          }
          void submitMine(mineInput.value.trim());
        });
        mineDelete.addEventListener("click", () => void submitMine(null));

        void refresh();
        void loadModels();
        void loadThinking();
        void loadKeys();

        return {
          dispose() {
            disposed = true;
            search.removeEventListener("input", onSearch);
            refreshButton.removeEventListener("click", refresh);
            testButton.removeEventListener("click", testConnection);
            saveButton.removeEventListener("click", saveKey);
            saveModels.removeEventListener("click", saveSelection);
            saveThinking.removeEventListener("click", submitThinking);
            root.replaceChildren();
          },
        };
      },
    },
  ],
};
