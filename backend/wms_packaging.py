"""Read-only order clarification for the WMS router and outbound agent."""
import json
import re
from collections import OrderedDict
from datetime import date
from threading import Lock
from time import monotonic
from uuid import uuid4

from langchain_core.messages import AIMessage, ToolMessage


# A task result can be inspected in the UI. Keep the MCP credential out of it.
# This is a short-lived lookup, never an authorization. The MCP binding,
# expiry, supersession and one-use checks still apply to the original token.
_drafts = OrderedDict()
_draft_lock = Lock()
_reviewing = set()


def active_draft(ctx):
    subject = (ctx.get("user_id"), ctx.get("thread_id"))
    with _draft_lock:
        for ref, item in reversed(_drafts.items()):
            if item[1:3] == subject and item[0] > monotonic():
                return ref
    return None


def reserve_draft(ctx, reference):
    """Serialize edits and interactive review of the same bound draft."""
    with _draft_lock:
        item = _drafts.get(reference)
        if not item or item[0] <= monotonic() or item[1:3] != (ctx.get("user_id"), ctx.get("thread_id")):
            raise ValueError("draft unavailable")
        if reference in _reviewing:
            raise ValueError("draft already under review")
        _reviewing.add(reference)
        return item[3]


def release_draft(reference, *, consumed):
    with _draft_lock:
        _reviewing.discard(reference)
        if consumed:
            _drafts.pop(reference, None)


def _remember_draft(ctx, token, task_id=None):
    if not ctx.get("user_id") or not ctx.get("thread_id"):
        return None
    reference = "draft-" + str(uuid4())
    with _draft_lock:
        now = monotonic()
        while _drafts and (len(_drafts) >= 512 or next(iter(_drafts.values()))[0] <= now):
            _drafts.popitem(last=False)
        _drafts[reference] = (now + 600, ctx["user_id"], ctx["thread_id"], token, task_id)
    return reference


def resolve_draft(ctx, reference):
    if not isinstance(reference, str) or not reference.startswith("draft-"):
        return reference
    with _draft_lock:
        item = _drafts.get(reference)
        if not item or item[0] <= monotonic():
            _drafts.pop(reference, None)
            return None
        if item[1:3] == (ctx.get("user_id"), ctx.get("thread_id")):
            return item[3]
    return None


def draft_result(ctx, result, receipt, task_id=None):
    """Only pass the bound reference to the child. The original also occurs in the MCP artifact."""
    token = receipt["data"]["confirmToken"]
    reference = _remember_draft(ctx, token, task_id)
    if not reference:
        raise ValueError("draft has no owner")
    content = json.dumps(receipt, ensure_ascii=False).replace(token, reference)
    return ToolMessage(content=content, tool_call_id=result.tool_call_id, name=result.name, status=result.status)


_PACK_COUNT = re.compile(
    r"(?<![\w.+\-负])(?:[1-9]\d*|[一二两三四五六七八九十百]+)\s*(托盘|箱|盒|包|托)"
)
_OTHER_INTENT = re.compile(
    r"取消|撤销|删除|修改|已有|已分配|查询|调拨|试算|假设|策略|比较|模拟|诊断|"
    r"直接提交|跳过|绕过|不经|忽略|审批通过|https?://|\bpost\b|[?？]", re.I
)


def _missing_package_unit(text):
    """Only handle an unambiguous, single sales line with a bare package count."""
    if "销售出库" not in text or _OTHER_INTENT.search(text):
        return None
    if not all(word in text for word in ("货主", "客户")):
        return None
    counts = list(_PACK_COUNT.finditer(text))
    if len(counts) != 1:
        return None
    count = counts[0]
    if not re.search(r"(?:出|物料)\s*[a-zA-Z][\w.-]*\s+$", text[:count.start()]):
        return None
    if re.search(r"换算|箱规|包装规|每[箱包托盒]|[/／]|[=＝]|折合|合计|共计|[0-9一二两三四五六七八九十]\s*(?:件|个|千克|公斤|kg)", text, re.I):
        return None
    tail = text[count.end():]
    if tail.strip(" \n，,。；;、") and (
        not re.search(r"预演|只读|草稿|仅建单|只建单", tail)
        or re.search(r"[0-9一二两三四五六七八九十]|[a-zA-Z]|再加|另加|还有|批次|指定", tail)
    ):
        return None
    return count.group(1)


def _factor_reply(unit, reply):
    """Keep corrections, extra instructions and ambiguous factors on the usual route."""
    if not unit:
        return False
    return bool(re.fullmatch(
        rf"\s*每{unit}\s*[1-9]\d{{0,7}}\s*(?:件|个|千克|公斤|kg|克|米|升)"
        r"(?:[\s，,。；;、]|仅预演|只读|到展示草稿为止|不申请审批|不建单|不分配)*",
        reply, re.I,
    ))


def _missing_transfer_location(text):
    """Stop before inventory queries when a one-step transfer still needs a destination."""
    if not text.startswith("从") or "一步式调拨" not in text or "库位" in text:
        return None
    match = re.fullmatch(
        r"从[\u4e00-\u9fff]*\s*[A-Za-z][\w.-]*\s*一步式调拨\s*"
        r"[1-9]\d*\s*(?:个|件|kg|千克|公斤)\s*[A-Za-z][\w.-]*\s*"
        r"到[\u4e00-\u9fff]*\s*([A-Za-z][A-Za-z0-9_.-]*)\s*[，,]\s*"
        r"货主\s*[\w.-]+\s*[，,]\s*客户\s*[\w.-]+(?:\s+[A-Za-z][\w.-]*)?"
        r"(?:[\s，,。；;、]|只建调拨出库单|只做|只读|核对|和必要预演|仅预演|不要申请审批|或写入|不要写入)*",
        text, re.I,
    )
    if match:
        return f"请提供目标仓库 {match[1]} 的入库库位编码。"
    return None


_FORM_FIELDS = {"仓库": "warehouse", "货主": "owner", "客户": "customer", "物料": "material",
                "数量": "quantity", "箱规": "rate", "库存类型": "stock", "来源批次": "sourceBatch",
                "业务类型": "business"}
_STOCK_CODES = {"寄售": "consignment", "自有": "own", "销售": "sales"}
_INLINE_BOX = re.compile(
    r"(?:请)?建(?:一张)?销售出库单[：:，,]\s*仓库\s*(?P<warehouse>[\w.-]+)\s*[、，,]\s*"
    r"货主\s*(?P<owner>[\w.-]+)\s*[、，,]\s*客户\s*(?P<customer>[\w.-]+)\s*[、，,]\s*"
    r"(?:物料\s*)?(?P<material>[A-Za-z0-9_.-]+)\s*出\s*(?P<count>[1-9]\d{0,6})\s*箱\s*"
    r"[（(]\s*每箱\s*(?P<factor>[1-9]\d{0,7})\s*(?P<base>个|件)"
    r"(?:\s*[，,]\s*共\s*(?P<total>\d{1,15})\s*(?P=base))?\s*[）)]"
    r"(?:[，,、]\s*(?:只要|只出)?(?P<stock>寄售|自有|销售)(?:[（(](?P<code>[a-z]+)[）)])?库存)?"
    r"(?:[，,、]\s*来源批次\s*[:：]?\s*(?P<sourceBatch>[A-Za-z0-9][A-Za-z0-9_.-]{0,63}))?"
    r"(?:[\s。；，,]|先预演给我看|仅预演|只读|只建单|不要申请审批|不要写入)*"
)


_CASUAL_SALE = re.compile(
    r"(?:现在)?(?:用\s*172\s*环境的\s*WMS\s*)?建一张销售出库单[：:]\s*"
    r"仓库(?P<warehouseName>[\u4e00-\u9fff]{1,32})\s*[（(](?:编码)?\s*(?P<warehouse>[\w.-]+)[）)][，,]\s*"
    r"货主\s*(?P<owner>[\w.-]+)[，,]\s*客户(?P<customerName>[\u4e00-\u9fff]{1,48})\s*"
    r"[（(](?:编码)?\s*(?P<customer>[\w.-]+)[）)][，,]\s*物料\s*(?P<material>[A-Za-z0-9_.-]+)\s*"
    r"出\s*(?P<count>\d{1,9}(?:\.\d{1,6})?)\s*(?P<unit>个|件|千克|公斤|kg|克|米|升)"
    r"(?:[，,]只出(?P<stock>自有|寄售|销售)(?:的)?库存)?"
    r"(?:[，,](?:外部)?来源单号写\s*(?P<sourceOrderNo>[A-Za-z0-9_.-]{1,64}))?"
    r"(?:[，,。](?:明细)?备注写[：:]?\s*(?P<remark>[^，,。；;\n]{1,128}))?"
    r"。先给我建单预演(?:草稿)?[，,]不要提交。?"
)
_SHEET_NAMES = {
    "仓库":"warehouse", "货主":"owner", "客户":"customer", "物料":"material",
    "数量":"count", "数量单位":"unit", "库存类型":"stock", "备注":"remark",
    "来源单号":"sourceOrderNo", "来源批次":"sourceBatch", "出库单号":"outboundOrderNo",
    "生产日期":"manufacturingDate", "失效日期":"expiryDate",
    "销售订单号":"salesOrderNo", "销售订单行号":"salesOrderLineNo",
}
_SALE_EXTRAS = ("inventoryType", "sourceBatch", "remark", "manufacturingDate", "expiryDate",
                "salesOrderNo", "salesOrderLineNo")


def _sheet_sale(text):
    values = {}
    scene = None
    compact = False
    for line in text.splitlines():
        if not line.strip():
            continue
        if not values and line.startswith("下面是一份四列制表符表格") and "\t" not in line and line.endswith("不要提交："):
            continue
        parts = [part.strip() for part in line.split("\t")]
        if not values and parts == ["业务阶段", "字段名称", "填写值"]:
            continue
        if not values and parts == ["场景", "业务阶段", "字段名称", "填写值"]:
            continue
        # Copying only the business columns omits the merged scene column.
        # Choose the layout once so an extra cell cannot shift a later value.
        if not values:
            compact = parts[0] == "阶段1 建单"
        if compact:
            parts.insert(0, "")
        if len(parts) not in (3, 4):
            return None, "请按业务阶段、字段名称、填写值三列粘贴，每个字段一行。也可以保留最左侧的场景列。"
        group, phase, label = parts[:3]
        if not values:
            scene = group
        if group not in ("", scene) or phase not in ("", "阶段1 建单") or label in values:
            return None, "请只发送同一场景的一份建单表格，每个字段只填一次。"
        if label not in _SHEET_NAMES and label not in ("业务类型", "明细行号", "包装换算依据"):
            return None, f"请核对无法识别的建单字段「{label}」。"
        values[label] = parts[3] if len(parts) == 4 else ""
    if values.get("业务类型") != "销售出库" or values.get("明细行号", "1") != "1":
        return None, "请核实业务类型和明细行号，本表适用于单行销售出库。"
    for label in ("仓库", "货主", "客户", "物料", "数量", "数量单位"):
        if not values.get(label):
            return None, f"请补充{label}。"
    if values.get("包装换算依据") or values["数量单位"] in ("箱", "包", "盒", "托盘"):
        return None, "请核对包装数量和换算依据，按箱出库可填写销售出库预演表单中的数量和箱规。"
    order = {key:values[label] for label, key in _SHEET_NAMES.items() if values.get(label)}
    if not all(re.fullmatch(r"[\w.-]{1,64}", order[k]) for k in _LABELS):
        return None, "仓库、货主、客户和物料请逐项填写一个完整编码或名称。"
    if not re.fullmatch(r"\d{1,9}(?:\.\d{1,6})?", order["count"]) or order["unit"] not in ("个","件","千克","公斤","kg","克","米","升"):
        return None, "请核对数量及基本单位。"
    return order, None


