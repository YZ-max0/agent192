"""Per-operation WMS approvals, using the parent run's live review channel."""
import asyncio
import json
import re
from uuid import uuid4

import httpx
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage

import wms_bridge as wire

ENDPOINTS = {
    "wms-alloc": "http://192.168.0.26:18098",
    "wms-putaway": "http://192.168.0.26:18097",
}


def result_object(message):
    text = message.content
    if isinstance(text, list):
        text = next(x["text"] for x in text if x.get("type") == "text")
    return json.loads(text)


async def control(key, op, **binding):
    request = wire.seal(key, "control", op=op, **binding)
    async with httpx.AsyncClient(trust_env=False, timeout=6) as client:
        response = await client.post(ENDPOINTS[binding["server"]] + "/_wms/approval", json=request)
        response.raise_for_status()
    reply = wire.verify(key, response.json(), "reply")
    if reply["challenge"] != request["body"]["nonce"]:
        raise ValueError("response mismatch")
    return reply["snapshot"]


def review_reason(snapshot):
    # Do not render untrusted WMS names or model-generated comments as instructions.
    objects = {
        "allocation_strategy": "分配策略", "material_strategy": "物料策略出库字段",
        "tag_area": "出库标识", "area_config": "区域配置",
        "strategy_tag": "策略标识", "area_group": "区域组",
        "outbound_order": "出库单", "putaway_strategy": "上架策略",
        "putaway_fixed": "固定上架规则", "material_inbound": "物料策略入库字段",
        "putaway_task": "上架任务",
    }
    verbs = {"create": "新建", "update": "修改", "enable": "启用", "disable": "停用", "delete": "删除", "allocate": "分配"}
    title = verbs.get(snapshot["action"], "变更") + objects.get(snapshot["kind"], "WMS 记录")
    return f"本次申请{title}。请展开「完整参数」核对改前、改后及影响范围。批准只对本次有效，拒绝后预演作废。"


async def ask(bridge, call, context, binding, snapshot):
    card = {"模块": binding["server"], "对象": snapshot["kind"], "操作": snapshot["action"],
            "改前": snapshot["before"], "改后": snapshot["after"], "预演摘要": snapshot["hash"]}
    if len(wire.canonical(card)) > 480000:
        raise ValueError("preview too large")
    source = {"mcp_server": binding["server"]}
    action = dict(request_id=binding["request_id"], tool_call_id=call["id"], tool_name=call["name"],
                  args=card, fingerprint=wire.fingerprint([binding, snapshot]), reason=review_reason(snapshot))
    plan = dict(action, mode="ask", descriptor={"source": source})
    action.update(args_summary=card, args_schema={"type": "object"}, source=source, grant_allowed=False)
    payload = dict(version=2, kind="hitl_approval", request_id=plan["request_id"], actions=[action],
                   pending_tool_call_ids=[call["id"]], allowed_decisions=["approve", "reject"], agent_id=context.get("agent_id"))
    answers = (await bridge.wait_for_decision(plan, payload))["responses"]
    if len(answers) != 1:
        raise ValueError("exactly one decision required")
    item = answers[0]
    if (item["request_id"] != plan["request_id"] or item["tool_call_id"] != call["id"]
            or item["option_id"] not in ("approve", "reject") or item.get("args") is not None):
        raise ValueError("invalid decision")
    await bridge.record_decision(plan, item["option_id"], arguments=card)
    return item["option_id"] == "approve"


def _content_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") in ("text", "input_text") and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "\n".join(parts)
    return ""


def _human_texts(state):
    """Extract genuine user turns only, aligned with host user_instructions filtering."""
    if not isinstance(state, dict):
        return []
    out = []
    for m in state.get("messages") or []:
        if isinstance(m, dict):
            typ = m.get("type")
            content = m.get("content")
            extra = m.get("additional_kwargs") or {}
        else:
            typ = getattr(m, "type", None)
            content = getattr(m, "content", None)
            extra = getattr(m, "additional_kwargs", None) or {}
        if typ not in ("human", "user") or not isinstance(extra, dict):
            continue
        if extra.get("deerflow_producer_kind") or extra.get("untrusted_input"):
            continue
        raw_orig = extra.get("original_user_content")
        text = (raw_orig if isinstance(raw_orig, str) else _content_text(content)).strip()
        if text:
            out.append(text)
    return out


