// 一句话解析的纯函数回归：直接从 index.html 里抽真实代码执行，不复制逻辑。
// 只依赖 node，不需要浏览器/服务，可随时跑：node parse-check.js
const fs = require("fs");
const path = require("path");

const SRC = fs.readFileSync(path.join(__dirname, "index.html"), "utf8");

function fnEnd(name) {
  const i = SRC.indexOf("function " + name);
  if (i < 0) throw new Error("index.html 里找不到 " + name);
  let d = 0;
  for (let k = SRC.indexOf("{", i); k < SRC.length; k++) {
    if (SRC[k] === "{") d++;
    else if (SRC[k] === "}") { d--; if (!d) return k + 1; }
  }
}
function fn(name) { return SRC.slice(SRC.indexOf("function " + name), fnEnd(name)); }

const isoOf = (d) => {
  const p = (n) => (n < 10 ? "0" : "") + n;
  return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate());
};
const TODAY = isoOf(new Date());
const D1 = new Date(); D1.setDate(D1.getDate() + 1);
const TOMORROW = isoOf(D1);
const D2 = new Date(); D2.setDate(D2.getDate() + 2);
const DAY_AFTER = isoOf(D2);
// 本周一（周一为一周之始）
function weekStart(d) {
  const x = new Date(d.getTime());
  x.setDate(x.getDate() - ((x.getDay() + 6) % 7));
  return x;
}
// 「下周 dow」（1=周一）：= 下周一 + (dow-1)，与实现同口径（以本周一起算）
// 今天周四时「下周一」是 4 天后，不是 11 天后 —— 老写法在这里会造成假 PASS
function nextDow(dow) {
  const d = weekStart(new Date());
  d.setDate(d.getDate() + 7 + (dow === 0 ? 7 : dow) - 1);
  return isoOf(d);
}

// WEEK_CN 到 parseMulti 在源码里是连续的一段，整段搬过来最不容易走样
const block = SRC.slice(SRC.indexOf("var WEEK_CN"), fnEnd("parseMulti"));
const body = [
  fn("pad"), fn("iso"), fn("todayIso"), fn("parseIso"), fn("addDays"),
  block,
  "var S = { selected: " + JSON.stringify(TODAY) + " };",
  "module.exports = { parseQuick, parseMulti, splitByTime, findTimeMarks, stripWhen, stripWhenRaw, overlapHM, crossesDay, findEntities, resolveRefs };",
].join("\n");

const tmp = path.join(__dirname, ".parse-check.tmp.js");
fs.writeFileSync(tmp, body);
const M = require(tmp);
fs.unlinkSync(tmp);

let pass = 0, fail = 0;
function check(label, got, want) {
  const g = JSON.stringify(got), w = JSON.stringify(want);
  if (g === w) { pass++; console.log("  PASS  " + label); }
  else { fail++; console.log("  FAIL  " + label + "\n        期望 " + w + "\n        实际 " + g); }
}
const brief = (items) =>
  items ? items.map((i) => (i.kind === "event" ? i.dstart + "-" + i.dend : "事务") + "|" + i.title) : null;

console.log("\nT1 一段话里 5 个时刻 → 拆成 5 条，结束时间自动接续");
const r1 = M.parseMulti("早上10点客户xx到公司交流xx，11点会议室交流xx，12点午餐，14点xx，17点送客户到宾馆");
check("条数", r1 && r1.length, 5);
check("时间与标题", brief(r1), [
  "10:00-11:00|客户xx到公司交流xx",
  "11:00-12:00|会议室交流xx",
  "12:00-13:00|午餐",
  "14:00-15:00|xx",
  "17:00-18:00|送客户到宾馆",
]);
check("日期统一取当前选中日", r1 && r1.every((x) => x.date === TODAY), true);
check("「客户交流」判为会议", r1 && r1[0].tag, "meet");

console.log("\nT2 「明天」只写一次，也要应用到所有条；中文区间要合并成一条");
const r2 = M.parseMulti("明天早上9点晨会，10点半评审齐天换皮，下午2点到4点对齐S1");
check("条数", r2 && r2.length, 3);
check("时间与标题", brief(r2), [
  "09:00-10:00|晨会",
  "10:30-11:30|评审齐天换皮",
  "14:00-16:00|对齐S1",
]);
check("日期=明天", r2 && r2[0].date, TOMORROW);

