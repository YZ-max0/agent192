/* 知识沉淀（kgov）DeerFlow 插件页面。
 * 数据经宿主 context.callBackend("proxy", {method, path, body, user_token}) → 网关后端代理到 kgov API（服务令牌只在网关侧）。
 * 视觉参考 DawnUI（PolyForm Noncommercial 1.0.0 · Copyright 2026 清晨方白晓 · D:\dawnui）。
 */
const STYLES = `
.kg-page{--bg:#0a0a0a;--panel:#141416;--panel2:#1a1a1e;--line:#2a2a30;--line2:#3c3c42;--ink:#f2f2f4;--mu:#8a8a92;--dim:#55555c;--lime:#d4ff1c;--amber:#ffb21e;--red:#ff5c5c;--cyan:#5ad1ff;--spring:cubic-bezier(.34,1.56,.64,1);--font:"Inter","Helvetica Neue",Helvetica,Arial,"PingFang SC","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--ink);font:14px/1.55 var(--font);border-radius:16px;padding:16px 20px 36px;min-height:70vh}
.kg-page *{box-sizing:border-box}
.kg-page button{font:inherit;color:inherit;cursor:pointer}
.kg-page h2{margin:0;font-size:15px;font-weight:700}
.kg-top{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:12px}
.kg-brand{display:flex;align-items:center;gap:9px;font-weight:700;letter-spacing:.3px;font-size:15px}
.kg-brand i{width:9px;height:9px;border-radius:50%;background:var(--lime);display:inline-block;animation:kgpulse 2.2s infinite}
@keyframes kgpulse{0%{box-shadow:0 0 0 0 rgba(212,255,28,.5)}70%{box-shadow:0 0 0 9px rgba(212,255,28,0)}100%{box-shadow:0 0 0 0 rgba(212,255,28,0)}}
.kg-sep{color:var(--dim)} .kg-sub{color:var(--mu);font-weight:400;font-size:13px}
.kg-meta{font-size:12px;color:var(--mu)}
.kg-card{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:13px 15px}
.kg-lbl{font-size:12px;color:var(--mu);margin-bottom:8px;display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}
.kg-lbl b{color:var(--ink);font-size:13px}
.kg-hint{color:var(--dim);font-size:11.5px}
.kg-auth{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.kg-ipt{flex:1;min-width:110px;background:var(--panel2);border:1px solid var(--line2);border-radius:10px;color:var(--ink);padding:8px 11px;outline:none;transition:border-color .2s,box-shadow .2s;font:inherit}
.kg-ipt:focus{border-color:var(--lime);box-shadow:0 0 0 3px rgba(212,255,28,.12)}
.kg-ipt.sm{flex:0 0 auto;width:132px;padding:6px 9px;font-size:13px}
.kg-btn{background:var(--panel2);border:1px solid var(--line2);border-radius:999px;padding:7px 15px;font-size:13px;color:var(--ink);transition:transform .15s var(--spring),background .2s,border-color .2s}
.kg-btn:hover{background:#24242a;border-color:#55555c}
.kg-btn:active{transform:scale(.95)}
.kg-btn.primary{background:var(--lime);border-color:var(--lime);color:#111;font-weight:700}
.kg-btn.primary:hover{background:#e2ff5c}
.kg-btn.sm{padding:3px 10px;font-size:12px}
.kg-btn.danger{border-color:#5c2a2a;color:#ff8a8a}
.kg-btn.danger:hover{background:#2a1616}
.kg-who{font-size:12px;color:var(--lime)}
.kg-kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-top:12px}
@media(max-width:880px){.kg-kpis{grid-template-columns:repeat(2,1fr)}}
.kg-kpi{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:13px 15px;transition:transform .2s var(--spring),border-color .2s}
.kg-kpi:hover{transform:translateY(-2px);border-color:var(--line2)}
.kg-kpi .k{font-size:12px;color:var(--mu)}
.kg-kpi .v{font-size:28px;font-weight:800;letter-spacing:.5px;font-variant-numeric:tabular-nums;margin-top:2px}
.kg-kpi .v.lime{color:var(--lime)} .kg-kpi .v.amber{color:var(--amber)}
.kg-tabs{display:flex;gap:4px;margin:16px 0 0;border-bottom:1px solid var(--line);overflow-x:auto}
.kg-tab{background:none;border:none;padding:9px 14px;color:var(--mu);font-size:13.5px;position:relative;white-space:nowrap;border-radius:8px 8px 0 0;transition:color .2s,background .2s}
.kg-tab:hover{color:var(--ink);background:var(--panel2)}
.kg-tab.on{color:var(--ink);font-weight:700}
.kg-tab.on:after{content:"";position:absolute;left:12px;right:12px;bottom:-1px;height:2px;background:var(--lime);border-radius:2px;animation:kgunder .28s var(--spring)}
@keyframes kgunder{from{transform:scaleX(.3);opacity:.3}to{transform:scaleX(1);opacity:1}}
.kg-pane{display:none;padding-top:14px}
.kg-pane.on{display:block;animation:kgfade .25s ease}
@keyframes kgfade{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
.kg-pane-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:10px}
.kg-box{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:12px 14px;overflow-x:auto}
.kg-page table{width:100%;border-collapse:collapse;font-size:13px;background:transparent}
.kg-page th,.kg-page td{border-bottom:1px solid var(--line);padding:8px 9px;text-align:left;vertical-align:top;background:transparent;color:var(--ink)}
.kg-page th{color:var(--mu);font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.4px;white-space:nowrap}
.kg-page tr:last-child td{border-bottom:none}
.kg-page tr:hover td{background:var(--panel2)}
.kg-page td a{color:var(--lime);text-decoration:none;border-bottom:1px dashed rgba(212,255,28,.35)}
.kg-page td a:hover{border-bottom-style:solid}
.kg-pill{display:inline-block;border-radius:999px;padding:1px 9px;font-size:11.5px;white-space:nowrap;border:1px solid transparent;font-weight:600}
.kg-p-lime{background:rgba(212,255,28,.12);color:var(--lime);border-color:rgba(212,255,28,.35)}
.kg-p-amber{background:rgba(255,178,30,.12);color:var(--amber);border-color:rgba(255,178,30,.35)}
.kg-p-red{background:rgba(255,92,92,.12);color:var(--red);border-color:rgba(255,92,92,.35)}
.kg-p-cyan{background:rgba(90,209,255,.12);color:var(--cyan);border-color:rgba(90,209,255,.3)}
.kg-p-dim{background:#1e1e22;color:var(--mu);border-color:var(--line2)}
.kg-pills{display:flex;gap:8px;margin-bottom:10px;flex-wrap:wrap}
.kg-page tr.kg-detail-row td{background:#0d0d0f !important;padding:0;border-bottom:1px solid var(--line)}
.kg-detail-inner{padding:10px 12px}
.kg-case-bar{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:6px 10px;background:var(--panel2);border:1px solid var(--line);border-radius:10px;font-size:12px;color:var(--mu);margin-bottom:8px}
.kg-case-bar .cname{color:var(--ink);font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.kg-detail{background:#0d0d0f;border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:0;max-height:360px;overflow:auto;font-size:12px;white-space:pre-wrap;word-break:break-word;color:#d6d6da}
.kg-toasts{position:fixed;right:18px;top:18px;z-index:9999;display:flex;flex-direction:column;gap:8px;pointer-events:none}
.kg-toast{background:#202024;border:1px solid var(--line2);border-left:3px solid var(--lime);border-radius:10px;padding:9px 14px;font-size:13px;color:var(--ink);box-shadow:0 10px 26px rgba(0,0,0,.5);opacity:0;transform:translateY(-10px) scale(.98);transition:opacity .25s,transform .3s var(--spring);max-width:340px}
.kg-toast.in{opacity:1;transform:none}
.kg-toast.err{border-left-color:var(--red)}
.kg-skel{height:12px;border-radius:6px;background:linear-gradient(90deg,#1a1a1e 25%,#24242a 37%,#1a1a1e 63%);background-size:400% 100%;animation:kgsk 1.3s infinite;margin:6px 0}
@keyframes kgsk{0%{background-position:100% 0}100%{background-position:0 0}}
.kg-empty{padding:18px;text-align:center;color:var(--mu)}
.kg-muted{color:var(--mu);font-size:13px}
`;