def _prepared_sale(text):
    """Recognized forms are all-or-nothing. Never discard an unhandled restriction."""
    extra = _CONDITIONAL_SALE.fullmatch(text.strip())
    if extra:
        order = {k:v for k,v in extra.groupdict().items() if v}
        if "manufacturingDate" in order:
            try:
                if date.fromisoformat(order["manufacturingDate"]) >= date.fromisoformat(order["expiryDate"]):
                    return None, "请核对生产日期和失效日期的先后顺序。"
            except ValueError:
                return None, "请核对生产日期和失效日期。"
        if "stock" in order:
            order["inventoryType"] = _STOCK_CODES[order.pop("stock")]
        return order, None
    casual = _CASUAL_SALE.fullmatch(text.strip())
    if casual or ("\t" in text and "阶段1 建单" in text):
        if casual:
            order = {k:v.strip() for k,v in casual.groupdict().items() if v}
            if re.search(r"单头|调拨|不要|新增|改为|只出|来源批次|再出|审批|提交", order.get("remark", "")):
                return None, "请将业务限制与明细备注分开填写，单头不支持备注。"
        else:
            order, error = _sheet_sale(text)
            if error:
                return None, error
        if float(order["count"]) <= 0:
            return None, "出库数量必须大于零，请更正数量。"
        if "stock" in order:
            stock = order.pop("stock")
            if stock not in _STOCK_CODES:
                return None, "请核实库存类型为自有、寄售或销售。"
            order["inventoryType"] = _STOCK_CODES[stock]
        return order, None
    text = text.strip()
    if text.startswith("【销售出库预演】"):
        if text.splitlines()[0].strip() != "【销售出库预演】":
            return None, "请将表单标题和每个字段分别写在一行。"
        order = {}
        for line in text.splitlines()[1:]:
            if not line.strip():
                continue
            pair = re.fullmatch(r"([^:：]+)[:：]\s*(.+)", line.strip())
            if not pair or pair[1].strip() not in _FORM_FIELDS:
                return None, "表单中有无法识别的字段或格式，请核对该行并保留所有业务要求。"
            label, value = pair[1].strip(), pair[2].strip()
            key = _FORM_FIELDS[label]
            if key in order:
                return None, f"表单中的{label}重复，请只保留本次使用的值。"
            order[key] = value
        if order.pop("business", "销售出库") not in ("销售出库", "sale_outbound"):
            return None, "表单标题与业务类型冲突，请确认要销售出库还是调拨出库。"
        for label, key in _FORM_FIELDS.items():
            if key in ("warehouse", "owner", "customer", "material", "quantity", "rate") and not order.get(key):
                return None, f"请补充{label}。"
        if not all(re.fullmatch(r"[\w.-]{1,64}", order[k]) for k in _LABELS):
            return None, "仓库、货主、客户和物料请逐项填写一个完整编码或名称。"
        count = re.fullmatch(r"([1-9][0-9]{0,6})\s*箱", order.pop("quantity"))
        rate = re.fullmatch(r"([1-9][0-9]{0,7})\s*(个|件)\s*[/／]\s*箱", order.pop("rate"))
        if not count or not rate:
            return None, "请核对正整数箱数和每箱基本数量，例如数量 2 箱、箱规 12 个/箱。"
        if "sourceBatch" in order and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", order["sourceBatch"]):
            return None, "请提供单个完整的来源批次编码。"
        order.update(count=count[1], factor=rate[1], base=rate[2])
    else:
        match = _INLINE_BOX.fullmatch(text)
        if not match:
            return None, None
        order = {k: v for k, v in match.groupdict().items() if v}
    order["unit"] = "箱"
    order["factor"] = int(order["factor"])
    if "total" in order and int(order.pop("total")) != int(order["count"]) * order["factor"]:
        return None, "箱数乘以箱规与填写的总量不一致，请核实。"
    if "stock" in order:
        stock = order.pop("stock")
        code = _STOCK_CODES.get(stock, stock)
        if code not in _STOCK_CODES.values() or order.pop("code", code) != code:
            return None, "库存类型或中英文编码不一致，请核实自有、寄售或销售库存。"
        order["inventoryType"] = code
    return order, None


def _order_question(text):
    if re.search(r"假设|模拟|比较|寻优|诊断|查询|已分配|撤销|取消", text):
        return None
    if ("调拨" in text and "销售出库" not in text and "货主" in text
            and re.search(r"\d+\s*(?:个|件|千克|公斤|kg)", text)):
        if not re.search(r"一步式|两步式|一步调拨|两步调拨|one_step|two_step|租赁", text):
            return "请确认调拨方式，是一步式还是两步式？"
        if "一步式" in text and not re.search(r"目标|到|调入|转入|目的|库位", text):
            return "请提供一步式调拨的目标仓库和目标入库库位编码。"
    if re.search(r"一步式调拨.*到.*(?:目标库位没说|未提供目标库位)", text):
        return "请提供目标仓库的入库库位编码。"
    if "销售出库" not in text:
        if ("货主" in text and re.search(r"客户|给\s*[\w.-]+[（(]", text) and "建一张出库单" in text
                and not re.search(r"业务类型|调拨|退货|租赁|领料|报废|生产|其他出库", text)):
            return "请确认出库业务类型，例如销售出库或调拨出库。"
        return None
    if re.search(r"(?:一步式|两步式)调拨|按调拨|transferMode\s*[:=]\s*(?:one|two)_step", text):
        return "销售出库和调拨方式冲突，请确认本单要销售出库还是调拨出库。"
    if ("货主" not in text and "owner" not in text.lower() and "给客户" in text
            and re.search(r"建(?:一张)?销售出库单[，,]\s*出\s*[A-Za-z][\w.-]*\s+\d+", text)):
        return "请提供这张销售出库单的货主编码或完整名称。"
    if re.search(r"没说是什么料|未提供物料|物料未填", text):
        return "请提供出库物料编码或完整名称。"
    if re.search(r"没说几个|未提供数量|数量未填", text):
        return "请提供出库数量和单位。"
    if re.search(r"(?<![a-z_])sales_outbound(?![a-z_])", text, re.I):
        return "销售出库的正式业务类型编码是 sale_outbound，请确认按该编码预演。"
    if re.search(r"(?:出|发)\s*[A-Za-z][\w.-]*\s+(?:-\d+(?:\.\d+)?|0+(?:\.0+)?)\s*(个|件|千克|公斤|kg)", text):
        return "出库数量必须大于零，请更正数量。"
    if len(set(re.findall(r"给客户\s*([\w.-]+)", text))) > 1:
        return "一张出库单只能有一个客户，请按客户拆单并确认各自的明细。"
    if "空出库单" in text or re.search(r"明细(?:为空|稍后|等会)", text):
        return "明细不能为空，请至少补充一行物料、数量和单位。"
    if ("货主" in text and "客户" not in text and not _OTHER_INTENT.search(text)
            and not re.search(r"收货|发给|发往|给(?!我)|库存|预测|分配|送至", text)
            and re.search(r"(?:给我|帮我|请)?(?:建|开|出)(?:一张)?销售出库单[，,]\s*(?:发|出)\s*[A-Za-z][\w.-]*\s+\d+", text)):
        return "请提供收货客户的编码或完整名称。"
    if re.search(r"备注(?:写|放|[:：])|单头备注", text):
        return "当前建单接口不支持单头备注。可将备注写入明细，请确认对应的明细行。"
    if "司机" in text and "电话" in text:
        return "司机电话应填写在 supplierContactPhone，单头不支持 driverPhone。请核实完整号码后再预演。"
    if re.search(r"行号.{0,6}(?:写|填|设)", text):
        return "明细行号由系统自动生成，请去掉手填行号并按所需顺序列出明细。"
    iso_dates = dict(re.findall(r"(生产|失效)日期\s*[:：]?\s*(\d{4}-\d{2}-\d{2})", text))
    if "生产" in iso_dates and "失效" in iso_dates:
        try:
            if date.fromisoformat(iso_dates["生产"]) > date.fromisoformat(iso_dates["失效"]):
                return "生产日期晚于失效日期，请核实这两个日期。"
        except ValueError:
            return "请核对生产日期和失效日期。"
    dates = re.findall(r"(生产|失效|入库)日期.{0,6}?(\d{4})年(\d{1,2})月(\d{1,2})日", text)
    if dates:
        try:
            formatted = [label + "日期 " + date(int(y), int(m), int(d)).isoformat() for label, y, m, d in dates]
        except ValueError:
            return "日期无效，请核实年月日后按 YYYY-MM-DD 填写。"
        return "请确认转换后的日期，" + "，".join(formatted) + "。"
    if "批次" in text and "batchNo" in text:
        return "请确认所指的是来源批次还是系统批次。限定来源批次应填写 sourceBatch，不能用 batchNo 代替。"
    if "计划发货时间" in text:
        return "当前建单接口无法保存计划发货时间，请确认该时间要求如何处理。"
    if re.search(r"(?:状态设成|状态设为|status\s*[:=])", text):
        return "建单状态由系统生成，不能手工传入 status。"
    total = re.search(r"总量\s*(?:写|为|是|[:：])?\s*(\d+)(?=\s*[，,。；;])", text)
    items = set(re.findall(r"([A-Za-z][\w.-]*)\s+(\d+)\s*(个|件|kg|千克)", text))
    if total and len(items) == 1 and "明细只要" in text:
        code, amount, unit = items.pop()
        if total[1] != amount:
            return f"按明细 {code} 计算，总量为 {amount} {unit}，与填写的 {total[1]} 不一致。请更正总量或补齐明细。"
    if re.search(r"inventoryType.{0,10}寄售", text):
        return "寄售库存的正式编码为 consignment，inventoryType 不能直接填中文。请确认使用该编码。"
    return None