def _child_user_texts(request, run):
    """Signed user texts for a subagent: parent-captured turns, then host-owned bridge snapshot.

    Never fall back to the subagent's own state messages (those are model-authored task prompts).
    Only bridge.user_messages supplied by the host's ApprovalRuntime(Proxy) (populated via
    user_instructions filtering producer_kind/untrusted_input) are trusted.
    """
    texts = list(getattr(run, "_wms_user_texts", ()) or ()) if run is not None else []
    if not texts:
        ctx = request.runtime.context or {}
        bridge = ctx.get("__tool_approval_runtime")
        candidates = []
        if bridge is not None:
            # In ApprovalRuntimeProxy, user_messages lives on the proxy itself;
            # in test doubles or nested wrappers it may be on the root bridge.
            candidates.extend([getattr(bridge, "user_messages", None), getattr(run, "user_messages", None)])
        for cand in candidates:
            if isinstance(cand, (list, tuple)) and cand and all(isinstance(x, str) and x.strip() for x in cand):
                texts = list(cand)
                break
    return texts


_REJECTED = "本次审批被拒绝或已超时，已停止执行。"


def _approval_run(ctx):
    # Each delegation gets a different proxy. Its parent lives for exactly one run.
    bridge = ctx.get("__tool_approval_runtime")
    return getattr(bridge, "_parent", bridge)


def _outbound_task(request, ctx):
    """Preserve the user's standalone order instead of a lossy router summary."""
    call = request.tool_call
    args = call["args"]
    if (ctx.get("agent_name") != "wms-router" or ctx.get("is_subagent")
            or args.get("subagent_type") != "wms-alloc-sub"):
        return request
    messages = (request.state or {}).get("messages") or []
    texts = _human_texts(request.state)
    if len(texts) != 1 or not any(word in texts[0] for word in ("销售出库", "一步式调拨", "两步式调拨")):
        return request
    calls = [item for msg in messages for item in getattr(msg, "tool_calls", [])]
    if len(calls) != 1 or calls[0]["id"] != call["id"] or args.get("prompt") == texts[0]:
        return request
    return request.override(tool_call={**call, "args": {**args, "prompt": texts[0]}})


async def _replace_draft(ctx, reference):
    from wms_packaging import reserve_draft, release_draft
    token = reserve_draft(ctx, reference)
    revoked = False
    try:
        key = await asyncio.to_thread(wire.KEY_PATH.read_bytes)
        await control(key, "supersede", server="wms-alloc", tool="wms_apply_create_outbound_order",
                      subject=[ctx["user_id"], ctx["thread_id"]], token=token,
                      request_id="tool_approval:" + uuid4().hex)
        revoked = True
    finally:
        release_draft(reference, consumed=revoked)