console.log("\nT3 单条输入不能被误判成多事件");
check("15:00-16:30 区间", M.splitByTime("15:00-16:30 对齐 S1 验收口径"), null);
check("明天下午3点开周会", M.splitByTime("明天下午3点开周会"), null);
check("10点开会", M.splitByTime("10点开会"), null);
check("无时间的事务", M.splitByTime("梳理通勤要看的指标"), null);

console.log("\nT4 锚点之前有实质内容 → 单独成一条事务");
const r4 = M.parseMulti("明天和客户吃饭，10点客户到访，12点午餐");
check("条数", r4 && r4.length, 3);
check("首条为事务", r4 && r4[0].kind, "matter");
check("事务标题剥掉日期词", r4 && r4[0].title, "和客户吃饭");
check("后面两条是日程", brief(r4 && r4.slice(1)), ["10:00-11:00|客户到访", "12:00-13:00|午餐"]);

console.log("\nT5 空档超过 1 小时不合并，默认各占 1 小时");
const r5 = M.parseMulti("12点午餐，15点看产线");
check("午餐 12:00-13:00", brief(r5)[0], "12:00-13:00|午餐");
check("看产线 15:00-16:00", brief(r5)[1], "15:00-16:00|看产线");

console.log("\nT6 半点和中文冒号都要认");
const r6 = M.parseMulti("9点半站会，11：30 客户拜访");
check("9:30 / 11:30", brief(r6), ["09:30-10:30|站会", "11:30-12:30|客户拜访"]);

console.log("\nT7 stripWhen 两种语义：纯剥离可为空，标题兜底不为空");
check("纯剥离「明天」= 空", M.stripWhenRaw("明天"), "");
check("标题兜底「明天」= 原文", M.stripWhen("明天"), "明天");
check("标题剥掉时间词", M.stripWhen("明天下午3点开会"), "开会");

console.log("\nT8 跨天多事件：日期是游标，不是整段一个值");
const r8 = M.parseMulti("明天上午10点开会，后天下午3点复盘");
check("条数", r8 && r8.length, 2);
check("#1 落在明天", r8 && r8[0].date, TOMORROW);
check("#2 落在后天", r8 && r8[1].date, DAY_AFTER);
check("#2 标题不含日期词（「后天」跟着它自己走）", r8 && r8[1].title, "复盘");
const r8b = M.parseMulti("下周一上午10点开会，下周二上午10点复盘");
check("下周一/下周二 各自正确", r8b && [r8b[0].date, r8b[1].date], [nextDow(1), nextDow(2)]);

console.log("\nT9 中文数字（语音口述几乎都是这种）");
check("上午十点", M.parseQuick("明天上午十点开会").start, "10:00");
check("九点一刻", M.parseQuick("后天九点一刻出发").start, "09:15");
check("十点半", M.parseQuick("十点半开会").start, "10:30");
const r9 = M.parseQuick("下午三点到五点评审");
check("下午三点到五点", [r9.start, r9.end], ["15:00", "17:00"]);
check("「一点问题」不当时间", M.parseQuick("有一点问题要确认").hasTime, false);
check("「一点问题」不从标题删词", M.parseQuick("有一点问题要确认").title, "有一点问题要确认");

console.log("\nT10 「X点前 / X日前」= 截止，进事务而不是日程");
const d1 = M.parseQuick("11月30日前交材料");
check("不占时间块", d1.hasTime, false);
check("due = 11-30", d1.due, "2026-11-30");
check("标题保留「前」", /前/.test(d1.title), true);
check("没写日期时 due = 今天", M.parseQuick("争取10点前搞定").due, TODAY);
check("不拆成多条", M.parseMulti("争取10点前搞定"), null);

console.log("\nT11 残留清理与边界");
check("「2026年」不残留", M.parseQuick("2026年11月30日提交报告").title, "提交报告");
check("「这周三」不残留「这」", M.parseQuick("这周三开会").title, "开会");
check("「30号」无月份也认", M.parseQuick("30号交材料").date, TODAY.slice(0, 8) + "30");
const r11 = M.parseQuick("明天下午2点到4点开会");
check("单条中文区间不丢结束", [r11.start, r11.end, r11.title], ["14:00", "16:00", "开会"]);
check("跨午夜落到次日", M.parseMulti("23点值班，1点换班")[1].date, TOMORROW);
check("「明早」不被拆成两条", M.parseMulti("明早9点开会"), null);
check("量词「订3点水」不被拆成两条", M.parseMulti("订3点水"), null);