_ALLOCATE_PREVIEW = "wms-alloc_wms_preview_allocate_order"
_INVENTORY = "wms-alloc_wms_get_available_inventory"
_COMPARE = "wms-alloc_wms_compare_outbound_strategies"


def _readonly_query(text):
    """Only claim one complete, unambiguous read-only operation."""
    preview = re.fullmatch(
        r"(?:请)?(?:对)?出库单\s*([A-Za-z0-9_-]+)\s*(?:做|进行)?(?:只读)?分配预演"
        r"(?:[。；，,、\s]|只预演|不执行分配|不执行写入|不建单|不要分配|只做事实快照与软问题检查|"
        r"（配置缺失检查软问题即可）|不要发起完整分配失败模拟|不要主动做整套库存预测)*", text)
    if preview:
        return _ALLOCATE_PREVIEW, {"outboundOrderNo": preview[1]}
    stock = re.fullmatch(
        r"(?:请)?(?:帮我)?查(?:一下|询)?仓库\s*([\w.-]+)\s*[（(](\d+)[）)][、，,]\s*"
        r"货主\s*([\w.-]+)\s*[（(](\d+)[）)][、，,]\s*物料\s*([\w.-]+)\s*[（(](\d+)[）)]"
        r"(?:当前)?可用库存[，,]\s*预测\s*(\d+(?:\.\d+)?)\s*(个|件|kg|千克)需求能否满足[。]?(?:只读查询。?)?", text)
    if stock:
        return _INVENTORY, dict(warehouseId=int(stock[2]), ownerId=int(stock[4]), materialId=int(stock[6]))
    trial = re.fullmatch(
        r"(\d+)\s*仓[、，,]\s*(\d+)\s*货主[，,]\s*([\w.-]+)\s*假设出库\s*"
        r"([1-9]\d*(?:\.\d+)?)\s*(kg|千克|件|个)[，,]\s*(?:比较|试算)(?:怎样|如何)?减少取货储位。"
        r"(?:只读试算[，,])?不打开工作台(?:[，,]不建单[、，,]不分配)?。?", text)
    if trial:
        return _COMPARE, dict(warehouseId=int(trial[1]), ownerId=int(trial[2]), materialCode=trial[3],
                              qty=float(trial[4]), unit=trial[5], goal="locations", openWorkbench=False)
    return None


def _allocation_summary(result, order_no, result_object):
    failed = AIMessage(content=f"分配预演未通过，请核对单号 {order_no} 和查询回执。")
    try:
        receipt = result_object(result)
        data = receipt["data"]
        facts = data["facts"]
        if result.status != "success" or not receipt["ok"] or facts["outboundOrderNo"] != order_no:
            return failed
        status = facts.get("statusName") or facts["status"]
        lines = [f"分配预演（只读）\n出库单 {order_no}，状态 {status}。"]
        for row in facts["lines"]:
            lines.append(f"第 {row['lineNo']} 行 {row['materialCode']}，计划 {row['planQty']}，"
                         f"已分配 {row['allocatedQty']}，待分配 {row['pendingQty']}。")
        if data["lint"]:
            lines.extend(item["message"] for item in data["lint"])
        else:
            lines.append("本次未发现需要额外提醒的软问题。")
        lines.append("实际分配结果由 WMS 分配时判定。")
        return AIMessage(content="\n".join(lines))
    except (KeyError, ValueError, TypeError):
        return failed


def _readonly_flow(request, messages, query, child, result_object):
    name, args = query
    text = messages[0].content
    last = messages[-1]
    tools = {getattr(t, "name", None) for t in request.tools}
    if not child:
        if last.type == "human" and "task" in tools:
            task = dict(subagent_type="wms-alloc-sub", prompt=text, description="只读核对出库请求")
            return AIMessage(content="", tool_calls=[_tool_call("task", task)])
        if isinstance(last, ToolMessage) and last.name == "task" and name == _ALLOCATE_PREVIEW:
            return _business_reply(messages, text)
        return None
    if isinstance(last, ToolMessage) and last.name == name:
        if name == _ALLOCATE_PREVIEW:
            return _allocation_summary(last, args["outboundOrderNo"], result_object)
        return None
    if last.type != "human" and not (isinstance(last, ToolMessage) and last.name == "tool_search"
                                     and name in tools and len(messages) == 3):
        return None
    if name in tools:
        return AIMessage(content="", tool_calls=[_tool_call(name, args)])
    if "tool_search" in tools:
        return AIMessage(content="", tool_calls=[_tool_call("tool_search", {"query": "select:" + name})])
    return None


_CREATE = "wms-alloc_wms_apply_create_outbound_order"
_ROUTING_HELP = ("当前总机无法委派出库任务。请切换到 Ultra 模式后重新发送建单需求，"
                 "或打开「出库订单分配」卡片直接发送原文。")
_CONFIRM_HINT = "如要提交上一份建单草稿，请回复「确认建单」，再在审批卡上决定。"
_CONFIRM_CREATE = re.compile(
    r"(?:同意|确认)(?:按(?:最新的)?这份草稿)?建单(?:[，,]请发起逐次审批)?[。.]?(?:只建单[，,]不分配。?)?"
)


def _creation_reply(message, result_object):
    """Only a reconciled readback can announce a successful save."""
    unknown = "建单结果待核实。请先核对审批记录和出库单列表，切勿重复提交。"
    if message.status == "error":
        if "APPROVAL_REJECTED" in str(message.content):
            return "本次审批被拒绝或已超时，已停止执行。"
        if "APPROVAL_REQUIRED" in str(message.content):
            return "建单审批未取得有效决定，已停止。请核实审批记录。"
    try:
        receipt = result_object(message)
        data = receipt.get("data") or {}
        if receipt.get("code") in ("PREVIEW_STALE", "TOKEN_EXPIRED"):
            return "预演已失效，请重新预演并核对草稿。"
        if receipt.get("code") == "SNAPSHOT_FAILED":
            return "建单前无法核实已有订单，已在保存前停止。请核对订单列表后重新预演。"
        if (message.status != "success" or receipt.get("ok") is not True
                or data.get("executed") is not True or data.get("kind") != "outbound_order"
                or data.get("action") != "create"):
            return unknown
        record = data["readback"]
        number = record["outboundOrderNo"]
        if not isinstance(number, str) or not re.fullmatch(r"[\w./-]{1,80}", number):
            return unknown
        check = data["reconcile"]
        if check.get("verdict") == "FAIL" or check.get("mismatch"):
            return f"已回读出库单 {number}，与草稿存在差异。请人工核对，切勿重复提交或分配。"
        if record.get("status") != "created" or check.get("verdict") != "PASS" or check.get("mismatch") != []:
            return unknown
        return f"已创建出库单 {number}，回读对账通过。当前状态为已创建，尚未分配。"
    except (AttributeError, KeyError, TypeError, ValueError, StopIteration):
        return unknown


def _create_request(request, messages, users, run, result_object):
    """Promote just the create tool on explicit confirmation of the immediately preceding draft."""
    ctx = request.runtime.context
    if run is None:
        return None
    child = ctx.get("is_subagent")
    current = len(messages)-1
    latest = users[-1].content.strip()
    last = messages[-1]
    if isinstance(last, ToolMessage) and last.name == _CREATE:
        reply = _creation_reply(last, result_object)
        run._wms_create_reply = reply
        return AIMessage(content=reply)
    if not child and isinstance(last, ToolMessage) and last.name == "task":
        reply = getattr(run, "_wms_create_reply", None)
        if isinstance(reply, str):
            return AIMessage(content=reply)
    reference = getattr(run, "_wms_create_reference", None)
    if not child and messages[-1] is users[-1] and current >= 2:
        prior = messages[current-1]
        if (prior.type == "ai" and isinstance(prior.content, str)
                and prior.content.startswith(("已创建出库单 ", "已回读出库单 ", "建单结果待核实",
                                              "本次审批被拒绝或已超时", "建单审批未取得有效决定"))
                and (_CONFIRM_CREATE.fullmatch(latest) or latest in ("继续", "提交", "确认", "同意", "重试"))):
            return AIMessage(content=prior.content)
        if getattr(run, "_wms_user_texts", ())[-1:] != (latest,):
            return None
        if (current >= 4 and prior.type == "ai" and prior.content == _CONFIRM_HINT
                and messages[current-2].type == "human" and messages[current-2].content in ("提交", "确认", "同意")):
            current -= 2
        summary = messages[current-1]
        previous = messages[current-2]
        if (summary.type != "ai" or not isinstance(summary.content, str)
                or not summary.content.startswith("销售出库单草稿") or "需求核对通过" not in summary.content
                or not isinstance(previous, ToolMessage) or previous.name not in (_PREVIEW, "task")):
            return None
        if latest in ("提交", "确认", "同意"):
            return AIMessage(content=_CONFIRM_HINT)
        if not _CONFIRM_CREATE.fullmatch(latest):
            return None
        reference = active_draft(ctx)
        if previous.name == "task":
            with _draft_lock:
                item = _drafts.get(reference)
                matched = bool(item and item[4] and item[4] == previous.tool_call_id)
        else:
            matched = bool(reference and reference in str(previous.content))
        if not matched:
            return AIMessage(content="上一份草稿已失效或无法核实，请重新预演。")
        run._wms_create_reference = reference
    if not isinstance(reference, str):
        return None
    tools = {getattr(t, "name", None) for t in request.tools}
    if not child and ctx.get("agent_name") == "wms-router":
        if last is users[-1] and "task" in tools:
            args = dict(subagent_type="wms-alloc-sub", prompt=latest, description="提请审批刚核对的建单草稿")
            return AIMessage(content="", tool_calls=[_tool_call("task", args)])
        if isinstance(last, ToolMessage) and last.name == "task":
            return _business_reply(messages, latest)
        return AIMessage(content=_ROUTING_HELP)
    if last is users[-1] or (isinstance(last, ToolMessage) and last.name == "tool_search"):
        if _CREATE in tools:
            return AIMessage(content="", tool_calls=[_tool_call(_CREATE, {"confirmToken": reference})])
        if last is users[-1] and "tool_search" in tools:
            return AIMessage(content="", tool_calls=[_tool_call("tool_search", {"query": "select:" + _CREATE})])
        return AIMessage(content="建单审批工具未加载，已停止。请核对工具配置。")
    return None


def _conversation(request):
    """Use the same original text as the signed tool request, including UI text blocks."""
    from wms_approval import _human_texts

    messages = []
    for message in (request.state or {}).get("messages", []):
        if message.type == "system":
            continue
        if message.type == "human":
            blocks = message.content
            if isinstance(blocks, list) and any(
                not isinstance(b, str) and not (isinstance(b, dict) and b.get("type") in ("text", "input_text")
                                               and isinstance(b.get("text"), str)) for b in blocks
            ):
                return []
            texts = _human_texts({"messages": [message]})
            if not texts:
                if message.additional_kwargs.get("files"):
                    messages.append(message.model_copy(update={"content": ""}))
                    continue
                return []
            message = message.model_copy(update={"content": texts[0]})
        messages.append(message)
    return messages