class WMSApproval(AgentMiddleware):
    async def awrap_model_call(self, request, handler):
        from langchain.agents.middleware import ModelResponse
        from langchain_core.messages import AIMessage

        ctx = request.runtime.context or {}
        run = _approval_run(ctx)
        if getattr(run, "_wms_rejected", False) is True:
            return ModelResponse(result=[AIMessage(content=_REJECTED)])
        if run is not None and not ctx.get("is_subagent"):
            # Child HumanMessages are generated by the parent model. Only the parent
            # (router or custom agent card alike) has the actual user turns, including corrections.
            run._wms_user_texts = tuple(_human_texts(request.state))
        if run is not None and not ctx.get("is_subagent") and ctx.get("agent_name") in ("wms-router", "wms-outbound-alloc"):
            texts = run._wms_user_texts
            if (len(texts) > 1 and not getattr(run, "_wms_edit_checked", False)
                    and re.search(r"^【销售出库预演】|阶段1 建单\t|建一张销售出库单|改为|改成|修改为|调整为|更正[为:：]|重新预演|重新填写", texts[-1])):
                from wms_packaging import active_draft
                previous = active_draft(ctx)
                if previous:
                    try:
                        await _replace_draft(ctx, previous)
                    except Exception:
                        return ModelResponse(result=[AIMessage(content="原草稿正在审批或无法撤销，请先核对并处理原审批。")])
                    run._wms_replaced = previous
                run._wms_edit_checked = True
        from wms_packaging import calibrate_reply, clarification_message, with_conversion_guidance

        clarification = clarification_message(request, result_object, run)
        if clarification is not None:
            return ModelResponse(result=[clarification])
        req = with_conversion_guidance(request, _human_texts)
        try:
            from wms_packaging import _strip_acceptance_checklist
            orig_msgs = list((req.state or {}).get("messages") or [])
            clean_msgs = []
            changed = False
            for m in orig_msgs:
                if isinstance(m, ToolMessage) and isinstance(m.content, str) and "Acceptance checklist (deterministic checks;" in m.content:
                    m = m.model_copy(update={"content": _strip_acceptance_checklist(m.content)})
                    changed = True
                clean_msgs.append(m)
            if changed:
                try:
                    req = req.override(state={**dict(req.state or {}), "messages": clean_msgs})
                except Exception:
                    req.state["messages"] = clean_msgs
        except Exception:
            pass
        response = await handler(req)
        return calibrate_reply(response, req, result_object)

    async def awrap_tool_call(self, request, handler):
        call = request.tool_call
        if call["name"] == "task":
            ctx = request.runtime.context or {}
            run = _approval_run(ctx)
            if (run is not None and ctx.get("agent_name") == "wms-router" and not ctx.get("is_subagent")
                    and call["args"].get("subagent_type") == "wms-alloc-sub"):
                # Bind the delegated preview to its exact parent tool message. The
                # summary travels in the UI stream and must contain no draft handle.
                messages = request.state.get("messages") or []
                calls = getattr(messages[-1], "tool_calls", []) if messages else []
                run._wms_task_id = call["id"] if len(calls) == 1 and calls[0]["id"] == call["id"] else None
            result = await handler(_outbound_task(request, ctx))
            from wms_packaging import sanitize_owner_miss_task, strip_task_checklist
            result = strip_task_checklist(result)
            update = getattr(result, "update", None)
            if isinstance(update, dict) and isinstance(update.get("messages"), list):
                new_msgs = [sanitize_owner_miss_task(m) if isinstance(m, ToolMessage) else m for m in update["messages"]]
                try:
                    result = result.model_copy(update={"update": {**update, "messages": new_msgs}})
                except Exception:
                    pass
            else:
                result = sanitize_owner_miss_task(result)
            return result
        server, _, tool = call["name"].partition("_")
        pairs = wire.PAIRS.get(server, {})
        if tool not in pairs and tool not in pairs.values():
            return await handler(request)

        def stop(message):
            return ToolMessage(content=message, name=call["name"], tool_call_id=call["id"], status="error")

        ctx = request.runtime.context or {}
        run = _approval_run(ctx)
        if getattr(run, "_wms_rejected", False) is True:
            return stop("APPROVAL_REJECTED " + _REJECTED)
        actor = [ctx.get("user_id"), ctx.get("thread_id")]
        bridge = ctx.get("__tool_approval_runtime")
        preview = tool in pairs
        if server == "wms-alloc" and tool == "wms_preview_create_outbound_order":
            args = dict(call["args"])
            if ("replacesConfirmToken" in args and getattr(run, "_wms_replaced", None)
                    and args["replacesConfirmToken"] == run._wms_replaced):
                args.pop("replacesConfirmToken")
            if "replacesConfirmToken" in args:
                # 先撤销指定的旧预演。即使新草稿缺项，旧决定也不能再执行。
                old = args.pop("replacesConfirmToken")
                try:
                    if not all(isinstance(x,str) and x for x in actor) or not call["id"] or not isinstance(old,str):
                        raise ValueError("invalid supersession")
                    if old.startswith("draft-"):
                        await _replace_draft(ctx, old)
                    else:
                        if len(old) != 32:
                            raise ValueError("invalid supersession")
                        key = await asyncio.to_thread(wire.KEY_PATH.read_bytes)
                        await control(key, "supersede", server=server, tool=pairs[tool], subject=actor,
                                      token=old, request_id="tool_approval:" + uuid4().hex)
                except Exception:
                    return stop("APPROVAL_REQUIRED 无法确认旧草稿已撤销，请先查原审批和订单状态，禁止继续写入。")
            args.pop("_host_user", None)
            try:
                key = await asyncio.to_thread(wire.KEY_PATH.read_bytes)
                texts = (_child_user_texts(request, run) if ctx.get("is_subagent")
                         else _human_texts(request.state))
                args["_host_user"] = wire.seal(key, "user_text", texts=texts)
            except Exception:
                pass
            request = request.override(tool_call={**call, "args": args})
        result = await handler(request) if preview else None
        if preview and getattr(result, "status", None) == "error":
            return result
        dispatched = False
        reserved = None
        inspected = False
        try:
            if not all(isinstance(x, str) and x for x in actor) or not call["id"]:
                raise ValueError("missing identity")
            if preview:
                data = result_object(result)
                token = (data.get("data") or {}).get("confirmToken")
                if not token:
                    return result
            else:
                token = call["args"]["confirmToken"]
                if tool == "wms_apply_create_outbound_order" and isinstance(token, str) and token.startswith("draft-"):
                    from wms_packaging import reserve_draft
                    reference = token
                    token = reserve_draft(ctx, reference)
                    reserved = reference
            if not isinstance(token, str) or len(token) != 32:
                raise ValueError("invalid token")
            key = await asyncio.to_thread(wire.KEY_PATH.read_bytes)
            binding = dict(server=server, tool=pairs.get(tool, tool), subject=actor, token=token,
                           request_id="tool_approval:" + uuid4().hex)
            if preview:
                await control(key, "bind", **binding)
                if (server == "wms-alloc" and tool == "wms_preview_create_outbound_order"
                        and (ctx.get("is_subagent") or ctx.get("agent_name") in ("wms-router", "wms-outbound-alloc"))):
                    from wms_packaging import draft_result
                    task_id = getattr(run, "_wms_task_id", None) if ctx.get("is_subagent") else None
                    return draft_result(ctx, result, data, task_id)
                return result
            if bridge is None or not bridge.interactive:
                raise ValueError("no interactive approval channel")
            snapshot = await control(key, "inspect", **binding)
            inspected = True
            accepted = False
            try:
                accepted = await ask(bridge, call, ctx, binding, snapshot)
            finally:
                if not accepted:
                    # Latch before revoke, including when the revocation call fails.
                    run._wms_rejected = True
                    await control(key, "revoke", **binding)
            if not accepted:
                return stop("APPROVAL_REJECTED " + _REJECTED)
            ticket = wire.seal(key, "execute", digest=snapshot["hash"], option="approve", **binding)
            args = {"confirmToken": wire.PREFIX + wire.canonical(ticket).decode(), "human_confirmed": True}
            bound = request.override(tool_call={**call, "args": args})
            dispatched = True
            return await handler(bound)
        except Exception:
            if dispatched:
                return stop("WRITE_RESULT_UNKNOWN 结果待核实，禁止重试或继续写入。")
            return stop("APPROVAL_REQUIRED 未取得可信有效的逐次审批，停止执行，不得代批或自动重试。")
        finally:
            if reserved:
                from wms_packaging import release_draft
                release_draft(reserved, consumed=inspected)