console.log("\nT12 一段里既有日程又有截止：在「X前」处再切一刀");
const r12 = M.parseMulti("明天上午10点开会，后天下午3点复盘，11月30日前交材料");
check("条数", r12 && r12.length, 3);
check("前两条是日程", r12 && [r12[0].kind, r12[1].kind], ["event", "event"]);
check("日期各自正确", r12 && [r12[0].date, r12[1].date], [TOMORROW, DAY_AFTER]);
check("第三条是截止事务且标题完整",
  r12 && [r12[2].kind, r12[2].date, r12[2].title],
  ["matter", TODAY.slice(0, 4) + "-11-30", "11月30日前交材料"]);

console.log("\nT13 周末 / 月底 / 下下周 / 12 小时制 / 跨午夜");
const endOfMonth = (plus) => {
  const b = new Date(); return isoOf(new Date(b.getFullYear(), b.getMonth() + plus + 1, 0));
};
const curSat = (() => { const d = new Date(); d.setDate(d.getDate() + (6 - d.getDay() + 7) % 7); return isoOf(d); })();
const nextSat = (() => { const d = new Date(); d.setDate(d.getDate() + (6 - d.getDay() + 7) % 7 + 7); return isoOf(d); })();
const nextNextDow = (dow) => {
  const d = weekStart(new Date()); d.setDate(d.getDate() + 14 + (dow === 0 ? 7 : dow) - 1);
  return isoOf(d);
};
check("「周末」= 本周六", M.parseQuick("周末爬山").date, curSat);
check("「周末」不留残留", M.parseQuick("周末爬山").title, "爬山");
check("「这周末」= 本周六", M.parseQuick("这周末团建").date, curSat);
check("「下周末」= 下周六", M.parseQuick("下周末陪家人").date, nextSat);
check("「月底」= 本月最后一天", M.parseQuick("月底交报表").date, endOfMonth(0));
check("「下个月底」= 下月最后一天", M.parseQuick("下个月底复盘").date, endOfMonth(1));
check("「下个月底」标题不留「下个」", M.parseQuick("下个月底复盘").title, "复盘");
check("「下下周三」", M.parseQuick("下下周三开会").date, nextNextDow(3));
check("「下下周三」标题完整", M.parseQuick("下下周三开会").title, "开会");

check("2pm", M.parseQuick("明天2pm开会").start, "14:00");
check("2:30pm", M.parseQuick("明天2:30pm评审").start, "14:30");
check("12am = 00:00", M.parseQuick("明天12am发版").start, "00:00");
check("12pm = 12:00", M.parseQuick("明天12pm午餐").start, "12:00");
check("「2pm」不残留进标题", M.parseQuick("明天2pm开会").title, "开会");

check("23 点结束落 00:00 而非 23:59", M.parseQuick("23点开会").end, "00:00");
// 注意：parseQuick 不做多锚点判断（那是 parseMulti 的职责），这里只验 parseMulti 的跨天游标
const m13 = M.parseMulti("23点值班，1点换班");
check("跨午夜 #1 是今天", m13 && m13[0].date, TODAY);
check("跨午夜 #2 是明天", m13 && m13[1].date, TOMORROW);

console.log("\nT14 时间重叠判定（冲突提示的地基）");
check("完全重叠", M.overlapHM("10:00", "11:00", "10:00", "11:00"), true);
check("部分重叠", M.overlapHM("10:00", "11:00", "10:30", "11:30"), true);
check("包含关系", M.overlapHM("09:00", "12:00", "10:00", "11:00"), true);
check("首尾相接不算冲突", M.overlapHM("10:00", "11:00", "11:00", "12:00"), false);
check("首尾相接（反向）", M.overlapHM("11:00", "12:00", "10:00", "11:00"), false);
check("完全错开", M.overlapHM("10:00", "11:00", "14:00", "15:00"), false);
check("跨天块 vs 当天深夜", M.overlapHM("23:00", "00:00", "23:30", "01:00"), true);
check("跨天块 vs 次日上午不误报", M.overlapHM("23:00", "00:00", "10:00", "11:00"), false);
check("crossesDay 认出 23:00→00:00", M.crossesDay({ start: "23:00", end: "00:00" }), true);
check("crossesDay 不误判普通日程", M.crossesDay({ start: "10:00", end: "11:00" }), false);