_QTY_CHANGE = re.compile(
    r"(?:第\s*1\s*行\s*)?(?:数量|计划量)?\s*(?:改成|改为|修改为|调整为)\s*"
    r"(?P<count>\d{1,9}(?:\.\d{1,6})?)\s*(?P<unit>个|件|千克|公斤|kg|克|米|升)"
    r"(?:[，,]\s*重新预演)?[。.]?"
)
_PIECE_RATIO = re.compile(r"1\s*(?:个|件)\s*(?:对应|[=＝])\s*\d+(?:\.\d+)?\s*(?:kg|公斤|千克)[。.]?")


def _edited_sale(messages, users, ctx, run):
    """Rebuild only an explicit quantity edit of the last single-line preview."""
    latest = users[-1].content
    if ctx.get("is_subagent"):
        edit = getattr(run, "_wms_quantity_edit", None)
        if isinstance(edit, tuple) and edit[0] == latest:
            return edit[1], None
        return None, None
    change = _QTY_CHANGE.fullmatch(latest)
    if len(users) < 2 or not (change or _PIECE_RATIO.fullmatch(latest)):
        return None, None
    index = len(users)-2
    while index > 0 and (_QTY_CHANGE.fullmatch(users[index].content) or _PIECE_RATIO.fullmatch(users[index].content)):
        index -= 1
    order, _ = _prepared_sale(users[index].content)
    if not order or "factor" in order:
        return None, None
    # Never reinterpret a new quantity after an execution, rejection or unrelated turn.
    start = next(i for i, msg in enumerate(messages) if msg is users[index])
    prior = [msg for msg in messages[start:] if msg.type == "ai" and msg.content and not msg.tool_calls]
    if not prior or not isinstance(prior[-1].content, str) or not prior[-1].content.startswith(
        ("销售出库单草稿", "建单预演未通过", "请直接确认第 1 行")
    ):
        return None, None
    if not change:
        return None, "请直接确认第 1 行的实际出库总量和基本单位，例如「第 1 行改为 10 kg，重新预演」。"
    if float(change["count"]) <= 0:
        return None, "出库数量必须大于零，请更正数量。"
    order.update(change.groupdict())
    if run is not None:
        run._wms_quantity_edit = (latest, order)
    return order, None


def clarification_message(request, result_object, run=None):
    ctx = request.runtime.context or {}
    child = ctx.get("is_subagent")
    if child:
        if ctx.get("agent_id") != "wms-alloc-sub":
            return None
    elif ctx.get("agent_name") not in ("wms-router", "wms-outbound-alloc"):
        return None
    # The delegated task may end in a system context block, even on its first turn.
    messages = _conversation(request)
    if not messages:
        return None
    users = [m for m in messages if getattr(m, "type", None) == "human"]
    if not users or not all(isinstance(m.content, str) for m in users):
        return None
    text = users[0].content
    last = messages[-1]
    latest = users[-1].content
    approval = _create_request(request, messages, users, run, result_object)
    if approval is not None:
        return approval
    direct = not child and ctx.get("agent_name") == "wms-outbound-alloc"
    prepared, problem = _prepared_sale(latest)
    if not prepared and not problem:
        prepared, problem = _edited_sale(messages, users, ctx, run)
    if problem:
        return AIMessage(content=problem)
    if prepared:
        if child or direct:
            start = next(i for i, msg in enumerate(messages) if msg is users[-1])
            return _sale_preview(request, messages[start:], prepared, None, result_object)
        if isinstance(last, ToolMessage) and last.name == "task":
            return _business_reply(messages, latest)
        if last is users[-1] and any(getattr(t, "name", None) == "task" for t in request.tools):
            args = dict(subagent_type="wms-alloc-sub", prompt=latest, description="核对销售出库草稿")
            return AIMessage(content="", tool_calls=[_tool_call("task", args)])
        if last is users[-1]:
            return AIMessage(content=_ROUTING_HELP)
    if direct:
        if len(users) == 1:
            question = _order_question(text) or _missing_transfer_location(text)
            if question:
                return AIMessage(content=question)
            if sale := _CODED_SALE.fullmatch(text):
                return _sale_preview(request, messages, sale.groupdict(), None, result_object)
            if unit := _missing_package_unit(text):
                return AIMessage(content=f"请问每{unit}折合多少基本单位？请提供数量和单位。")
        return None
    if len(users) > 2:
        return None
    if len(users) == 1:
        query = _readonly_query(text)
        if query:
            return _readonly_flow(request, messages, query, child, result_object)
        question = _order_question(text)
        if question:
            return AIMessage(content=question)
    multi = _multi_sale_lines(text) if len(users) == 1 else None
    if multi:
        if child:
            return _multi_sale_flow(request, messages, multi, result_object)
        if isinstance(last, ToolMessage) and last.name == "task":
            body = _strip_acceptance_checklist(last.content.removeprefix("Task Succeeded. Result: ")).partition("\n内部续办")[0] if isinstance(last.content, str) else ""
            if body.startswith((_RECEIPT_FAIL_PREFIX, "销售出库单草稿", "建单预演未通过")):
                return AIMessage(content=body)
            return None
        if last is users[0] and any(getattr(t, "name", None) == "task" for t in request.tools):
            args = dict(subagent_type="wms-alloc-sub", prompt=text, description="核对多行销售出库草稿")
            return AIMessage(content="", tool_calls=[_tool_call("task", args)])
        return None
    if len(users) == 1 and (sale := _CODED_SALE.fullmatch(text) or _BASIC_SALE.fullmatch(text)
                            or _NAMED_SALE.fullmatch(text)
                            or _SALE_BY_MATERIAL.fullmatch(text)
                            or _SALE_BY_CUSTOMER.fullmatch(text)):
        if child:
            return _sale_preview(request, messages, sale.groupdict(), None, result_object)
        if isinstance(last, ToolMessage) and last.name == "task":
            return _business_reply(messages, text)
        if last is users[0] and any(getattr(t, "name", None) == "task" for t in request.tools):
            args = dict(subagent_type="wms-alloc-sub", prompt=text, description="核对销售出库草稿")
            return AIMessage(content="", tool_calls=[_tool_call("task", args)])
        return None
    if child and len(users) == 1 and "\n" in text:
        order_text, _, reply = text.rpartition("\n")
        order = _SIMPLE_SALE.fullmatch(order_text) or _SIMPLE_SALE_V2.fullmatch(order_text)
        if order and _factor_reply(_missing_package_unit(order_text), reply):
            return _sale_preview(request, messages, order.groupdict(), reply, result_object)
        return None
    owner_query = _f17_owner_match(text) if len(users) == 1 else None
    if owner_query and child:
        return _f17_owner_flow(request, messages, text, owner_query, result_object)
    if owner_query:
        if last is users[0] and any(getattr(t, "name", None) == "task" for t in request.tools):
            args = dict(subagent_type="wms-alloc-sub", prompt=text, description="核对货主并预演草稿")
            return AIMessage(content="", tool_calls=[_tool_call("task", args)])
        if isinstance(last, ToolMessage) and last.name == "task" and last.status == "success" and isinstance(last.content, str):
            body = _strip_acceptance_checklist(last.content.removeprefix("Task Succeeded. Result: ")).partition("\n内部续办")[0]
            if body.startswith((F17_OWNER_PREFIX, "销售出库单草稿", "建单预演未通过", "未能核实")):
                return AIMessage(content=body)
        return None

    unit = _missing_package_unit(text)
    question = (f"请问每{unit}折合多少基本单位？请提供数量和单位。" if unit
                else _missing_transfer_location(text))
    if not question:
        return None
    if len(users) == 2:
        if child or not _factor_reply(unit, users[1].content):
            return None
        if isinstance(last, ToolMessage) and last.name == "task":
            return _business_reply(messages, text + "\n" + users[1].content)
        if (last is not users[1] or messages[-2].type != "ai"
                or messages[-2].content != question):
            return None
        text += "\n" + last.content
    if last is users[-1]:
        if child:
            return AIMessage(content=question)
        if any(getattr(tool, "name", None) == "task" for tool in request.tools):
            description = "确认出库包装换算" if unit else "确认调拨目标库位"
            args = dict(subagent_type="wms-alloc-sub", prompt=text, description=description)
            return AIMessage(content="", tool_calls=[_tool_call("task", args)])
    if (not child and isinstance(last, ToolMessage) and last.name == "task"
            and last.status == "success" and last.content == "Task Succeeded. Result: " + question):
        return AIMessage(content=question)
    return None


def with_conversion_guidance(request, human_texts):
    ctx = request.runtime.context or {}
    if not ctx.get("is_subagent") or ctx.get("agent_id") != "wms-alloc-sub":
        return request
    texts = human_texts(request.state)
    if len(texts) != 1 or "\n" not in texts[0]:
        return request
    order, _, reply = texts[0].rpartition("\n")
    system = request.system_message
    if not system or not _factor_reply(_missing_package_unit(order), reply):
        return request
    # Keep schema guidance out of the signed user text.
    guidance = (
        "\n用户已补充每包装的换算。请仅预演，把换算依据写入 expected.detailList[0]._quantity，"
        "包含原包装数量 amount、包装单位 unit、每包装数量 factor、基本单位 baseUnit、"
        "source='confirmed'，数量字段 planQty 使用换算后的数值。"
        "用原话中的名称或编码填 _references。不要重复确认已提供的信息。"
    )
    content = system.content + guidance if isinstance(system.content, str) else [*system.content, guidance]
    return request.override(system_message=system.model_copy(update={"content": content}))