const PAGE_HTML = `
<div class="kg-top">
  <div class="kg-brand"><i></i>知识沉淀<span class="kg-sep">/</span><span class="kg-sub">控制台</span></div>
  <div class="kg-meta" id="kg-whometa">未登录审批人</div>
</div>
<div class="kg-card">
  <div class="kg-lbl"><b>当前账号</b><span class="kg-hint">来自 DeerFlow 登录身份 · 管理员 = kb_admin（可改案例/发 SOP/回滚/备份），其他已登录用户 = 审批人 human_approver（可批准/驳回）</span></div>
  <div class="kg-auth">
    <span class="kg-who" id="kg-who">读取中…</span>
    <span class="kg-meta" id="kg-roledetail"></span>
  </div>
</div>
<div class="kg-kpis">
  <div class="kg-kpi"><div class="k">案例总数</div><div class="v" id="kg-k-cases">0</div></div>
  <div class="kg-kpi"><div class="k">待批票</div><div class="v amber" id="kg-k-appr">0</div></div>
  <div class="kg-kpi"><div class="k">待处理提案</div><div class="v" id="kg-k-prop">0</div></div>
  <div class="kg-kpi"><div class="k">未读通知</div><div class="v lime" id="kg-k-notes">0</div></div>
</div>
<nav class="kg-tabs">
  <button class="kg-tab on" data-kg-t="overview">总览</button>
  <button class="kg-tab" data-kg-t="approvals">审批记录</button>
  <button class="kg-tab" data-kg-t="cases">案例库</button>
  <button class="kg-tab" data-kg-t="proposals">提案</button>
  <button class="kg-tab" data-kg-t="sops">SOP 库</button>
  <button class="kg-tab" data-kg-t="notes">通知</button>
  <button class="kg-tab" data-kg-t="reverses">逆向库</button>
<button class="kg-tab" data-kg-t="events">事件</button>
<button class="kg-tab" data-kg-t="feedbacks">反馈</button>
<button class="kg-tab" data-kg-t="flywheel">周报</button>
</nav>
<section id="kg-pane-overview" class="kg-pane on">
  <div class="kg-pane-head"><h2>健康报表</h2><div><input id="kg-hq" class="kg-ipt sm" placeholder="筛选：案例/状态/色/原因" style="max-width:190px"><button class="kg-btn sm" data-kg-act="load-health">刷新</button></div></div>
  <div class="kg-pills" id="kg-healthpills"></div>
  <div id="kg-health" class="kg-box"><div class="kg-skel"></div><div class="kg-skel" style="width:60%"></div></div>
  <div class="kg-pane-head" style="margin-top:14px"><h2>通知设置（企微）</h2><div><button class="kg-btn sm" data-kg-act="load-notify-settings">刷新</button></div></div>
  <div class="kg-box">
    <div id="kg-notify-cur" style="font-size:12px;color:#8a8a92;margin-bottom:6px">读取中…</div>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <input id="kg-notify-url" class="kg-ipt" placeholder="粘贴企微群机器人 Webhook（https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…），留空=改回环境变量" style="min-width:320px">
      <button class="kg-btn sm primary" data-kg-act="save-notify">保存</button>
      <button class="kg-btn sm" data-kg-act="test-notify">发送测试</button>
    </div>
  </div>
</section>
<section id="kg-pane-approvals" class="kg-pane">
  <div class="kg-pane-head"><h2>审批记录（历史）</h2><div><select id="kg-ast" class="kg-ipt sm"><option value="">全部状态</option><option>pending</option><option>approved</option><option>consumed</option><option>rejected</option><option>expired</option></select><input id="kg-aq" class="kg-ipt sm" placeholder="搜索 票号/对象/动作" style="max-width:190px"><button class="kg-btn sm" data-kg-act="load-approvals">刷新</button></div></div>
  <div id="kg-approvals" class="kg-box"><div class="kg-skel"></div></div>
</section>
<section id="kg-pane-cases" class="kg-pane">
  <div class="kg-pane-head"><h2>案例库</h2><div>
    <select id="kg-cstatus" class="kg-ipt sm"><option value="">全部</option><option>candidate</option><option>verifying</option><option>active</option><option>deprecated</option><option>archived</option></select>
    <input id="kg-cq" class="kg-ipt sm" placeholder="搜索 case_id/错误码/标题" style="max-width:190px">
    <button class="kg-btn sm" data-kg-act="load-cases">刷新</button></div></div>
  <div id="kg-cases" class="kg-box"><div class="kg-skel"></div></div>
</section>
<section id="kg-pane-proposals" class="kg-pane">
  <div class="kg-pane-head"><h2>提案</h2><div><select id="kg-pst" class="kg-ipt sm"><option value="">全部状态</option><option value="open">待处理(open)</option><option value="applied">已执行</option><option value="rejected">已驳回</option></select><input id="kg-pq" class="kg-ipt sm" placeholder="搜索 提案号/类型/案例" style="max-width:180px"><button class="kg-btn sm" data-kg-act="load-proposals">刷新</button></div></div>
  <div id="kg-proposals" class="kg-box"><div class="kg-skel"></div></div>
</section>
<section id="kg-pane-sops" class="kg-pane">
  <div class="kg-pane-head"><h2>SOP 库</h2><div><select id="kg-sst" class="kg-ipt sm"><option value="">全部状态</option><option>draft</option><option>in_review</option><option>published</option><option>deprecated</option><option>deleted</option></select><input id="kg-sq" class="kg-ipt sm" placeholder="搜索 sop_id/标题" style="max-width:170px"><button class="kg-btn sm" data-kg-act="load-sops">刷新</button></div></div>
  <div class="kg-box" style="margin-bottom:10px;display:flex;flex-wrap:wrap;gap:8px;align-items:center">
    <input id="kg-sop-new-id" class="kg-ipt" placeholder="sop_id（唯一，如 SOP-001）" style="max-width:190px">
    <input id="kg-sop-new-title" class="kg-ipt" placeholder="标题（必填）" style="min-width:180px">
    <input id="kg-sop-new-cat" class="kg-ipt" placeholder="分类（可选）" style="max-width:140px">
    <input id="kg-sop-new-owner" class="kg-ipt" placeholder="负责人（可选）" style="max-width:140px">
    <button class="kg-btn sm primary" id="kg-sop-save-btn" data-kg-act="create-sop">新建 SOP</button>
    <button class="kg-btn sm" id="kg-sop-edit-cancel" data-kg-act="sop-edit-cancel" style="display:none">取消编辑</button>
    <textarea id="kg-sop-new-body" class="kg-ipt" placeholder="正文（Markdown，必填）" style="width:100%;min-height:70px"></textarea>
  </div>
  <div id="kg-sops" class="kg-box"><div class="kg-skel"></div></div>
</section>
<section id="kg-pane-notes" class="kg-pane">
  <div class="kg-pane-head"><h2>站内通知</h2><div><input id="kg-nq" class="kg-ipt sm" placeholder="搜索 类型/标题/正文" style="max-width:170px"><button class="kg-btn sm" id="kg-notes-toggle" data-kg-act="toggle-notes-all">看全部</button><button class="kg-btn sm" data-kg-act="load-notes">刷新</button><button class="kg-btn sm" data-kg-act="read-all-notes">全部已读</button></div></div>
  <div id="kg-notes" class="kg-box"><div class="kg-skel"></div></div>
</section>
<section id="kg-pane-reverses" class="kg-pane">
  <div class="kg-pane-head"><h2>逆向案例库</h2><div><select id="kg-rst" class="kg-ipt sm"><option value="">全部状态</option><option value="pending_confirmation">待确认</option><option value="confirmed">已确认</option><option value="revoked">已撤销</option></select><input id="kg-rq" class="kg-ipt sm" placeholder="搜索 逆向号/案例/摘要" style="max-width:180px"><button class="kg-btn sm" data-kg-act="load-reverses">刷新</button></div></div>
  <div class="kg-box" style="margin-bottom:10px;display:flex;flex-wrap:wrap;gap:8px;align-items:center">
    <input id="kg-rev-case" class="kg-ipt" placeholder="源案例 case_id" style="max-width:210px">
    <select id="kg-rev-cat" class="kg-ipt" style="max-width:150px">
      <option value="WRONG_SOLUTION">方案本身错</option><option value="EXECUTION_ERROR">执行出错</option><option value="ENVIRONMENT_MISMATCH">环境不匹配</option><option value="MISSING_DATA">缺数据</option><option value="VERSION_SPECIFIC">版本不匹配</option><option value="UNSAFE_OPERATION">危险操作</option>
    </select>
    <input id="kg-rev-sum" class="kg-ipt" placeholder="错误摘要（这条经验错在哪）" style="min-width:180px">
    <label style="font-size:12px;color:#8a8a92"><input type="checkbox" id="kg-rev-perm"> 永久拉黑</label>
    <input id="kg-rev-tc" class="kg-ipt" placeholder='触发条件 JSON，如 {"fault_code":"E-4021"}' style="min-width:200px">
    <input id="kg-rev-ev" class="kg-ipt" placeholder="证据 refs，逗号分隔，如 feedback:F-1" style="min-width:170px">
    <button class="kg-btn sm primary" data-kg-act="register-reverse">登记逆向</button>
  </div>
  <div id="kg-reverses" class="kg-box"><div class="kg-skel"></div></div>
</section>
<section id="kg-pane-events" class="kg-pane">
  <div class="kg-pane-head"><h2>事件（最近 200 条聚合）</h2><div><input id="kg-eq" class="kg-ipt sm" placeholder="搜索 错误码/设备/症状/事件ID" style="max-width:200px"><button class="kg-btn sm" data-kg-act="load-events">刷新</button></div></div>
  <div id="kg-events" class="kg-box"><div class="kg-skel"></div></div>
</section>
<section id="kg-pane-feedbacks" class="kg-pane">
  <div class="kg-pane-head"><h2>反馈（最近 200 条）</h2><div><select id="kg-fft" class="kg-ipt sm"><option value="">全部类型</option><option>resolved</option><option>unresolved</option><option>recurrence</option><option>side_effect</option><option>adoption</option></select><input id="kg-fq" class="kg-ipt sm" placeholder="搜索 案例/反馈人/feedback_id" style="max-width:190px"><button class="kg-btn sm" data-kg-act="load-feedbacks">刷新</button></div></div>
  <div id="kg-feedbacks" class="kg-box"><div class="kg-skel"></div></div>
</section>
<section id="kg-pane-flywheel" class="kg-pane">
  <div class="kg-pane-head"><h2>数据反哺周报（按故障码）</h2><div><input id="kg-fwq" class="kg-ipt sm" placeholder="搜索 模块/故障码/建议" style="max-width:190px"><button class="kg-btn sm" data-kg-act="load-flywheel">刷新</button></div></div>
  <div id="kg-flywheel" class="kg-box"><div class="kg-skel"></div></div>
</section>
<div id="kg-toasts" class="kg-toasts"></div>
`;