console.log("\nT15 同名多条要消歧（否则落库后两条一模一样，自己都分不清）");
const d15a = M.parseMulti("9点开会，10点开会");
check("同日不同时 → 补时刻", d15a && d15a.map((x) => x.title), ["开会（09:00）", "开会（10:00）"]);
const d15b = M.parseMulti("9点评审，10点评审，11点评审");
check("三条同名 → 三条都补", d15b && d15b.map((x) => x.title),
  ["评审（09:00）", "评审（10:00）", "评审（11:00）"]);
const d15c = M.parseMulti("明天9点开会，后天9点开会");
check("不同天同一时刻 → 补日期", d15c && d15c.map((x) => x.title),
  ["开会（" + TOMORROW.slice(5) + "）", "开会（" + DAY_AFTER.slice(5) + "）"]);
const d15d = M.parseMulti("9点开会，9点开会");
check("同日同时同标题 → 补序号", d15d && d15d.map((x) => x.title), ["开会（1）", "开会（2）"]);
const d15e = M.parseMulti("早上10点客户到公司交流，11点会议室交流，12点午餐，14点看产线，17点送客户到宾馆");
check("标题本来就不重复的不动它", d15e && d15e.map((x) => x.title),
  ["客户到公司交流", "会议室交流", "午餐", "看产线", "送客户到宾馆"]);
const d15f = M.parseMulti("9点开会，10点评审");
check("不同名不加后缀", d15f && d15f.map((x) => x.title), ["开会", "评审"]);
const d15g = M.parseMulti("9点跟张总开会，10点跟李总开会");
check("差异在标题里的不动", d15g && d15g.map((x) => x.title), ["跟张总开会", "跟李总开会"]);
// 事务与日程分开分组：一条事务 + 一条日程同名，各自在各自列表里，不该被当成重复
const d15h = M.parseMulti("交材料，9点交材料，10点复盘");
check("日程/事务同名不算重复", d15h && d15h.map((x) => x.kind + ":" + x.title),
  ["matter:交材料", "event:交材料", "event:复盘"]);
const d15i = M.parseMulti("9点交材料，10点交材料，11月30日前交材料");
check("同名日程消歧、事务标题不动",
  d15i && d15i.map((x) => x.title),
  ["交材料（09:00）", "交材料（10:00）", "11月30日前交材料"]);

console.log("\nT16 「只给时段不给钟点」要单独成段，不能并进上一条");
// 真实口述：客户来访一整天，中间「下午带他看现场」没给具体时刻
const q16 = M.parseMulti("今天早上10点客户王东升来公司参观交流，商谈郑州新龙湖的项目，" +
  "12点在小别墅餐厅接待他，下午带他到项目现场参考一下，晚上8点送他到机场");
check("四件事拆成四条", q16 && q16.length, 4);
check("时间依次正确", q16 && q16.map((x) => x.dstart || "—"), ["10:00", "12:00", "—", "20:00"]);
check("「下午」那段不占时间块、独立成事务", q16 && q16[2].kind, "matter");
check("「下午」留在标题里（信息不丢）", q16 && q16[2].title, "下午带王东升到项目现场参考一下");
check("接待他 与 送机场 没被并进同一条",
  q16 && [q16[1].title, q16[3].title], ["在小别墅餐厅接待王东升", "送王东升到机场"]);

const q16b = M.parseMulti("上午10点开会，下午整理材料，晚上8点复盘");
check("同样的结构换一组说法", q16b && q16b.map((x) => (x.dstart || "—") + "|" + x.kind),
  ["10:00|event", "—|matter", "20:00|event"]);
check("「下午3点」仍是时刻前缀，不会被切成两段",
  M.parseMulti("下午3点开会，4点评审") !== null, true);

console.log("\nT17 同一句话里时间要递增：「8点」在中午之后说就是 20 点");
const q17 = M.parseMulti("10点客户到公司交流，12点午餐，下午带他看产线，8点送机场");
check("12 点之后的「8点」→ 20:00", q17 && q17[3].dstart, "20:00");
check("「9点开会，3点评审」→ 15:00",
  M.parseMulti("9点开会，3点评审").map((x) => x.dstart), ["09:00", "15:00"]);