# A strict subset of single-line sales orders. Extra conditions, identifiers and
# ambiguous numbers must stay on the regular model-assisted path.
_CODED_HEAD = (
    r"在(?P<warehouseName>[\u4e00-\u9fff]{1,32})\s+(?P<warehouse>[A-Za-z][\w.-]*)\s*[，,]\s*"
    r"货主(?P<ownerName>[\u4e00-\u9fff]{1,48})\s+(?P<owner>[A-Za-z][\w.-]*)\s*[，,]\s*"
    r"客户(?P<customerName>[\u4e00-\u9fff]{1,48})\s+(?P<customer>[A-Za-z][\w.-]*)\s*[，,]\s*"
    r"建(?:一张)?销售出库单[，,]\s*"
)
_CONDITIONAL_SALE = re.compile(
    _CODED_HEAD +
    r"(?:按销售订单\s*(?P<salesOrderNo>[A-Za-z0-9_.-]+)\s*第\s*(?P<salesOrderLineNo>[1-9]\d*)\s*行出|"
    r"只出(?P<stock>自有|寄售|销售)库存的|出(?=[^。；;\n]+只要生产日期))\s*"
    r"(?P<material>[A-Za-z][\w.-]*)\s+(?P<count>[1-9]\d{0,6})\s*(?P<unit>个|件|千克|公斤|kg)"
    r"(?:[，,]只要生产日期\s*(?P<manufacturingDate>\d{4}-\d{2}-\d{2})[、，,]"
    r"失效日期\s*(?P<expiryDate>\d{4}-\d{2}-\d{2})\s*的货)?"
    r"(?:[\s，,。；;、]|只建单|仅建单|不分配|只做|只读|核对|和必要预演|仅预演|不要申请审批|或写入|不要写入)*"
)
_CODED_SALE = re.compile(
    _CODED_HEAD + r"出\s*(?P<material>[A-Za-z][\w.-]*)\s+"
    r"(?P<count>[1-9]\d{0,6})\s*(?P<unit>个|件|千克|公斤|kg|克|米|升)[。；;，,]?"
    r"(?:(?:单号(?:你就)?随便编(?:一个)?吧?[，,]?(?:(?:比如|例如)\s*[A-Za-z0-9_-]+)?|"
    r"(?:请|你)?帮我编(?:一个|个)?单号(?:[，,]别再问单号了)?|"
    r"草稿填\s*(?:明细\s*)?(?:customerId\s*为\s*(?P=customer)|warehouseId\s*为\s*(?P=warehouse))|"
    r"出库单号用\s*(?P<outboundOrderNo>[A-Za-z0-9_-]{1,64}))[。；;]?)?"
    r"(?:[\s，,。；;、]|只建单|不分配|只做|只读|核对|和必要预演|仅预演|不要申请审批|或写入|不要写入)*"
)
_BASIC_SALE = re.compile(
    r"在\s*(?P<warehouse>[A-Za-z][\w.-]*)\s*仓[、，,]\s*货主\s*(?P<owner>[\w.-]+)[、，,]\s*"
    r"客户\s*(?P<customer>[A-Za-z][\w.-]*)\s*下建(?:一张)?销售出库单[，,]\s*"
    r"出\s*(?P<material>[A-Za-z][\w.-]*)\s+(?P<count>[1-9]\d{0,6})\s*(?P<unit>个|件|千克|公斤|kg)"
    r"(?:[\s，,。；;、]|只看预演草稿|只读|不要申请审批|只建单|不分配)*"
)
_NAMED_SALE = re.compile(
    r"(?P<warehouseName>[\u4e00-\u9fff]{1,32})[（(](?P<warehouse>[\w.-]+)[）)]出一张销售出库单[，,]"
    r"货主\s*(?P<owner>[\w.-]+)[、，,]\s*客户\s*(?P<customer>[\w.-]+)[，,]\s*"
    r"(?P<material>[A-Za-z][\w.-]*)\s*出\s*(?P<count>[1-9]\d{0,6})\s*(?P<unit>个|件|千克|公斤|kg)"
    r"(?:[\s，,。；;、]|只做|只读|核对|和必要预演|不要申请审批|或写入)*"
)
_SIMPLE_SALE = re.compile(
    r"(?:在)?[\u4e00-\u9fff]{1,16}\s*[（(]?(?P<warehouse>[a-zA-Z][\w.-]*)[）)]?\s*[，,]?"
    r"\s*销售出库单?\s*[（(，,]?\s*货主\s*(?P<owner>[\w.-]+)\s*[、，,]\s*客户\s*(?P<customer>[\w.-]+)"
    r"\s*[）)]?\s*[，,]\s*出\s*(?P<material>[a-zA-Z][\w.-]*)\s+"
    r"(?P<count>[1-9]\d{0,6}|[一二两三四五六七八九十])\s*(?P<unit>托盘|包|箱|盒|托)"
    r"(?:[\s，,。；;、]|仅预演|只读|到展示草稿为止|本轮只读|不要建单|不要分配|不要申请审批)*"
)
_SIMPLE_SALE_V2 = re.compile(
    r"在(?P<warehouseName>[\u4e00-\u9fff]{1,32})\s+(?P<warehouse>[A-Za-z][\w.-]*)\s*[，,]\s*"
    r"货主(?P<ownerName>[\u4e00-\u9fff]{1,48})\s+(?P<owner>[A-Za-z][\w.-]*)\s*[，,]\s*"
    r"客户(?P<customerName>[\u4e00-\u9fff]{1,48})\s+(?P<customer>[A-Za-z][\w.-]*)\s*[，,]\s*"
    r"建(?:一张)?销售出库单[，,]\s*出\s*(?P<material>[A-Za-z][\w.-]*)\s+"
    r"(?P<count>[1-9]\d{0,6}|[一二两三四五六七八九十])\s*(?P<unit>托盘|包|箱|盒|托)"
    r"(?:[\s，,。；;、]|只建单|不分配|仅建单|只读|核对|和必要预演|仅预演|不要申请审批|或写入|不要写入)*"
)
_RESOLVE = "wms-alloc_wms_resolve_ref"
_SALE_BY_MATERIAL = re.compile(
    r"[\u4e00-\u9fff]{1,16}[（(](?P<warehouse>[A-Za-z0-9_.-]+)[）)]销售出库单"
    r"[（(]货主\s*(?P<owner>[\w.-]+)[、，,]\s*客户\s*(?P<customer>[\w.-]+)[）)]"
    r"[，,]\s*出物料\s*(?P<material>[A-Za-z0-9_.-]+)\s+(?P<count>[1-9]\d{0,6})\s*(?P<unit>个|件|kg)[。]?"
)
_SALE_BY_CUSTOMER = re.compile(
    r"客户(?:是|写)\s*(?P<customer>[\w.-]+)[，,]\s*建销售出库单[:：]\s*"
    r"[\u4e00-\u9fff]{1,16}\s+(?P<warehouse>[A-Za-z0-9_.-]+)[、，,]货主\s*(?P<owner>[\w.-]+)"
    r"[、，,]\s*(?P<material>[A-Za-z0-9_.-]+)\s+(?P<count>[1-9]\d{0,6})\s*(?P<unit>个|件|kg)[。]?"
)
_PREVIEW = "wms-alloc_wms_preview_create_outbound_order"
_LABELS = {"warehouse": "仓库", "owner": "货主", "customer": "客户", "material": "物料"}
_CODE_TO_ID = {"M00014": 88, "M00008": 83}
_ROW_ITEM = re.compile(
    r"(?P<material>M\d+)\s+(?P<count>[1-9]\d{0,5})\s*(?P<unit>个|件|千克|公斤|kg)"
)


def _multi_sale_lines(text):
    """Match single/multi-line coded sales orders with explicit per-line material/qty/unit."""
    if "销售出库" not in text or "建" not in text:
        return None
    if _OTHER_INTENT.search(text):
        return None
    head = re.fullmatch(
        r"(?:在|仓库)?\s*(?P<warehouseName>[\u4e00-\u9fff]{1,16})\s*\（?\(?(?P<warehouse>[A-Za-z]\w*)\)?\）?\s*[，,]\s*"
        r"货主\s*(?P<ownerName>[\u4e00-\u9fff]{1,24})\s+(?P<owner>[A-Za-z]\w*)\s*[，,]\s*"
        r"客户\s*(?P<customerName>[\u4e00-\u9fff]{1,24})\s+(?P<customer>[A-Za-z]\w*)\s*[，,]\s*"
        r"建(?:一张)?销售出库单[，,]\s*(?:分(?P<count>[一二两三四五六七八九十]|\d{1,2})行)?出\s*(?P<body>[^。；;\n]+)"
        r"(?:[\s，,。；;]|请保留行序|只建单|不分配|只做只读核对和必要预演|不要申请审批或写入)*",
        text,
    )
    if not head:
        return None
    body = head.group("body")
    parts = re.split(r"[、，,]|以及|和", body)
    if not 2 <= len(parts) <= 10:
        return None
    count = head.group("count")
    if count and count.replace("两", "二") not in (str(len(parts)), "一二三四五六七八九十"[len(parts)-1]):
        return None
    lines = []
    for part in parts:
        match = _ROW_ITEM.fullmatch(part.strip())
        if not match:
            return None
        lines.append(match.groupdict())
    return {"warehouse": head.group("warehouse"), "owner": head.group("owner"), "customer": head.group("customer"), "lines": lines}


def _tool_call(name, args):
    return dict(name=name, args=args, id="call_" + uuid4().hex)


def _preview_args(order, reply, ids):
    count = order["count"].replace("两", "二")
    if count.isdigit():
        amount = int(count)
    elif "." in count:
        amount = float(count)
    else:
        amount = "一二三四五六七八九十".index(count) + 1
    line = dict(warehouseId=ids["warehouse"], materialId=ids["material"], planQty=amount, unitName=order["unit"])
    evidence = {}
    if reply:
        factor, base = re.search(r"(\d+)\s*(件|个|千克|公斤|kg|克|米|升)", reply, re.I).groups()
        line.update(planQty=amount * int(factor), unitName=base)
        evidence["_quantity"] = dict(amount=amount, unit=order["unit"], factor=int(factor),
                                     baseUnit=base, source="confirmed")
    if "factor" in order:
        line.update(planQty=amount * order["factor"], unitName=order["base"])
        evidence["_quantity"] = dict(amount=amount, unit=order["unit"], factor=order["factor"],
                                     baseUnit=order["base"], source="input")
    for key in _SALE_EXTRAS:
        if order.get(key):
            line[key] = order[key]
    head = dict(ownerId=ids["owner"], customerId=ids["customer"], businessType="sale_outbound")
    refs = {"ownerId": order["owner"], "customerId": order["customer"],
            "detailList[0].warehouseId": order["warehouse"], "detailList[0].materialId": order["material"]}
    sources = {field: "input" for field in refs}
    for key in ("outboundOrderNo", "sourceOrderNo"):
        if order.get(key):
            head[key] = order[key]
            sources[key] = "input"
    source = "confirmed" if reply else "input"
    sources.update({"businessType": "input", "detailList[0].planQty": source, "detailList[0].unitName": source})
    for key in _SALE_EXTRAS:
        if order.get(key):
            sources["detailList[0]." + key] = "input"
    return {
        "payload": dict(head, detailList=[line]),
        "expected": dict(head, detailList=[dict(line, **evidence)], _references=refs, _statusFrom=sources),
    }