export default {
  apiVersion: 1,
  module: "kgov",
  surfaces: [
    {
      id: "console",
      slot: "page",
      title: "知识沉淀",
      navigation: { label: "知识沉淀", labelZh: "知识沉淀", icon: "/images/plugins/kgov.webp" },
      mount(root, context) {
        root.replaceChildren();
        const style = document.createElement("style");
        style.textContent = STYLES;
        root.append(style);
        const page = document.createElement("div");
        page.className = "kg-page";
        page.innerHTML = PAGE_HTML;
        root.append(page);
        const $$ = (id) => page.querySelector("#kg-" + id);
        let openCaseId = null;
        let notesAll = false;
        let isAdmin = false;
        let whoPrincipal = "";
        let sopEditing = null;
        let disposed = false;

        function esc(s) {
          return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
            return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
          });
        }
        function toast(t, kind) {
          if (disposed) return;
          const box = $$("toasts");
          if (!box) return;
          const d = document.createElement("div");
          d.className = "kg-toast" + (kind ? " " + kind : "");
          d.textContent = String(t);
          box.appendChild(d);
          requestAnimationFrame(function () { d.classList.add("in"); });
          setTimeout(function () {
            d.classList.remove("in");
            setTimeout(function () { if (d.parentNode) d.parentNode.removeChild(d); }, 320);
          }, 2800);
        }
        async function loadWhoami() {
          const r = await api("GET", "/auth/whoami", null, null);
          const el = $$("who"), d = $$("roledetail"), meta = $$("whometa");
          if (r.status !== 200 || !r.j.ok) { el.textContent = "读取账号失败：" + (r.j.error || r.status); return; }
          const j = r.j;
          isAdmin = !!(j && j.is_admin);
          whoPrincipal = (j && j.principal) || "";
          el.textContent = "当前账号：" + (j.principal || "（服务）") + (j.environment ? " · 环境：" + j.environment : "");
          d.textContent = "角色：" + j.role + (j.is_admin ? "（DeerFlow 管理员）" : "") + " · 权限：" + (j.permissions || []).join(", ");
          if (meta) meta.textContent = "当前账号：" + (j.principal || "") + " · " + j.role;
        }

        async function api(method, path, body, token) {
          try {
            const res = await context.callBackend("proxy", { method: method, path: path, body: body === undefined ? null : body, user_token: token || null });
            const st = (res && res.status) || 0;
            const j = (res && res.json) || { ok: false, error: (res && res.message) || "无响应" };
            return { status: st, j: j };
          } catch (e) {
            return { status: 0, j: { ok: false, error: String((e && e.message) || e) } };
          }
        }

        function countUp(id, target) {
          const el = $$(id);
          if (!el) return;
          const cur = parseInt(el.getAttribute("data-v") || "0", 10) || 0;
          target = Number(target) || 0;
          const t0 = performance.now();
          const dur = 420;
          function step(now) {
            const k = Math.min(1, (now - t0) / dur);
            el.textContent = Math.round(cur + (target - cur) * (1 - Math.pow(1 - k, 3)));
            if (k < 1) requestAnimationFrame(step); else el.setAttribute("data-v", String(target));
          }
          requestAnimationFrame(step);
        }

        function statusPill(s) {
          const m = { candidate: "kg-p-amber", verifying: "kg-p-cyan", active: "kg-p-lime", deprecated: "kg-p-dim", archived: "kg-p-dim", pending: "kg-p-amber", approved: "kg-p-lime", rejected: "kg-p-red", consumed: "kg-p-dim", in_review: "kg-p-cyan", published: "kg-p-lime", draft: "kg-p-dim", open: "kg-p-amber", applied: "kg-p-lime" };
          return '<span class="kg-pill ' + (m[s] || "kg-p-dim") + '">' + esc(s) + '</span>';
        }
        function colorPill(c) { return c === "red" ? "kg-p-red" : (c === "yellow" ? "kg-p-amber" : (c === "green" ? "kg-p-lime" : "kg-p-dim")); }
        function _q(id) { const e = $$(id); return e ? String(e.value || "").trim().toLowerCase() : ""; }
        function _hit(q, parts) { if (!q) return true; const s = parts.map(function (x) { return String(x == null ? "" : x); }).join(" ").toLowerCase(); return s.indexOf(q) >= 0; }
        const CASE_RANK = { candidate: 0, verifying: 1, active: 2, deprecated: 3, archived: 4 };
        const APPROVAL_RANK = { pending: 0, approved: 1, consumed: 2, rejected: 3, expired: 4 };
        const PROPOSAL_RANK = { open: 0, applied: 1, rejected: 2 };
        const SOP_RANK = { draft: 0, in_review: 1, published: 2, deprecated: 3, deleted: 4 };
        const REVERSE_RANK = { pending_confirmation: 0, confirmed: 1, revoked: 2 };
        const COLOR_RANK = { red: 0, yellow: 1, green: 2 };

        async function loadSummary() {
          const r = await api("GET", "/report/summary", null, null);
          if (r.status !== 200) return;
          const j = r.j, cs = j.cases_by_status || {};
          let tot = 0; for (const k in cs) tot += Number(cs[k]) || 0;
          countUp("k-cases", tot); countUp("k-appr", j.open_approvals || 0); countUp("k-prop", j.open_proposals || 0); countUp("k-notes", j.unread_notifications || 0);
        }
        async function loadHealth() {
          const r = await api("GET", "/health/report", null, null);
          const el = $$("health"), pills = $$("healthpills");
          if (r.status !== 200) { el.innerHTML = '<div class="kg-empty">加载失败：' + esc(r.j.error || r.status) + '</div>'; return; }
          const s = r.j.summary || {};
          pills.innerHTML = '<span class="kg-pill kg-p-lime">绿 ' + (s.green || 0) + '</span><span class="kg-pill kg-p-amber">黄 ' + (s.yellow || 0) + '</span><span class="kg-pill kg-p-red">红 ' + (s.red || 0) + '</span>';
          let items = r.j.items || [];
          const qh = _q("hq");
          if (qh) items = items.filter(function (it) { return _hit(qh, [it.case_id, it.status, it.color, (it.reasons || []).join(" ")]); });
          items = items.slice().sort(function (a, b) { const ca = COLOR_RANK[a.color] == null ? 9 : COLOR_RANK[a.color], cb = COLOR_RANK[b.color] == null ? 9 : COLOR_RANK[b.color]; return ca - cb || Number(a.trust_index || 0) - Number(b.trust_index || 0); });
          if (!items.length) { el.innerHTML = '<div class="kg-empty">（暂无匹配的案例）</div>'; return; }
          let h = '<table><tr><th>案例</th><th>状态</th><th>色</th><th>信任分</th><th>验证等级</th><th>原因</th></tr>';
          items.forEach(function (it) { h += '<tr class="kg-row" data-kg-json="' + encodeURIComponent(JSON.stringify(it)) + '"><td>' + esc(it.case_id) + '</td><td>' + esc(it.status) + '</td><td><span class="kg-pill ' + colorPill(it.color) + '">' + esc(it.color) + '</span></td><td>' + esc(it.trust_index) + '</td><td>' + esc(it.verification_level) + '</td><td>' + esc((it.reasons || []).join("; ")) + '</td></tr>'; });
          el.innerHTML = h + '</table>';
        }
        async function loadApprovals() {
          const r = await api("GET", "/approvals", null, null);
          const el = $$("approvals");
          if (r.status !== 200) { el.innerHTML = '<div class="kg-empty">加载失败：' + esc(r.j.error || r.status) + '</div>'; return; }
          let rows = r.j.approvals || [];
          const qa = _q("aq"), sa = _q("ast");
          if (sa) rows = rows.filter(function (a) { return String(a.status || "").toLowerCase() === sa; });
          if (qa) rows = rows.filter(function (a) { return _hit(qa, [a.approval_id, a.target_type, a.target_id, a.action, a.status]); });
          rows = rows.slice().sort(function (a, b) { const ra = APPROVAL_RANK[a.status] == null ? 9 : APPROVAL_RANK[a.status], rb = APPROVAL_RANK[b.status] == null ? 9 : APPROVAL_RANK[b.status]; return ra - rb || String(b.requested_at || b.created_at || "").localeCompare(String(a.requested_at || a.created_at || "")); });
          if (!rows.length) { el.innerHTML = '<div class="kg-empty">（没有匹配的审批票）</div>'; return; }
          let h = '<table><tr><th>票号</th><th>状态</th><th>对象</th><th>动作</th><th>风险</th><th>需要人数</th><th>操作</th></tr>';
          rows.forEach(function (a) {
            let op = "";
            if (a.status === "pending") {
              op = '<button class="kg-btn sm primary" data-kg-act="decide-approve" data-kg-id="' + esc(a.approval_id) + '">批准</button> <button class="kg-btn sm danger" data-kg-act="decide-reject" data-kg-id="' + esc(a.approval_id) + '">驳回</button>';
            }
            h += '<tr class="kg-row" data-kg-json="' + encodeURIComponent(JSON.stringify(a)) + '"><td>' + esc(a.approval_id) + '</td><td>' + statusPill(a.status) + '</td><td>' + esc(a.target_type) + ' / ' + esc(a.target_id) + '</td><td>' + esc(a.action) + '</td><td>' + esc(a.risk_level) + '</td><td>' + esc(a.required_approvals) + '</td><td>' + op + '</td></tr>';
          });
          el.innerHTML = h + '</table>';
        }
        async function decide(id, decision) {
          const r = await api("POST", "/approvals/decide", { approval_id: id, decision: decision }, null);
          if (r.j.ok) toast("已" + (decision === "approve" ? "批准" : "驳回") + " " + id); else toast("审批失败：" + (r.j.error || r.status), "err");
          loadApprovals(); loadSummary();
        }
        async function loadCases() {
          closeCase();
          const st = $$("cstatus").value;
          const r = await api("GET", "/cases" + (st ? ("?status=" + encodeURIComponent(st)) : ""), null, null);
          const el = $$("cases");
          if (r.status !== 200) { el.innerHTML = '<div class="kg-empty">加载失败：' + esc(r.j.error || r.status) + '</div>'; return; }
          let rows = r.j.cases || [];
          const qc = _q("cq");
          if (qc) rows = rows.filter(function (c) { return _hit(qc, [c.case_id, c.title, c.fault_code, c.error_layer, c.status]); });
          rows = rows.slice().sort(function (a, b) { const ra = CASE_RANK[a.status] == null ? 9 : CASE_RANK[a.status], rb = CASE_RANK[b.status] == null ? 9 : CASE_RANK[b.status]; return ra - rb || String(b.updated_at || "").localeCompare(String(a.updated_at || "")); });
          if (!rows.length) { el.innerHTML = '<div class="kg-empty">（没有匹配的案例）</div>'; return; }
          let h = '<table><tr><th>case_id</th><th>状态</th><th>生效版</th><th>环境</th><th>待审</th><th>错误码</th><th>层</th><th>置信</th><th>风险</th><th>更新</th><th>标题</th><th>操作</th></tr>';
          rows.forEach(function (c) {
            let op = "";
            if (c.status === "candidate" || c.status === "verifying") op = '<button class="kg-btn sm primary" data-kg-act="activate-case" data-kg-id="' + esc(c.case_id) + '">转正生效</button>';
            const vtxt = "v" + esc(c.version == null ? 1 : c.version) + (c.validation_version != null ? " / 验证 v" + esc(c.validation_version) : "");
            const pend = c.pending_revision_count ? ("待审 " + esc(c.pending_revision_count) + " 份") : "—";
            h += '<tr class="kg-row" data-kg-json="' + encodeURIComponent(JSON.stringify(c)) + '"><td><a href="#" data-kg-act="case" data-kg-id="' + esc(c.case_id) + '">' + esc(c.case_id) + '</a></td><td>' + statusPill(c.status) + '</td><td>' + vtxt + '</td><td>' + esc(c.environment || "unknown") + '</td><td>' + pend + '</td><td>' + esc(c.fault_code) + '</td><td>' + esc(c.error_layer) + '</td><td>' + esc(c.confidence) + '</td><td>' + esc(c.risk_level) + '</td><td>' + esc(c.updated_at) + '</td><td>' + esc(c.title) + '</td><td>' + op + '</td></tr>';
          });
          el.innerHTML = h + '</table>';
        }
        function _findCaseRow(id) {
          const links = page.querySelectorAll('#kg-cases [data-kg-act="case"]');
          for (let i = 0; i < links.length; i++) {
            if (links[i].getAttribute("data-kg-id") === id) {
              let tr = links[i].parentElement;
              while (tr && tr.tagName !== "TR") tr = tr.parentElement;
              return tr;
            }
          }
          return null;
        }
        function closeCase() {
          openCaseId = null;
          page.querySelectorAll("tr.kg-detail-row").forEach(function (tr) { tr.remove(); });
        }
        async function showCase(id) {
          if (openCaseId === id) { closeCase(); return; }
          const r = await api("GET", "/cases/" + encodeURIComponent(id), null, null);
          if (r.status !== 200) { toast("加载失败：" + (r.j.error || r.status), "err"); return; }
          closeCase();
          const row = _findCaseRow(id);
          if (!row) { toast("找不到该案例行", "err"); return; }
          openCaseId = id;
          const tr = document.createElement("tr");
          tr.className = "kg-detail-row";
          tr.setAttribute("data-kg-detail", id);
          const td = document.createElement("td");
          td.colSpan = row.children.length || 8;
          const inner = document.createElement("div");
          inner.className = "kg-detail-inner";
          const bar = document.createElement("div");
          bar.className = "kg-case-bar";
          const title = document.createElement("span");
          title.className = "cname";
          title.textContent = "案例详情：" + id + "（再点一次 case_id 或点「收起」关闭）";
          const btn = document.createElement("button");
          btn.className = "kg-btn sm";
          btn.setAttribute("data-kg-act", "close-case");
          btn.textContent = "收起";
          bar.appendChild(title); bar.appendChild(btn);
          const info = document.createElement("div");
          info.className = "kg-detail";
          const _pend = Array.isArray(r.j.pending_revisions) ? r.j.pending_revisions : [];
          let ih = "";
          ih += "<div>生效版：v" + esc(r.j.version == null ? 1 : r.j.version) + "（验证依据版本 v" + esc(r.j.validation_version == null ? (r.j.version == null ? 1 : r.j.version) : r.j.validation_version) + "）　环境：" + esc(r.j.environment || "unknown") + "</div>";
          if (_pend.length) {
            ih += "<div style=\"margin-top:4px\">待审修订（尚未生效，不计分）：</div><ul>";
            _pend.forEach(function (p) {
              ih += "<li>" + esc(p.revision_id) + " · 状态 " + esc(p.status) + " · 基于 v" + esc(p.base_version) + " → 拟升 v" + esc(p.proposed_version) + " · 改：" + esc((p.changed_fields || []).join(", ")) + "</li>";
            });
            ih += "</ul>";
          } else {
            ih += "<div style=\"margin-top:4px\">待审修订：无</div>";
          }
          info.innerHTML = ih;
          const pre = document.createElement("pre");
          pre.className = "kg-detail";
          pre.textContent = JSON.stringify(r.j, null, 2);
          inner.appendChild(bar); inner.appendChild(info); inner.appendChild(pre);
          td.appendChild(inner);
          tr.appendChild(td);
          row.parentNode.insertBefore(tr, row.nextSibling);
        }
        function closeRowDetails(table) {
          if (!table) return;
          table.querySelectorAll("tr.kg-detail-row").forEach(function (tr) { tr.remove(); });
        }
        function toggleRowDetail(row) {
          const isCaseTable = !!row.closest("#kg-cases");
          const next = row.nextElementSibling;
          if (next && next.classList.contains("kg-detail-row")) { next.remove(); if (isCaseTable) openCaseId = null; return; }
          closeRowDetails(row.closest("table"));
          if (isCaseTable) { const lk = row.querySelector('[data-kg-act="case"]'); openCaseId = lk ? lk.getAttribute("data-kg-id") : null; }
          let data = {};
          try { data = JSON.parse(decodeURIComponent(row.getAttribute("data-kg-json") || "%7B%7D")); } catch (e) { data = {}; }
          const tr = document.createElement("tr");
          tr.className = "kg-detail-row";
          const td = document.createElement("td");
          td.colSpan = row.children.length || 1;
          const inner = document.createElement("div");
          inner.className = "kg-detail-inner";
          const pre = document.createElement("pre");
          pre.className = "kg-detail";
          pre.textContent = JSON.stringify(data, null, 2);
          inner.appendChild(pre); td.appendChild(inner); tr.appendChild(td);
          row.parentNode.insertBefore(tr, row.nextSibling);
        }
        async function loadProposals() {
          const r = await api("GET", "/proposals", null, null);
          const el = $$("proposals");
          if (r.status !== 200) { el.innerHTML = '<div class="kg-empty">加载失败：' + esc(r.j.error || r.status) + '</div>'; return; }
          let rows = r.j.proposals || [];
          const qp = _q("pq"), sp = _q("pst");
          if (sp) rows = rows.filter(function (p) { return String(p.status || "").toLowerCase() === sp; });
          if (qp) rows = rows.filter(function (p) { return _hit(qp, [p.proposal_id, p.kind, p.status, (p.target_case_ids || []).join(" ")]); });
          rows = rows.slice().sort(function (a, b) { const ra = PROPOSAL_RANK[a.status] == null ? 9 : PROPOSAL_RANK[a.status], rb = PROPOSAL_RANK[b.status] == null ? 9 : PROPOSAL_RANK[b.status]; return ra - rb || String(b.created_at || "").localeCompare(String(a.created_at || "")); });
          if (!rows.length) { el.innerHTML = '<div class="kg-empty">（没有匹配的提案）</div>'; return; }
          let h = '<table><tr><th>提案</th><th>类型</th><th>目标案例</th><th>创建时间</th><th>状态</th><th>操作</th></tr>';
          rows.forEach(function (p) {
            const propOp = p.status === "open" ? ('<button class="kg-btn sm primary" data-kg-act="apply-prop" data-kg-id="' + esc(p.proposal_id) + '">通过并执行</button> <button class="kg-btn sm danger" data-kg-act="reject-prop" data-kg-id="' + esc(p.proposal_id) + '">驳回</button>') : '';
            h += '<tr class="kg-row" data-kg-json="' + encodeURIComponent(JSON.stringify(p)) + '"><td>' + esc(p.proposal_id) + '</td><td>' + esc(p.kind) + '</td><td>' + esc((p.target_case_ids || []).join(", ")) + '</td><td>' + esc(p.created_at) + '</td><td>' + statusPill(p.status) + '</td><td>' + propOp + '</td></tr>';
          });
          el.innerHTML = h + '</table>';
        }
        async function rejectProp(id) {
          const reason = prompt("驳回理由：", "");
          if (reason === null) return;
          const r = await api("POST", "/proposals/reject", { proposal_id: id, rejected_by: "deerflow", reason: reason }, null);
          if (r.j.ok) toast("已驳回 " + id); else toast("驳回失败：" + (r.j.error || r.status), "err");
          loadProposals(); loadSummary();
        }
        async function applyProp(id) {
          if (!confirm("确定执行提案 " + id + " 吗？（合并/弃用/归档 会立即生效）")) return;
          const r = await api("POST", "/proposals/apply", { proposal_id: id }, null);
          if (r.j.ok) toast(r.j.auto_decided ? ("已执行提案：" + id) : ("已生成审批票 " + (r.j.approval_id || "") + "（到审批记录 tab 批准后自动执行）")); else toast("执行失败：" + (r.j.error || r.status), "err");
          loadProposals(); loadApprovals(); loadCases(); loadSummary();
        }
        async function registerReverse() {
          const caseId = (($$("rev-case") || {}).value || "").trim();
          const cat = (($$("rev-cat") || {}).value || "WRONG_SOLUTION");
          const summary = (($$("rev-sum") || {}).value || "").trim();
          const perm = !!($$("rev-perm") || {}).checked;
          const tcRaw = (($$("rev-tc") || {}).value || "").trim();
          let tc = {};
          if (tcRaw) { try { tc = JSON.parse(tcRaw); } catch (e) { toast("触发条件不是合法 JSON", "err"); return; } }
          const ev = (($$("rev-ev") || {}).value || "").split(",").map(function (s) { return s.trim(); }).filter(function (s) { return s; });
          if (!caseId || !summary || !ev.length) { toast("源案例、错误摘要、证据 refs 必填", "err"); return; }
          const rid = "REV-" + Date.now();
          const r = await api("POST", "/reverses", { reverse_id: rid, source_case_id: caseId, scheme_summary: summary, error_category: cat, permanent: perm, trigger_conditions: tc, evidence_refs: ev }, null);
          if (r.j.ok) toast("已登记 " + rid + "（pending_confirmation，确认后才生效）"); else toast("登记失败：" + (r.j.error || r.status), "err");
          loadReverses(); loadSummary();
        }
        async function confirmReverse(id) {
          const r = await api("POST", "/reverses/request_confirm", { reverse_id: id }, null);
          if (r.j.ok) toast(r.j.auto_decided ? ("已确认生效 " + id) : ("已申请确认：审批票 " + (r.j.approval_id || "") + "（批准后自动确认）")); else toast("确认申请失败：" + (r.j.error || r.status), "err");
          loadReverses(); loadApprovals(); loadSummary();
        }
        async function loadReverses() {
          const r = await api("GET", "/reverses", null, null);
          const el = $$("reverses");
          if (r.status !== 200) { el.innerHTML = '<div class="kg-empty">加载失败：' + esc(r.j.error || r.status) + '</div>'; return; }
          let rows = r.j.reverses || [];
          const qr = _q("rq"), sr = _q("rst");
          if (sr) rows = rows.filter(function (x) { return String(x.status || "").toLowerCase() === sr; });
          if (qr) rows = rows.filter(function (x) { return _hit(qr, [x.reverse_id, x.source_case_id, x.scheme_summary, x.status, x.error_category]); });
          rows = rows.slice().sort(function (a, b) { const ra = REVERSE_RANK[a.status] == null ? 9 : REVERSE_RANK[a.status], rb = REVERSE_RANK[b.status] == null ? 9 : REVERSE_RANK[b.status]; return ra - rb || String(a.reverse_id).localeCompare(String(b.reverse_id)); });
          if (!rows.length) { el.innerHTML = '<div class="kg-empty">（没有匹配的逆向记录）</div>'; return; }
          let h = '<table><tr><th>reverse_id</th><th>案例</th><th>状态</th><th>错因</th><th>永久</th><th>摘要</th><th>操作</th></tr>';
          rows.forEach(function (x) {
            let op = '';
            if (x.status === "confirmed") op = '<button class="kg-btn sm" data-kg-act="revoke-reverse" data-kg-id="' + esc(x.reverse_id) + '">撤销</button>';
            else if (x.status === "pending_confirmation") op = '<button class="kg-btn sm primary" data-kg-act="confirm-reverse" data-kg-id="' + esc(x.reverse_id) + '">确认生效</button>';
            h += '<tr class="kg-row" data-kg-json="' + encodeURIComponent(JSON.stringify(x)) + '"><td>' + esc(x.reverse_id) + '</td><td>' + esc(x.source_case_id) + '</td><td>' + statusPill(x.status) + '</td><td>' + esc(x.error_category) + '</td><td>' + esc(x.permanent) + '</td><td>' + esc(x.scheme_summary) + '</td><td>' + op + '</td></tr>';
          });
          el.innerHTML = h + '</table>';
        }
        async function loadNotes() {
          const r = await api("GET", notesAll ? "/notifications" : "/notifications?unread=1", null, null);
          const el = $$("notes");
          if (r.status !== 200) { el.innerHTML = '<div class="kg-empty">加载失败：' + esc(r.j.error || r.status) + '</div>'; return; }
          let rows = r.j.notifications || [];
          const qn = _q("nq");
          if (qn) rows = rows.filter(function (n) { return _hit(qn, [n.kind, n.title, n.body, n.case_id]); });
          rows = rows.slice().sort(function (a, b) { const ua = a.read ? 1 : 0, ub = b.read ? 1 : 0; if (ua !== ub) return ua - ub; return String(b.created_at || "").localeCompare(String(a.created_at || "")); });
          if (!rows.length) { el.innerHTML = '<div class="kg-empty">（没有匹配的通知）</div>'; return; }
          let h = '<table><tr><th>时间</th><th>类型</th><th>标题</th><th>正文</th><th>操作</th></tr>';
          rows.forEach(function (n) {
            let op = '';
            if (!n.read) op += '<button class="kg-btn sm" data-kg-act="read-note" data-kg-id="' + esc(n.id) + '">已读</button> ';
            if (n.case_id) op += '<button class="kg-btn sm" data-kg-act="goto-case" data-kg-id="' + esc(n.case_id) + '">看案例</button>';
            h += '<tr class="kg-row" data-kg-json="' + encodeURIComponent(JSON.stringify(n)) + '"><td>' + esc(n.created_at) + '</td><td><span class="kg-pill kg-p-cyan">' + esc(n.kind) + '</span></td><td>' + esc(n.title) + '</td><td>' + esc(n.body) + '</td><td>' + op + '</td></tr>';
          });
          el.innerHTML = h + '</table>';
        }
        async function readNote(id) {
          const r = await api("POST", "/notifications/read", { ids: [Number(id)] }, null);
          if (r.j.ok) toast("已读 " + (r.j.marked || 0) + " 条"); else toast("失败：" + (r.j.error || r.status), "err");
          loadNotes(); loadSummary();
        }
        function toggleNotesAll() {
          notesAll = !notesAll;
          const b = $$("notes-toggle");
          if (b) b.textContent = notesAll ? "只看未读" : "看全部";
          loadNotes();
        }
        async function gotoCase(id) {
          const tabBtn = page.querySelector('.kg-tab[data-kg-t="cases"]');
          if (tabBtn) tabBtn.click();
          const sel = $$("cstatus");
          if (sel && sel.value !== "") sel.value = "";
          await loadCases();
          if (_findCaseRow(id)) await showCase(id);
          else toast("案例不在当前列表（可能被筛掉或无权看）：" + id, "err");
        }
        async function readAllNotes() {
          const r = await api("POST", "/notifications/read", {}, null);
          toast("已读：" + (r.j.marked || 0));
          loadNotes(); loadSummary();
        }
        async function loadSops() {
          const _ss0 = _q("sst");
          const r = await api("GET", _ss0 === "deleted" ? "/sops?status=deleted" : "/sops", null, null);
          const el = $$("sops");
          if (r.status !== 200) { el.innerHTML = '<div class="kg-empty">加载失败：' + esc(r.j.error || r.status) + '</div>'; return; }
          let rows = r.j.sops || [];
          const qs = _q("sq"), ss = _q("sst");
          if (ss) rows = rows.filter(function (s) { return String(s.status || "").toLowerCase() === ss; });
          if (qs) rows = rows.filter(function (s) { return _hit(qs, [s.sop_id, s.title, s.status]); });
          rows = rows.slice().sort(function (a, b) { const ra = SOP_RANK[a.status] == null ? 9 : SOP_RANK[a.status], rb = SOP_RANK[b.status] == null ? 9 : SOP_RANK[b.status]; return ra - rb || String(b.updated_at || "").localeCompare(String(a.updated_at || "")); });
          if (!rows.length) { el.innerHTML = '<div class="kg-empty">（没有匹配的 SOP）</div>'; return; }
          let h = '<table><tr><th>sop_id</th><th>标题</th><th>状态</th><th>版本</th><th>更新</th><th>操作</th></tr>';
          rows.forEach(function (s) {
            const sid = esc(s.sop_id || "");
            let op = '';
            if (s.status === "draft" || s.status === "in_review") op += '<button class="kg-btn sm" data-kg-act="sop-edit" data-kg-id="' + sid + '">编辑</button> ';
            if (s.status === "draft") op += '<button class="kg-btn sm primary" data-kg-act="sop-submit" data-kg-id="' + sid + '">送审</button>';
            else if (s.status === "in_review") op += '<button class="kg-btn sm primary" data-kg-act="sop-publish" data-kg-id="' + sid + '">发布</button>';
            else if (s.status === "published") op += '<button class="kg-btn sm danger" data-kg-act="sop-deprecate" data-kg-id="' + sid + '">废弃</button>';
            if (s.status === "draft") op += ' <button class="kg-btn sm danger" data-kg-act="sop-delete" data-kg-id="' + sid + '">删除</button>';
            if (s.status === "deleted") op += ' <button class="kg-btn sm" data-kg-act="sop-restore" data-kg-id="' + sid + '">恢复</button>';
            op += ' <button class="kg-btn sm" data-kg-act="sop-versions" data-kg-id="' + sid + '">版本</button>';
            h += '<tr class="kg-row" data-kg-json="' + encodeURIComponent(JSON.stringify(s)) + '"><td>' + esc(s.sop_id) + '</td><td>' + esc(s.title) + '</td><td>' + statusPill(s.status) + '</td><td>v' + esc(s.version) + '</td><td>' + esc(s.updated_at) + '</td><td>' + op + '</td></tr>';
          });
          el.innerHTML = h + '</table>';
        }
        async function sopEdit(id) {
          const r = await api("GET", "/sops/" + encodeURIComponent(id), null, null);
          if (r.status !== 200 || !r.j.ok) { toast("读取失败：" + (r.j.error || r.status), "err"); return; }
          const s = r.j;
          sopEditing = { id: id, version: s.version };
          if ($$("sop-new-id")) { $$("sop-new-id").value = s.sop_id || ""; $$("sop-new-id").readOnly = true; }
          if ($$("sop-new-title")) $$("sop-new-title").value = s.title || "";
          if ($$("sop-new-cat")) $$("sop-new-cat").value = s.category || "";
          if ($$("sop-new-owner")) $$("sop-new-owner").value = s.owner || "";
          if ($$("sop-new-body")) $$("sop-new-body").value = s.body || "";
          if ($$("sop-save-btn")) $$("sop-save-btn").textContent = "保存修改（v" + s.version + "）";
          if ($$("sop-edit-cancel")) $$("sop-edit-cancel").style.display = "";
          toast("已载入 " + id + " 到表单（改完点「保存修改」）");
          window.scrollTo(0, 0);
        }
        function sopEditCancel() {
          sopEditing = null;
          if ($$("sop-new-id")) { $$("sop-new-id").readOnly = false; $$("sop-new-id").value = ""; }
          ["sop-new-title","sop-new-cat","sop-new-owner","sop-new-body"].forEach(function (k) { if ($$(k)) $$(k).value = ""; });
          if ($$("sop-save-btn")) $$("sop-save-btn").textContent = "新建 SOP";
          if ($$("sop-edit-cancel")) $$("sop-edit-cancel").style.display = "none";
        }
        async function sopSave() {
          const title = (($$("sop-new-title") || {}).value || "").trim();
          const cat = (($$("sop-new-cat") || {}).value || "").trim();
          const owner = (($$("sop-new-owner") || {}).value || "").trim();
          const body = (($$("sop-new-body") || {}).value || "").trim();
          if (!title || !body) { toast("标题、正文必填", "err"); return; }
          // 编辑时分类/负责人一律提交（含空串）→ 才能「清空」这两个字段（之前 if (cat) 会跳过空值 = 清不掉）
          const changes = { title: title, body: body, category: cat, owner: owner };
          const r = await api("PUT", "/sops/" + encodeURIComponent(sopEditing.id),
                              { changes: changes, expected_version: sopEditing.version }, null);
          if (r.j.ok) { toast("已保存 " + sopEditing.id + "（v" + r.j.version + "）"); sopEditCancel(); }
          else if (r.status === 409) toast("有人先改过（当前 v" + r.j.current_version + "），请重新点编辑再改", "err");
          else toast("保存失败：" + (r.j.error || r.status), "err");
          loadSops(); loadSummary();
        }
        async function sopVersions(id) {
          const r = await api("GET", "/sops/" + encodeURIComponent(id) + "/versions", null, null);
          if (r.status !== 200) { toast("读取版本失败：" + (r.j.error || r.status), "err"); return; }
          const rows = r.j.versions || [];
          if (!rows.length) { toast(id + "：无版本记录"); return; }
          const events = r.j.events || [];
          let h = '<div class="kg-box" style="margin-bottom:8px"><b>版本历史 ' + esc(id) + '</b>（正文快照 ' + rows.length + ' 条）</div>';
          h += '<table><tr><th>版本</th><th>时间</th><th>操作人</th><th>原因</th><th>正文</th></tr>';
          rows.forEach(function (v) {
            h += '<tr><td>v' + esc(v.version) + '</td><td>' + esc(v.at || "") + '</td><td>' + esc(v.actor_role || "") + '</td><td>' + esc(v.reason || "") + '</td>'
              + '<td><button class="kg-btn sm" data-kg-act="sop-version-view" data-kg-id="' + esc(id) + '" data-kg-ver="' + esc(v.version) + '">查看</button></td></tr>';
          });
          h += '</table>';
          if (events.length) {
            h += '<div class="kg-box" style="margin:8px 0"><b>状态事件</b></div><table><tr><th>时间</th><th>动作</th><th>版本</th><th>操作人</th><th>原因</th></tr>';
            events.forEach(function (e) {
              h += '<tr><td>' + esc(e.at || "") + '</td><td>' + esc(e.action || "") + '</td><td>v' + esc(e.version) + '</td><td>' + esc(e.actor_role || "") + '</td><td>' + esc(e.reason || "") + '</td></tr>';
            });
            h += '</table>';
          }
          h += '<div id="kg-sop-version-box" class="kg-box" style="margin-top:8px"></div>';
          const el = $$("sops");
          // 在 SOP 列表上方插入一个临时详情区（不破坏列表）
          let box = $$("sop-detail");
          if (!box) { box = document.createElement("div"); box.id = "kg-sop-detail"; box.className = "kg-box"; box.style.marginBottom = "10px"; el.parentNode.insertBefore(box, el); }
          $$("sop-detail").innerHTML = h;
        }
        async function sopVersionView(id, ver) {
          const r = await api("GET", "/sops/" + encodeURIComponent(id) + "/versions/" + encodeURIComponent(ver), null, null);
          const box = $$("sop-version-box");
          if (!box) return;
          if (r.status !== 200) { box.innerHTML = '<div class="kg-empty">读取 v' + esc(ver) + ' 失败：' + esc(r.j.error || r.status) + '</div>'; return; }
          const s = r.j.snapshot || {};
          box.innerHTML = '<div class="kg-box"><b>v' + esc(ver) + ' 正文</b>（' + esc((r.j.meta || {}).at || "") + '）</div><pre class="kg-detail">' + esc(String(s.body || "")) + '</pre>';
        }
        async function createSop() {
          const sid = (($$("sop-new-id") || {}).value || "").trim();
          const title = (($$("sop-new-title") || {}).value || "").trim();
          const cat = (($$("sop-new-cat") || {}).value || "").trim();
          const owner = (($$("sop-new-owner") || {}).value || "").trim();
          const body = (($$("sop-new-body") || {}).value || "").trim();
          if (!sid || !title || !body) { toast("sop_id、标题、正文必填", "err"); return; }
          const payload = { sop_id: sid, title: title, body: body };
          if (cat) payload.category = cat;
          if (owner) payload.owner = owner;
          const r = await api("POST", "/sops", payload, null);
          if (r.j.ok) {
            toast("已新建 " + (r.j.sop_id || sid) + "（draft）");
            ["sop-new-id","sop-new-title","sop-new-cat","sop-new-owner","sop-new-body"].forEach(function (k) { const el = $$(k); if (el) el.value = ""; });
          } else toast("新建失败：" + (r.j.error || r.status), "err");
          loadSops(); loadSummary();
        }
        async function sopCreateOrSave() {
          if (sopEditing) return await sopSave();
          return await createSop();
        }
        async function sopSubmit(id) {
          const r = await api("POST", "/sops/" + encodeURIComponent(id) + "/submit-review", {}, null);
          if (r.j.ok) toast("已送审 " + id + "（in_review）"); else toast("送审失败：" + (r.j.error || r.status), "err");
          loadSops(); loadSummary();
        }
        function _sopAfterAction(r, id, doneWord, doneStatus) {
          // 单步还是等审批：看后端返回的 status / approval_status（strict 模式下票是 pending，不能谎报已生效）
          const j = r.j || {};
          if (!j.ok) { toast(doneWord + "失败：" + (j.error || r.status), "err"); return; }
          if (j.finalized && j.finalized.error) { toast(doneWord + "失败（审批已通过但执行被拒）：" + j.finalized.error, "err"); return; }
          if (j.status === doneStatus) { toast("已" + doneWord + " " + id + "（" + doneStatus + "）"); return; }
          if (j.approval_id) toast("已提交" + doneWord + "审批（票 " + j.approval_id + "，状态 " + (j.approval_status || "pending") + "）——到「审批记录」批准后生效");
          else toast("已提交" + doneWord + " " + id + "（当前 " + (j.status || "未变") + "）");
        }
        async function sopPublish(id) {
          if (!confirm("确定发布 " + id + " 吗？（发布后该 SOP 生效为 published；之后只能废弃）")) return;
          const r = await api("POST", "/sops/" + encodeURIComponent(id) + "/publish", whoPrincipal ? { approver_id: whoPrincipal } : {}, null);
          _sopAfterAction(r, id, "发布", "published");
          loadSops(); loadSummary(); loadApprovals();
        }
        async function sopDeprecate(id) {
          if (!confirm("确定废弃 " + id + " 吗？")) return;
          const r = await api("POST", "/sops/" + encodeURIComponent(id) + "/deprecate", {}, null);
          _sopAfterAction(r, id, "废弃", "deprecated");
          loadSops(); loadSummary(); loadApprovals();
        }
        async function sopDelete(id) {
          if (!confirm("确定删除草稿 " + id + " 吗？（只对从未送审的草稿允许；软删除，之后可在「deleted」里恢复）")) return;
          const r = await api("DELETE", "/sops/" + encodeURIComponent(id), null, null);
          if (r.j.ok) toast("已删除 " + id + "（deleted，可恢复）"); else toast("删除失败：" + (r.j.error || r.status), "err");
          loadSops(); loadSummary();
        }
        async function sopRestore(id) {
          const r = await api("POST", "/sops/" + encodeURIComponent(id) + "/restore", {}, null);
          if (r.j.ok) toast("已恢复 " + id + "（draft）"); else toast("恢复失败：" + (r.j.error || r.status), "err");
          loadSops(); loadSummary();
        }
        async function loadEvents() {
          const r = await api("GET", "/events?limit=200", null, null);
          const el = $$("events");
          if (r.status !== 200) { el.innerHTML = '<div class="kg-empty">加载失败：' + esc(r.j.error || r.status) + '</div>'; return; }
          let rows = r.j.events || [];
          const qe = _q("eq");
          if (qe) rows = rows.filter(function (e) { return _hit(qe, [e.fault_code, e.device_type, e.device_model, e.software_version, e.error_layer, e.symptom_text, e.event_id]); });
          rows = rows.slice().sort(function (a, b) { return String(b.last_occurred_at || "").localeCompare(String(a.last_occurred_at || "")); });
          if (!rows.length) { el.innerHTML = '<div class="kg-empty">（没有匹配的事件）</div>'; return; }
          let h = '<table><tr><th>最近发生</th><th>错误码</th><th>层</th><th>设备/型号/版本</th><th>合并数</th><th>症状</th><th>事件ID</th></tr>';
          rows.forEach(function (e) {
            h += '<tr><td>' + esc(e.last_occurred_at) + '</td><td>' + esc(e.fault_code) + '</td><td>' + esc(e.error_layer) + '</td><td>' + esc(e.device_type) + ' / ' + esc(e.device_model) + ' v' + esc(e.software_version) + '</td><td>' + esc(e.count) + '</td><td>' + esc(String(e.symptom_text || "").slice(0, 120)) + '</td><td>' + esc(e.event_id) + '</td></tr>';
          });
          el.innerHTML = h + '</table>';
        }
        async function loadFeedbacks() {
          const r = await api("GET", "/feedback", null, null);
          const el = $$("feedbacks");
          if (r.status !== 200) { el.innerHTML = '<div class="kg-empty">加载失败：' + esc(r.j.error || r.status) + '</div>'; return; }
          let rows = r.j.feedback || [];
          const qf = _q("fq"), tf = _q("fft");
          if (tf) rows = rows.filter(function (f) { return String(f.type || "").toLowerCase() === tf; });
          if (qf) rows = rows.filter(function (f) { return _hit(qf, [f.case_id, f.type, f.reported_by_role, f.feedback_id, f.event_id]); });
          rows = rows.slice().sort(function (a, b) { return String(b.observed_at || "").localeCompare(String(a.observed_at || "")); });
          if (!rows.length) { el.innerHTML = '<div class="kg-empty">（没有匹配的反馈）</div>'; return; }
          let h = '<table><tr><th>时间</th><th>最终结论</th><th>状态</th><th>案例</th><th>环境</th><th>版本</th><th>处置</th><th>反馈人</th><th>feedback_id</th></tr>';
          rows.forEach(function (f) {
            const ft = f.final_type || f.corrected_type || f.type || "";
            const v = (f.valid === false) ? ("未计分" + (f.valid_reason ? "：" + f.valid_reason : "")) : "有效";
            const orig = (ft !== f.type) ? ("（原 " + f.type + "）") : "";
            h += '<tr><td>' + esc(f.observed_at) + '</td><td>' + statusPill(ft) + esc(orig) + '</td><td>' + esc(v) + '</td><td>' + esc(f.case_id) + '</td><td>' + esc(f.environment || "unknown") + '</td><td>' + esc(f.case_version == null || f.case_version === 0 ? "未绑定" : ("v" + f.case_version)) + '</td><td>' + esc(f.disposition_id || "") + '</td><td>' + esc(f.reported_by_role) + '</td><td>' + esc(f.feedback_id) + '</td></tr>';
          });
          el.innerHTML = h + '</table>';
        }
        async function sendVerify(id) {
          const r = await api("POST", "/cases/transition", { case_id: id, to: "verifying", trigger: "T2_console", actor_role: "console" }, null);
          if (r.j.ok) toast("已送验证：" + id); else toast("送验证失败：" + (r.j.error || r.status), "err");
          loadCases(); loadSummary();
        }
        async function activateCase(id) {
          if (!confirm("确定把 " + id + " 转正为 active（生效）吗？" + "（候选会一步走完 送验证→转正）")) return;
          const r = await api("POST", "/cases/activate", { case_id: id, actor_role: "console" }, null);
          if (r.j.ok) toast("已转正生效：" + id); else toast("转正失败：" + (r.j.error || r.status), "err");
          loadCases(); loadSummary();
        }
        async function revokeReverse(id) {
          if (!confirm("确定撤销逆向记录 " + id + " 吗？（撤销后这条拦截失效）")) return;
          const r = await api("POST", "/reverses/revoke", { reverse_id: id }, null);
          if (r.j.ok) toast(r.j.auto_decided ? ("已撤销：" + id) : ("已申请撤销 " + id + "：审批票 " + (r.j.approval_id || "") + " 批准后自动撤销")); else toast("撤销失败：" + (r.j.error || r.status), "err");
          loadReverses(); loadApprovals(); loadSummary();
        }
        async function loadFlywheel() {
          const el = $$("flywheel");
          if (!el) return;
          const r = await api("GET", "/flywheel/report?window=30", null, null);
          if (r.status !== 200) { el.innerHTML = '<div class="kg-empty">加载失败：' + esc(r.j.error || r.status) + '</div>'; return; }
          const j = r.j || {};
          let faults = j.faults || [];
          const qfw = _q("fwq");
          if (qfw) faults = faults.filter(function (f) { return _hit(qfw, [f.module, f.fault_code, (f.suggestion || []).join(" "), JSON.stringify(f.versions || {})]); });
          let h = '<div class="kg-empty" style="text-align:left">' + esc(j.basis_note || "") + '</div>';
          if (!faults.length) { h += '<div class="kg-empty">（窗口内暂无数据）</div>'; }
          else {
            h += '<table><tr><th>模块</th><th>故障码</th><th>事件</th><th>重复</th><th>复发</th><th>未解决</th><th>已解决</th><th>隔离</th><th>版本分布</th><th>建议</th><th>操作</th></tr>';
            faults.slice(0, 30).forEach(function (f) {
              h += '<tr class="kg-row" data-kg-json="' + encodeURIComponent(JSON.stringify(f)) + '"><td>' + esc(f.module || "(未分类)") + '</td><td>' + esc(f.fault_code) + '</td><td>' + esc(f.events) + '</td><td>' + esc(f.duplicates) + '</td><td>' + esc(f.recurrence) + '</td><td>' + esc(f.unresolved) + '</td><td>' + esc(f.resolved) + '</td><td>' + esc(f.quarantine) + '</td><td>' + esc(JSON.stringify(f.versions || {})) + '</td><td>' + esc((f.suggestion || []).join("；")) + '</td><td><button class="kg-btn sm primary" data-kg-act="fw-improve" data-kg-id="' + esc(f.fault_code) + '">生成改进建议</button></td></tr>';
            });
            h += '</table>';
          }
          const cands = j.sop_candidates || [];
          h += '<h2 style="margin:14px 0 8px">可写 SOP 的稳定案例</h2>';
          if (!cands.length) h += '<div class="kg-empty">（暂无）</div>';
          else {
            h += '<table><tr><th>case_id</th><th>故障码</th><th>验证等级</th><th>信任分</th><th>标题</th><th>操作</th></tr>';
            cands.slice(0, 20).forEach(function (c) {
              h += '<tr><td>' + esc(c.case_id) + '</td><td>' + esc(c.fault_code) + '</td><td>' + esc(c.verification_level) + '</td><td>' + esc(c.trust_index) + '</td><td>' + esc(c.title) + '</td><td><button class="kg-btn sm" data-kg-act="fw-sop" data-kg-id="' + esc(c.case_id) + '" data-kg-fc="' + esc(c.fault_code) + '">生成 SOP 草稿</button></td></tr>';
            });
            h += '</table>';
          }
          el.innerHTML = h;
        }
        async function fwImprove(id, btn) {
          let row = {};
          try { row = JSON.parse(decodeURIComponent(btn.closest("tr").getAttribute("data-kg-json") || "%7B%7D")); } catch (e) { row = {}; }
          const r = await api("POST", "/proposals/draft", { fault_code: id, row: row }, null);
          if (r.j.ok) toast(r.j.existing ? ("已有未处理的改进建议：" + r.j.proposal_id) : ("已生成改进建议草稿：" + r.j.proposal_id + "（到提案 tab 查看/处理）")); else toast("生成失败：" + (r.j.error || r.status), "err");
          loadProposals(); loadSummary();
        }
        async function fwSop(id, fc) {
          const r = await api("POST", "/sops/from_cases", { case_ids: [id], fault_code: fc || "" }, null);
          if (r.j.ok) toast("已生成 SOP 草稿：" + r.j.sop_id + "（到 SOP 库查看）"); else toast("生成失败：" + (r.j.error || r.status), "err");
          loadSops(); loadSummary();
        }
        async function loadNotifySettings() {
          const el = $$("notify-cur");
          if (!el) return;
          const r = await api("GET", "/settings/notify", null, null);
          if (r.status !== 200) { el.textContent = "读取失败：" + (r.j.error || r.status); return; }
          const j = r.j || {};
          el.textContent = j.enabled ? ("当前有效配置（来源：" + j.source + "）：" + (j.webhook_masked || "")) : "未配置企微 Webhook（可在下面粘贴并保存）";
        }
        async function saveNotifySettings() {
          const inp = $$("notify-url");
          const url = inp ? (inp.value || "").trim() : "";
          const r = await api("PUT", "/settings/notify", { wecom_webhook_url: url }, null);
          if (r.j.ok) { toast(url ? "已保存（即时生效）" : "已清空（回退环境变量）"); if (inp) inp.value = ""; } else toast("保存失败：" + (r.j.error || r.status), "err");
          loadNotifySettings();
        }
        async function testNotify() {
          const r = await api("POST", "/settings/notify/test", {}, null);
          if (r.j.ok) toast("已发送测试消息（来源：" + (r.j.source || "") + "）"); else toast("测试失败：" + (r.j.error || "发送失败"), "err");
        }
        function refreshAll() { loadSummary(); loadHealth(); loadApprovals(); loadCases(); loadProposals(); loadReverses(); loadNotes(); loadSops(); loadEvents(); loadFeedbacks(); loadFlywheel(); loadNotifySettings(); }

        page.addEventListener("click", function (e) {
          const tabBtn = e.target.closest(".kg-tab");
          if (tabBtn) {
            page.querySelectorAll(".kg-tab").forEach(function (x) { x.classList.remove("on"); });
            tabBtn.classList.add("on");
            const name = tabBtn.getAttribute("data-kg-t");
            page.querySelectorAll(".kg-pane").forEach(function (p) { p.classList.toggle("on", p.id === "kg-pane-" + name); });
            return;
          }
          const btn = e.target.closest("[data-kg-act]");
          if (!btn) {
            const row = e.target.closest("tr.kg-row");
            if (row) {
              const caseLink = row.querySelector('[data-kg-act="case"]');
              if (caseLink) showCase(caseLink.getAttribute("data-kg-id"));
              else toggleRowDetail(row);
            }
            return;
          }
          const act = btn.getAttribute("data-kg-act");
          const id = btn.getAttribute("data-kg-id") || "";
          if (act === "case") { e.preventDefault(); showCase(id); }
          else if (act === "close-case") closeCase();
          else if (act === "decide-approve") decide(id, "approve");
          else if (act === "decide-reject") decide(id, "reject");
          else if (act === "reject-prop") rejectProp(id);
          else if (act === "load-health") loadHealth();
          else if (act === "load-approvals") loadApprovals();
          else if (act === "load-cases") loadCases();
          else if (act === "load-proposals") loadProposals();
          else if (act === "load-reverses") loadReverses();
          else if (act === "load-notes") loadNotes();
          else if (act === "read-all-notes") readAllNotes();
          else if (act === "load-sops") loadSops();
          else if (act === "create-sop") sopCreateOrSave();
          else if (act === "sop-edit") sopEdit(id);
          else if (act === "sop-edit-cancel") sopEditCancel();
          else if (act === "sop-versions") sopVersions(id);
          else if (act === "sop-version-view") sopVersionView(id, btn.getAttribute("data-kg-ver") || "");
          else if (act === "sop-submit") sopSubmit(id);
          else if (act === "sop-publish") sopPublish(id);
          else if (act === "sop-deprecate") sopDeprecate(id);
          else if (act === "sop-delete") sopDelete(id);
          else if (act === "sop-restore") sopRestore(id);
          else if (act === "load-events") loadEvents();
          else if (act === "load-feedbacks") loadFeedbacks();
          else if (act === "send-verify") sendVerify(id);
          else if (act === "activate-case") activateCase(id);
          else if (act === "revoke-reverse") revokeReverse(id);
          else if (act === "register-reverse") registerReverse();
          else if (act === "confirm-reverse") confirmReverse(id);
          else if (act === "apply-prop") applyProp(id);
          else if (act === "read-note") readNote(id);
          else if (act === "toggle-notes-all") toggleNotesAll();
          else if (act === "goto-case") gotoCase(id);
          else if (act === "load-flywheel") loadFlywheel();
          else if (act === "fw-improve") fwImprove(id, btn);
          else if (act === "fw-sop") fwSop(id, btn.getAttribute("data-kg-fc") || "");
          else if (act === "load-notify-settings") loadNotifySettings();
          else if (act === "save-notify") saveNotifySettings();
          else if (act === "test-notify") testNotify();
        });
        const _filterMap = { "kg-hq": "loadHealth", "kg-aq": "loadApprovals", "kg-ast": "loadApprovals", "kg-cq": "loadCases", "kg-pq": "loadProposals", "kg-pst": "loadProposals", "kg-sq": "loadSops", "kg-sst": "loadSops", "kg-nq": "loadNotes", "kg-rq": "loadReverses", "kg-rst": "loadReverses", "kg-eq": "loadEvents", "kg-fq": "loadFeedbacks", "kg-fft": "loadFeedbacks", "kg-fwq": "loadFlywheel" };
        const _filterFns = { loadHealth: loadHealth, loadApprovals: loadApprovals, loadCases: loadCases, loadProposals: loadProposals, loadSops: loadSops, loadNotes: loadNotes, loadReverses: loadReverses, loadEvents: loadEvents, loadFeedbacks: loadFeedbacks, loadFlywheel: loadFlywheel };
        function _onFilterInput(e) {
          const id = e.target && e.target.id;
          const fn = id && _filterMap[id] ? _filterFns[_filterMap[id]] : null;
          if (fn) fn();
        }
        page.addEventListener("input", _onFilterInput);
        page.addEventListener("change", _onFilterInput);
        $$("cstatus").addEventListener("change", loadCases);
        loadWhoami();
        refreshAll();
        return { dispose: function () { disposed = true; } };
      },
    },
  ],
};