check("「10点开会，8点复盘」→ 20:00",
  M.parseMulti("10点开会，8点复盘").map((x) => x.dstart), ["10:00", "20:00"]);
// 跨午夜不能被这条规则误伤
const q17b = M.parseMulti("23点值班，1点换班");
check("「23点值班，1点换班」仍是次日 01:00",
  q17b && [q17b[1].dstart, q17b[1].date], ["01:00", TOMORROW]);
check("写了时段前缀就不推断（「晚上8点」保持 20:00）",
  M.parseMulti("12点午餐，晚上8点复盘").map((x) => x.dstart), ["12:00", "20:00"]);
check("单条只给时段不拆（走单条事务路径）", M.parseMulti("下午带他参观"), null);

console.log("\nT18 指代回填：子任务里必须有「他」到底是谁");
const ENT = M.findEntities("今天早上10点客户王东升来公司参观交流，商谈郑州新龙湖的项目，12点在小别墅餐厅接待他");
check("认出人名", ENT.filter((e) => e.kind === "person").map((e) => e.text), ["王东升"]);
check("认出项目", ENT.filter((e) => e.kind === "thing").map((e) => e.text), ["郑州新龙湖的项目"]);
check("「带他到项目现场」不会被当成一个事物实体",
  M.findEntities("下午带他到项目现场参考一下").length, 0);

const q18 = M.parseMulti("客户王东升来公司，12点接待他，晚上8点送他到机场");
check("「他」被换成人名", q18 && q18.map((x) => x.title),
  ["客户王东升来公司", "接待王东升", "送王东升到机场"]);

check("没有人名时保持原样（不猜）",
  M.parseMulti("10点开会，12点接待他").map((x) => x.title), ["开会", "接待他"]);
check("两个候选人时保持原样（不猜）",
  M.parseMulti("客户王东升和李总来公司，12点接待他，晚上8点送他走").map((x) => x.title),
  ["客户王东升和李总来公司", "接待他", "送他走"]);
check("复数保留复数的意思，「他们」→「王东升他们」",
  M.parseMulti("客户王东升来公司，12点接待他们，18点送行").map((x) => x.title),
  ["客户王东升来公司", "接待王东升他们", "送行"]);
check("「这几位」→「王总这几位」",
  M.parseMulti("王总来公司，12点招待这几位，18点送行").map((x) => x.title),
  ["王总来公司", "招待王总这几位", "送行"]);
check("裸人名也认（没写称谓）",
  M.parseMulti("王东升来公司，12点接待他，18点送他走").map((x) => x.title),
  ["王东升来公司", "接待王东升", "送王东升走"]);
check("「马上到」「高铁到」不当人名",
  M.findEntities("高铁到站，马上到公司").filter((e) => e.kind === "person").map((e) => e.text), []);
check("「其他」不能被误换成名字",
  M.parseMulti("客户王东升来公司，10点开会，11点聊其他事情").map((x) => x.title),
  ["客户王东升来公司", "开会", "聊其他事情"]);
check("「张总」这种称谓也认",
  M.parseMulti("客户张总来公司，8点陪他吃饭，10点送他回酒店").map((x) => x.title),
  ["客户张总来公司", "陪张总吃饭", "送张总回酒店"]);
check("「副总」不算人名", M.findEntities("副总来说明情况").filter((e) => e.kind === "person").length, 0);

const q18b = M.parseMulti("10点客户王东升来谈新龙湖项目，下午这个要尽快立项");
check("「这个」换回最近的项目", q18b && q18b[1].title, "下午新龙湖项目要尽快立项");
check("「那个项目」不重复替换",
  M.resolveRefs("那个项目下周再看", [{ at: 0, text: "新龙湖项目", kind: "thing" }]), "那个项目下周再看");
// 没有项目/方案这类实体时，「这个」退回到「上一件事」
check("「这个」指代整件事时用上一条标题",
  M.parseMulti("10点开会讨论预算，下午这个要定下来").map((x) => x.title),
  ["开会讨论预算", "下午开会讨论预算要定下来"]);

console.log("\n结果：" + pass + " PASS / " + fail + " FAIL\n");
process.exit(fail ? 1 : 0);