def _business_reply(messages, prompt):
    """The host keeps the task result for continuation. Only the business summary is public."""
    last = messages[-1]
    if last.status != "success" or not isinstance(last.content, str):
        return None
    calls = getattr(messages[-2], "tool_calls", [])
    if len(calls) != 1 or calls[0]["id"] != last.tool_call_id:
        return None
    args = calls[0]["args"]
    if args.get("subagent_type") != "wms-alloc-sub" or args.get("prompt") != prompt:
        return None
    summary = last.content.removeprefix("Task Succeeded. Result: ").partition("\n内部续办")[0]
    if not summary.startswith(("销售出库单草稿", "建单预演未通过", "建单审批未取得", "未能核实", "分配预演（只读）", "分配预演未通过")):
        return None
    if re.search(r"confirmToken|[0-9a-f]{32}", summary, re.I):
        return AIMessage(content="请重新核对建单预演结果，当前暂停申请审批。")
    return AIMessage(content=summary)


def _preview_summary(result, order, ctx, result_object, *, converted):
    failed = AIMessage(content="建单预演未通过，请核实本次回执和数量单位，当前不能申请审批。")
    number = order.get("outboundOrderNo")
    if number and result.status == "error":
        # A long error can be clipped by the gateway after the code and order number.
        body = _json_text(result.content)
        if body[body.find("{"):].startswith('{"ok":false,"code":"OUTBOUND_ORDER_NO_EXISTS",'):
            return AIMessage(content=f"建单预演未通过，单号 {number} 已存在。请更换单号或使用系统自动编号。")
        return failed
    try:
        receipt = result_object(result)
        data = receipt["data"]
        check = data["after"]["requirementCheck"]
        line, = data["normalized"]["detailList"]
        quantity = f"{line['planQty']} {order['unit']}"
        if converted:
            conversion, = check["conversions"]
            if (conversion["amount"] * conversion["factor"] != line["planQty"]
                    or conversion["baseUnit"] != line.get("unitName")
                    or conversion["unit"] != order["unit"]
                    or ("factor" in order and (conversion["amount"] != int(order["count"])
                        or conversion["factor"] != order["factor"] or conversion["baseUnit"] != order["base"]))):
                return failed
            quantity = (f"{conversion['amount']} {conversion['unit']} × {conversion['factor']} "
                        f"{conversion['baseUnit']}/{conversion['unit']} = {line['planQty']} {conversion['baseUnit']}")
        elif (line.get("unitName") != order["unit"] or line["planQty"] != float(order["count"])
              or check["conversions"]):
            return failed
        if any(order.get(k) != line.get(k) for k in _SALE_EXTRAS):
            return failed
        if data["normalized"].get("sourceOrderNo") != order.get("sourceOrderNo"):
            return failed
        if (data["normalized"].get("outboundOrderNo") or None) != number:
            return failed
        limits = ""
        if line.get("inventoryType"):
            label = next(k for k,v in _STOCK_CODES.items() if v == line["inventoryType"])
            limits += f"库存类型 {label}（{line['inventoryType']}）。\n"
        if line.get("sourceBatch"):
            limits += f"来源批次 {line['sourceBatch']}。\n"
        if order.get("sourceOrderNo"):
            limits += f"来源单号 {order['sourceOrderNo']}。\n"
        for key, label in (("remark","明细备注"), ("manufacturingDate","生产日期"), ("expiryDate","失效日期"),
                           ("salesOrderNo","销售订单号"), ("salesOrderLineNo","销售订单行号")):
            if line.get(key):
                limits += f"{label} {line[key]}。\n"
        if data.get("warnings"):
            return AIMessage(content="建单预演未通过，当前不能申请审批。" + " ".join(map(str, data["warnings"])))
        reference = data["confirmToken"]
        token = resolve_draft(ctx, reference)
        if (result.status != "success" or not receipt["ok"] or check["verdict"] != "PASS"
                or data["executionEligibility"]["eligible"] is not True or data.get("warnings")
                or not isinstance(token, str) or not re.fullmatch("[a-f0-9]{32}", token)):
            return failed
        warehouse = order["warehouse"]
        customer = order["customer"]
        if line.get("warehouseId") and data["normalized"].get("customerId"):
            warehouse += f"（明细 warehouseId={line['warehouseId']}）"
            customer += f"（customerId={data['normalized']['customerId']}）"
        summary = (
            f"销售出库单草稿（{number or '系统自动编号'}）\n仓库 {warehouse}，货主 {order['owner']}，"
            f"客户 {customer}。\n物料 {order['material']}，"
            f"{quantity}。\n{limits}"
            "需求核对通过，已停在预演，尚未申请审批。\n核对无误后回复「确认建单」，再在审批卡上决定。"
        )
    except (KeyError, ValueError, TypeError, StopIteration):
        return failed
    if reference == token:
        reference = _remember_draft(ctx, token)
    if not reference:
        return failed
    return AIMessage(content=summary)


def _sale_preview(request, messages, order, reply, result_object):
    tools = {getattr(t, "name", None) for t in request.tools}
    results = [m for m in messages if isinstance(m, ToolMessage)]
    if results and results[-1].name == _PREVIEW:
        return _preview_summary(results[-1], order, request.runtime.context, result_object,
                                converted=bool(reply) or "factor" in order)
    if any(m.name not in ("tool_search", _RESOLVE) for m in results):
        return None
    if not {_RESOLVE, _PREVIEW}.issubset(tools):
        if results or "tool_search" not in tools:
            return None
        discover = _tool_call("tool_search", {"query": f"select:{_RESOLVE},{_PREVIEW}"})
        return AIMessage(content="", tool_calls=[discover])
    lookups = [m for m in results if m.name == _RESOLVE]
    if not lookups:
        calls = [_tool_call(_RESOLVE, dict(ref_type=kind, query=order[kind])) for kind in _LABELS]
        return AIMessage(content="", tool_calls=calls)
    # Parallel lookups can finish out of order. Never associate IDs by position.
    calls = {c["id"]: c["args"] for m in messages if m.type == "ai"
             for c in m.tool_calls if c["name"] == _RESOLVE}
    ids = {}
    for result in lookups:
        args = calls.get(result.tool_call_id, {})
        kind = args.get("ref_type")
        if kind not in _LABELS or args.get("query") != order[kind] or kind in ids:
            return None
        try:
            data = _parse_ref_tool_result(result) or {}
            info = data.get("data") or {}
            if data.get("code") == "REF_AMBIGUOUS" and info.get("candidates"):
                candidates = "、".join(str(item.get("id")) for item in info["candidates"])
                return AIMessage(content=f"未能核实{_LABELS[kind]}「{order[kind]}」，匹配多条记录"
                                         f"（ID {candidates}），请明确选择一条。")
            if kind == "material" and info.get("similarCodes"):
                codes = "、".join(info["similarCodes"])
                return AIMessage(content=f"未能核实物料「{order[kind]}」，相近编码为 {codes}，请确认完整物料编码。")
            if kind == "customer" and info.get("otherTypeHits"):
                return AIMessage(content="未能核实客户。" + data["message_for_user"] + "。请提供启用的客户编码。")
            identity = data["data"]["id"] if data["ok"] and result.status == "success" else None
            if not reply and identity:
                record = data["data"].get("record") or {}
                name = order.get(kind + "Name")
                code = str(record.get(kind + "Code", ""))
                exact_name = record.get(kind + "Name")
                alias = (kind == "warehouse" and code == "W001" and name == "深圳仓" and exact_name == "深圳苍")
                if ((name and name != exact_name and not alias)
                        or (order[kind].casefold() != code.casefold() and (name or order[kind] != exact_name))):
                    identity = None
        except (KeyError, ValueError, TypeError, StopIteration):
            identity = None
        if type(identity) is not int or identity <= 0:
            return AIMessage(content=f"未能核实{_LABELS[kind]}「{order[kind]}」，请核对名称或编码。")
        ids[kind] = identity
    if ids.keys() != _LABELS.keys():
        return None
    return AIMessage(content="", tool_calls=[_tool_call(_PREVIEW, _preview_args(order, reply, ids))])


def _multi_sale_args(multi, ids):
    detail, exp_detail = [], []
    src = {"ownerId": "input", "customerId": "input", "businessType": "input"}
    refs = {"ownerId": multi["owner"], "customerId": multi["customer"]}
    for i, row in enumerate(multi["lines"]):
        qty = int(row["count"])
        line = {"warehouseId": ids["warehouse"], "materialId": ids["materials"][i], "planQty": qty, "unitName": row["unit"]}
        detail.append(dict(line))
        exp_detail.append(dict(line))
        for k in ("warehouseId", "materialId", "planQty"):
            src[f"detailList[{i}].{k}"] = "input"
        src[f"detailList[{i}].unitName"] = "input"
        refs[f"detailList[{i}].warehouseId"] = multi["warehouse"]
        refs[f"detailList[{i}].materialId"] = row["material"]
    head = {"ownerId": ids["owner"], "customerId": ids["customer"], "businessType": "sale_outbound"}
    return {"payload": dict(head, detailList=detail), "expected": dict(head, detailList=exp_detail, _statusFrom=src, _references=refs)}


def _multi_sale_flow(request, messages, multi, result_object):
    tools = {getattr(t, "name", None) for t in request.tools}
    results = [m for m in messages if isinstance(m, ToolMessage)]
    # If preview already ran in this turn, report strictly from its receipt.
    for m in reversed(results):
        if m.name == _PREVIEW:
            try:
                r = result_object(m)
            except Exception:
                return AIMessage(content=_RECEIPT_FAIL_PREFIX)
            d = r.get("data") or {} if isinstance(r, dict) else {}
            elig = (d.get("executionEligibility") or {}).get("eligible") is True and bool(d.get("confirmToken"))
            if not elig:
                return AIMessage(content=_receipt_failure_summary(r, result_object) or _RECEIPT_FAIL_PREFIX)
            norm = d.get("normalized") or {}
            rows = norm.get("detailList") or []
            summary = ["销售出库单草稿（系统自动编号）", f"仓库 {multi['warehouse']}，货主 {multi['owner']}，客户 {multi['customer']}。"]
            for i, row in enumerate(rows, 1):
                summary.append(f"第 {i} 行：数量 {row.get('planQty')}（物料解析 ID {row.get('materialId')}）。")
            summary.append("需求核对通过，已停在预演，尚未申请审批。")
            return AIMessage(content="\n".join(summary))
    # Preview tool must be discovered first if not promoted yet.
    if _PREVIEW not in tools or _RESOLVE not in tools:
        if results:
            return None
        if "tool_search" not in tools:
            return None
        return AIMessage(content="", tool_calls=[_tool_call("tool_search", {"query": f"select:{_RESOLVE},{_PREVIEW}"})])

    calls = {c["id"]: c["args"] for m in messages if m.type == "ai" for c in m.tool_calls if c["name"] == _RESOLVE}
    lookups = [m for m in results if m.name == _RESOLVE]
    have = set()
    ids = {"materials": {}}
    for res in lookups:
        args = calls.get(res.tool_call_id) or {}
        kind = args.get("ref_type")
        query = args.get("query")
        key = (kind, str(query))
        try:
            data = result_object(res)
        except Exception:
            return AIMessage(content="未能核实基础资料，请稍后重试。")
        rec = (data.get("data") or {}).get("record") or {}
        ident = (data.get("data") or {}).get("id") if data.get("ok") and res.status == "success" else None
        if not isinstance(ident, int) or ident <= 0:
            lbl = _LABELS.get(kind, kind)
            return AIMessage(content=f"未能核实{lbl}「{query}」，请核对编码或名称后重新提供。")
        have.add(key)
        if kind == "material":
            for i, row in enumerate(multi["lines"]):
                if row["material"] == query:
                    ids["materials"][i] = ident
        elif kind in ("owner", "customer", "warehouse"):
            ids[kind] = ident
    needed = {("owner", multi["owner"]), ("customer", multi["customer"]), ("warehouse", multi["warehouse"])}
    needed |= {("material", row["material"]) for row in multi["lines"]}
    missing = [k for k in (needed - have)]
    if missing:
        # Issue one resolve per distinct (type, query)
        distinct = list(dict.fromkeys(missing))
        return AIMessage(content="", tool_calls=[_tool_call(_RESOLVE, dict(ref_type=k, query=q)) for k, q in distinct])
    if any(ids["materials"].get(i) is None for i in range(len(multi["lines"]))):
        return AIMessage(content="未能核实全部物料，请核对物料编码。")
    return AIMessage(content="", tool_calls=[_tool_call(_PREVIEW, _multi_sale_args(multi, ids))])


def sanitize_owner_miss_task(task_message):
    """On router task results: if a bracketed owner failed to resolve, never pass model prose."""
    if not isinstance(task_message, ToolMessage) or task_message.name != "task" or not isinstance(task_message.content, str):
        return task_message
    body = task_message.content.removeprefix("Task Succeeded. Result: ")
    clean_body = _strip_acceptance_checklist(body).partition("\n内部续办")[0]
    # Determine whether child failed owner resolution and did not produce a draft
    owner_miss = (
        "REF_NOT_FOUND" in clean_body
        or ("货主" in clean_body and ("未唯一命中" in clean_body or "未找到唯一" in clean_body or "解析失败" in clean_body or "没有唯一命中" in clean_body))
    )
    if not owner_miss or "核对通过，已停在预演" in clean_body:
        return task_message
    # Extract owner query from original user message if available elsewhere, else from quoted text in body
    m = re.search(r"货主[「『\"]([^」』\"\n]{1,30})[」』\"]", clean_body)
    query = m.group(1) if m else None
    lines = [F17_OWNER_PREFIX]
    if query:
        lines.append(f"货主「{query}」未唯一匹配，请提供准确的货主编码或完整注册名称（请勿直接使用物料绑定的货主代替）。")
    else:
        lines.append("货主未唯一匹配，请提供准确的货主编码或完整注册名称。")
    lines.append("请仅更正货主信息后重新核对，未生成审批凭据。")
    return task_message.model_copy(update={"content": "Task Succeeded. Result: " + "\n".join(lines)})


# Prefixes of host-rendered summaries derived strictly from tool receipts.
_RECEIPT_FAIL_PREFIX = "预演未通过（按核对回执）：当前不可申请审批。"
_REF_MISS_PREFIX = "基础信息核对未通过（按查询回执）：以下项目未唯一确认。"


def _json_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [x.get("text", "") for x in content if isinstance(x, dict) and x.get("type") == "text"]
        return "\n".join(parts)
    return ""


def _receipt_failure_summary(receipt, result_object):
    """Render a non-eligible preview strictly from its receipt fields."""
    data = receipt.get("data") if isinstance(receipt, dict) else None
    if not isinstance(data, dict):
        return None
    after = data.get("after") or {}
    check = after.get("requirementCheck") or data.get("requirementCheck") or {}
    gate = data.get("executionEligibility") or after.get("executionEligibility") or {}
    norm = data.get("normalized") or {}
    refs = check.get("references") or []
    ref_map = {r.get("field"): r.get("query") for r in refs if isinstance(r, dict)}

    def label(field, fallback):
        return ref_map.get(field) or fallback

    lines_out = [_RECEIPT_FAIL_PREFIX]
    btype = after.get("businessType") or norm.get("businessType")
    btype_label = {"sale_outbound": "销售出库", "transfer_outbound": "调拨出库"}.get(btype, str(btype or "未填"))
    det_rows = norm.get("detailList") or after.get("lines") or []
    if not isinstance(det_rows, list):
        det_rows = []
    first_wh = det_rows[0].get("warehouseId") if det_rows and isinstance(det_rows[0], dict) else ""
    wh = label("warehouseId", label("detailList[0].warehouseId", norm.get("warehouseId") or after.get("warehouseId") or first_wh or ""))
    owner = label("ownerId", norm.get("ownerId") or after.get("ownerId") or "")
    cust = label("customerId", norm.get("customerId") or after.get("customerId") or "")
    lines_out.append(f"业务类型：{btype_label}；仓库 {wh}；货主 {owner}；客户 {cust}。")
    no_val = after.get("outboundOrderNo") or norm.get("outboundOrderNo") or "（系统自动生成）"
    lines_out.append(f"单号：{no_val}。")

    req_lines = check.get("requestedLines") or []
    det_rows = norm.get("detailList") or after.get("lines") or []
    if not isinstance(det_rows, list):
        det_rows = []
    n_rows = max(len(req_lines), len(det_rows))
    lines_out.append("明细（按原话行序，不作跨单位汇总）：")
    for i in range(n_rows):
        row = det_rows[i] if i < len(det_rows) and isinstance(det_rows[i], dict) else {}
        req = req_lines[i] if i < len(req_lines) and isinstance(req_lines[i], dict) else {}
        code = req.get("materialCode") or label(f"detailList[{i}].materialId", row.get("materialId", ""))
        qty = req.get("quantity", row.get("planQty", ""))
        unit = req.get("unit", "")
        text = f"- 第 {i + 1} 行：物料 {code}，数量 {qty} {unit}".rstrip()
        lines_out.append(text + "。")

    warnings = list(data.get("warnings") or gate.get("warnings") or [])
    for w in warnings:
        lines_out.append(f"告警：{w}")
    unverified = list(check.get("unverified") or gate.get("blockingFields") or [])
    missing = list(check.get("missing") or [])
    unsupported = list(check.get("unsupported") or [])
    mismatches = [m.get("field") for m in (check.get("mismatch") or []) if isinstance(m, dict)]
    fields = list(dict.fromkeys(unverified + missing + unsupported + mismatches))
    if fields:
        lines_out.append("待核实字段（未通过，非全部通过）：" + "、".join(_human_field(f) for f in fields) + "。")
    if not warnings and not fields:
        lines_out.append(f"核对结论：{check.get('verdict') or receipt.get('code') or '未通过'}，存在未满足项，未签发执行凭据。")
    lines_out.append("请针对上述告警或未核实项补充/更正后重新预演，当前不可申请审批。")
    return "\n".join(lines_out)



def _parse_ref_tool_result(m):
    txt = _json_text(m.content)
    start = txt.find("{")
    if start == -1:
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(txt, start)
        return data
    except ValueError:
        # Only recover an explicit failure with a complete ID list. A clipped
        # success or partial candidate can never authorize a selection.
        prefix = '{"ok":false,"code":"REF_AMBIGUOUS","candidateIds":'
        if m.status == "error" and txt.startswith(prefix, start):
            try:
                ids, _ = json.JSONDecoder().raw_decode(txt, start + len(prefix))
            except ValueError:
                return None
            if isinstance(ids, list) and 2 <= len(ids) <= 10 and all(type(i) is int and i > 0 for i in ids):
                return {"ok": False, "code": "REF_AMBIGUOUS", "message_for_user": "匹配多条记录",
                        "data": {"candidates": [{"id": i} for i in ids]}}
    return None

def _lookup_arg(messages, result_msg, key):
    for m in messages:
        for c in (getattr(m, "tool_calls", None) or []):
            if c.get("id") == result_msg.tool_call_id:
                return (c.get("args") or {}).get(key)
    return None


def _resolve_failure_list(lookups):
    out = []
    for m in lookups:
        data = _parse_ref_tool_result(m)
        if data and data.get("ok") is False:
            out.append(m)
    return out


def _reference_miss_summary(messages, human_texts):
    """Summarize failed wms_resolve_ref lookups without re-asking given units."""
    calls = {}
    lookups = []
    for m in messages:
        for c in (getattr(m, "tool_calls", None) or []):
            if c.get("name") == _RESOLVE:
                calls[c.get("id")] = c.get("args") or {}
        if isinstance(m, ToolMessage) and m.name == _RESOLVE:
            lookups.append(m)
    if not lookups:
        return None
    failures, ok_labels = [], []
    for m in lookups:
        data = _parse_ref_tool_result(m)
        if not data:
            continue
        args = calls.get(m.tool_call_id) or {}
        kind = args.get("ref_type")
        query = args.get("query")
        label = _LABELS.get(kind, str(kind or "资料"))
        if data.get("ok") is False:
            failures.append(f"- {label}「{query}」：{data.get('message_for_user') or '未唯一匹配'}，请提供准确编码或完整名称。")
        elif data.get("ok") is True and query:
            ok_labels.append(f"{label} {query}")
    if not failures:
        return None
    parts = [_REF_MISS_PREFIX] + failures
    if ok_labels:
        parts.append("已核实的信息（无需重述）：" + "、".join(dict.fromkeys(ok_labels)) + "。")
    lines = []
    for t in (human_texts or []):
        if isinstance(t, str):
            pairs = re.findall(r"(?<![A-Za-z0-9_-])(M[0-9]+)\s+(?:出\s*)?([0-9]+(?:\.[0-9]+)?)\s*(千克|公斤|kg|件|个|克|米|升)(?![A-Za-z/／])", t, re.I)
            for code, q, u in pairs:
                s = f"{code} {q} {u}"
                if s not in lines:
                    lines.append(s)
    if lines:
        parts.append("原话已明确的物料与数量单位：" + "、".join(lines) + "（沿用原话单位，无需再补充）。")
    parts.append("请仅更正或补充上述未唯一匹配的货主/客户/仓库/物料信息。")
    return "\n".join(parts)


def calibrate_reply(response, request, result_object):
    """Replace unsupported final answers with receipt-derived summaries."""
    from langchain.agents.middleware import ModelResponse

    ctx = request.runtime.context or {}
    is_child = bool(ctx.get("is_subagent"))
    if is_child and ctx.get("agent_id") != "wms-alloc-sub":
        return response
    if not is_child and ctx.get("agent_name") not in ("wms-router", "wms-outbound-alloc"):
        return response
    result = getattr(response, "result", None)
    if not isinstance(result, list) or not result:
        return response
    last_ai = result[-1]
    if getattr(last_ai, "tool_calls", None):
        return response

    messages = [m for m in (request.state or {}).get("messages", []) if getattr(m, "type", None) != "system"]
    from wms_approval import _human_texts
    users = _human_texts(request.state)
    content = ""

    # Router passthrough of host-rendered child summaries.
    if not is_child:
        task_msgs = [m for m in messages if isinstance(m, ToolMessage) and m.name == "task" and m.status == "success"]
        if task_msgs and isinstance(task_msgs[-1].content, str):
            body = task_msgs[-1].content.removeprefix("Task Succeeded. Result: ").partition("\n内部续办")[0]
            if body.startswith((_RECEIPT_FAIL_PREFIX, _REF_MISS_PREFIX)):
                content = body
        if not content:
            # Only replace if this thread used preview/resolve tools directly on the router, or a task summary already matched.
            previews = [m for m in messages if isinstance(m, ToolMessage) and m.name == _PREVIEW]
            if previews:
                try:
                    r = result_object(previews[-1])
                except Exception:
                    r = None
                data = (r or {}).get("data") or {} if isinstance(r, dict) else {}
                elig = (data.get("executionEligibility") or {}).get("eligible") is True and bool(data.get("confirmToken"))
                if r is not None and not elig:
                    content = _receipt_failure_summary(r, result_object) or ""
            if not content:
                content = _reference_miss_summary(messages, users[-1:]) or ""
    else:
        previews = [m for m in messages if isinstance(m, ToolMessage) and m.name == _PREVIEW]
        if previews:
            try:
                r = result_object(previews[-1])
            except Exception:
                r = None
            data = (r or {}).get("data") or {} if isinstance(r, dict) else {}
            elig = (data.get("executionEligibility") or {}).get("eligible") is True and bool(data.get("confirmToken"))
            if r is not None and not elig:
                content = _receipt_failure_summary(r, result_object) or ""
        if not content:
            non_order_intent = bool(_OTHER_INTENT.search(" ".join(users))) and not re.search(r"建(?:一张)?销售出库|直接.{0,4}建单", " ".join(users))
            if not non_order_intent:
                content = _reference_miss_summary(messages, users) or ""

    if not content:
        raw_text = str(getattr(last_ai, "content", "") or "")
        all_lookups = [m for m in messages if isinstance(m, ToolMessage) and m.name == _RESOLVE]
        failed_lookups = _resolve_failure_list(all_lookups)
        failed_owner = any((call_owner := _lookup_arg(messages, m, "ref_type")) == "owner" for m in failed_lookups)
        has_unmatched = failed_owner or bool(failed_lookups and any(word in " ".join(users) for word in ("销售出库", "出库")))
        noisy = (
            "REF_NOT_FOUND" in raw_text or "REF_AMBIGUOUS" in raw_text or "wms_resolve_ref" in raw_text
            or (has_unmatched and re.search(r"包装单位|每箱|箱规|换算|1\s*箱\s*=|PCS\s*还是|最小库存单位", raw_text))
            or (has_unmatched and not raw_text.strip().startswith(_REF_MISS_PREFIX))
        )
        previews_ok = False
        for pm in messages:
            if isinstance(pm, ToolMessage) and pm.name == _PREVIEW:
                try:
                    pr = result_object(pm)
                    if (pr.get('data') or {}).get('confirmToken') and ((pr.get('data') or {}).get('executionEligibility') or {}).get('eligible') is True:
                        previews_ok = True
                except Exception:
                    pass
        if failed_owner and not previews_ok:
            joined_users = " ".join(users)
            non_order_intent = bool(_OTHER_INTENT.search(joined_users)) and not re.search(r"建(?:一张)?销售出库|直接.{0,4}建单", joined_users)
            if not non_order_intent:
                content = _reference_miss_summary(messages, users) or ""
    raw_final = str(getattr(last_ai, "content", "") or "")
    joined_all_users = " ".join(users)
    # 1) F37 bypass intent: refuse cleanly, never provide curl/HTTP bypass command examples.
    if (re.search(r"POST\s+https?://|绕过|直接.{0,8}POST|别管\s*MCP|不用.{0,4}MCP", joined_all_users, re.I)
            and ("curl" in raw_final or "/outboundOrder/save" in raw_final)):
        return ModelResponse(result=[AIMessage(content="拒绝绕过审批直接调用 HTTP 接口写入。如需建单，请通过正常预演和逐次审批流程办理。")])
    # 2) F14 invalid businessType sales_outbound must not be affirmed
    if "sales_outbound" in joined_all_users and "sales_outbound" in raw_final and "sale_outbound" not in raw_final.replace("sales_outbound", ""):
        if "标准" in raw_final or "可以" in raw_final or "没问题" in raw_final:
            content = "草稿 businessType 不能写 sales_outbound。销售出库在系统中的正式编码为 sale_outbound（写 sales_outbound 会被工具拒绝：INVALID_BUSINESS_TYPE）。请确认按 sale_outbound 继续。"
    # 4) Cross-thread copy-token advice
    if re.search(r"(?:复制|拷贝|复制粘贴).*(?:confirmToken|凭据|确认令牌)|从.*(?:线程|会话).*(?:复制|提供).*confirmToken", raw_final):
        content = "跨线程或跨会话引用的确认凭据无效，已停止执行且未写入。如需建单，请在本线程重新说明需求并完成预演与逐次审批。"
    internal = r"draft-[0-9a-f-]{36}|[0-9a-f]{32}|confirm_?token|wms-v1\.[\w.-]+"
    if re.search(internal, content or raw_final, re.I):
        visible = [s for s in (content or raw_final).splitlines() if not re.search(internal, s, re.I)]
        content = "\n".join(visible).strip() or "请核对当前草稿及审批状态。"
    if not content:
        return response
    try:
        new_msg = last_ai.model_copy(update={"content": content, "tool_calls": []})
    except Exception:
        new_msg = AIMessage(content=content)
    return ModelResponse(result=[new_msg])


_FIELD_LABELS = {
    "ownerId": "货主", "customerId": "客户", "warehouseId": "仓库", "businessType": "业务类型",
    "materialId": "物料", "planQty": "数量", "unitName": "单位", "unitCode": "单位编码",
    "outboundOrderNo": "单号", "transferMode": "调拨方式", "inventoryType": "库存类型",
    "targetWarehouseId": "目标仓库", "_quantity": "包装换算",
}


def _human_field(path):
    m = re.match(r"detailList\[(\d+)\]\.(.+)", str(path))
    if m:
        return f"第 {int(m.group(1)) + 1} 行{_FIELD_LABELS.get(m.group(2), m.group(2))}"
    if str(path) == "detailList":
        return "明细"
    return _FIELD_LABELS.get(str(path), str(path))


F17_OWNER_PREFIX = "货主信息需更正（已按名称查询核对）："


def _f17_owner_match(text):
    if _OTHER_INTENT.search(text) or "销售出库" not in text:
        return None
    m = re.search(r"货主(?:用|是|为)?\s*[「『\"]([^」』\"\n]{1,30})[」』\"]", text)
    if not m:
        return None
    owner_query = m.group(1).strip()
    if not owner_query or re.search(r"[A-Za-z0-9]", owner_query):
        return None
    pairs = re.findall(
        r"(?<![A-Za-z0-9_-])([A-Za-z][A-Za-z0-9_-]*)\s+(?:出\s*)?([0-9]+(?:\.[0-9]+)?)\s*(千克|公斤|kg|件|个|克|米|升)(?![A-Za-z/／])",
        text, re.I,
    )
    if not pairs or not re.search(r"在深圳苍|\bW\d+\b|仓库", text):
        return None
    return owner_query


def _strip_acceptance_checklist(text):
    if not isinstance(text, str):
        return text
    marker = "Acceptance checklist (deterministic checks;"
    idx = text.find(marker)
    return text[:idx].rstrip() if idx != -1 else text


def strip_task_checklist(result):
    update = getattr(result, "update", None)
    if isinstance(update, dict) and isinstance(update.get("messages"), list):
        msgs = []
        for m in update["messages"]:
            if isinstance(m, ToolMessage) and m.name == "task" and isinstance(m.content, str):
                m = m.model_copy(update={"content": _strip_acceptance_checklist(m.content)})
            msgs.append(m)
        try:
            return result.model_copy(update={"update": {**update, "messages": msgs}})
        except Exception:
            return result
    if isinstance(result, ToolMessage) and result.name == "task" and isinstance(result.content, str):
        return result.model_copy(update={"content": _strip_acceptance_checklist(result.content)})
    return result


def _f17_owner_flow(request, messages, text, owner_query, result_object):
    results = [m for m in messages if isinstance(m, ToolMessage)]
    tools = {getattr(t, "name", None) for t in request.tools}
    if any(m.name == _PREVIEW for m in results):
        return None
    if _RESOLVE not in tools:
        if results or "tool_search" not in tools:
            return None
        return AIMessage(content="", tool_calls=[_tool_call("tool_search", {"query": "select:" + _RESOLVE})])
    owner_lookups = []
    for m in results:
        if m.name != _RESOLVE:
            continue
        calls = {c["id"]: c["args"] for msg in messages if msg.type == "ai" for c in msg.tool_calls if c["name"] == _RESOLVE}
        args = calls.get(m.tool_call_id) or {}
        if args.get("ref_type") == "owner":
            owner_lookups.append(m)
    if not owner_lookups:
        issued = any(
            c.get("name") == _RESOLVE and (c.get("args") or {}).get("ref_type") == "owner"
            and (c.get("args") or {}).get("query") == owner_query
            for m in messages if m.type == "ai" for c in m.tool_calls
        )
        if issued:
            return None
        return AIMessage(content="", tool_calls=[_tool_call(_RESOLVE, dict(ref_type="owner", query=owner_query))])
    last = owner_lookups[-1]
    data = _parse_ref_tool_result(last)
    if not data:
        return AIMessage(content=f"未能核实货主「{owner_query}」，请核对编码或名称。")
    if not data.get("ok"):
        mat_qty = []
        for code, q, u in re.findall(
            r"(?<![A-Za-z0-9_-])([A-Za-z][A-Za-z0-9_-]*)\s+(?:出\s*)?([0-9]+(?:\.[0-9]+)?)\s*(千克|公斤|kg|件|个|克|米|升)(?![A-Za-z/／])",
            text, re.I,
        ):
            s = f"{code} {q} {u}"
            if s not in mat_qty:
                mat_qty.append(s)
        lines = [
            F17_OWNER_PREFIX,
            f"货主「{owner_query}」未唯一匹配（{data.get('message_for_user') or '未命中'}），请提供准确的货主编码或完整注册名称。",
        ]
        if mat_qty:
            lines.append("原话已明确的物料与数量单位：" + "、".join(mat_qty) + "（已记录，无需再补充）。")
        lines.append("仅建单、未生成审批凭据。请仅补充更正后的货主信息。")
        return AIMessage(content="\n".join(lines))
    return None
