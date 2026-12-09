import type { Message } from "@langchain/langgraph-sdk";
import { expect, test } from "@rstest/core";

import { getMessageGroups, type MessageGroup } from "@/core/messages/utils";

function ai(
  id: string,
  content: string,
  options: { presentFiles?: string[]; otherTool?: string; runId?: string } = {},
): Message {
  const toolCalls: NonNullable<Extract<Message, { type: "ai" }>["tool_calls"]> =
    [];
  if (options.presentFiles) {
    toolCalls.push({
      id: `${id}-present`,
      name: "present_files",
      args: { filepaths: options.presentFiles },
      type: "tool_call",
    });
  }
  if (options.otherTool) {
    toolCalls.push({
      id: `${id}-other`,
      name: options.otherTool,
      args: {},
      type: "tool_call",
    });
  }
  return {
    id,
    type: "ai",
    content,
    tool_calls: toolCalls,
    run_id: options.runId,
  } as unknown as Message;
}

function human(id: string, content: string): Message {
  return { id, type: "human", content } as Message;
}

function tool(id: string, toolCallId: string): Message {
  return {
    id,
    type: "tool",
    content: "Successfully presented files",
    tool_call_id: toolCallId,
  } as Message;
}

const FILE = "/mnt/user-data/outputs/report.xlsx";

/** `Message` is a union, so narrow before reading `tool_calls`. */
function toolCallsOf(group: MessageGroup | undefined) {
  const message = group?.messages[0];
  return message?.type === "ai" ? message.tool_calls : undefined;
}

test("deliverable cards render after the turn's closing text, not at the call site", () => {
  const groups = getMessageGroups([
    human("h1", "make a report"),
    ai("a1", "I'll build it."),
    ai("a2", "Here is the summary.", { presentFiles: [FILE] }),
    tool("t1", "a2-present"),
    ai("a3", "The file is ready — click the link above."),
  ]);

  // The closing sentence ("click the link above") is now above the card, and the
  // card is the last group of the turn.
  const types = groups.map((group) => group.type);
  expect(types).toEqual([
    "human",
    "assistant",
    "assistant",
    "assistant",
    "assistant:present-files",
  ]);
  const card = groups.at(-1);
  expect(card?.type).toBe("assistant:present-files");
  // Card-only copy: no text of its own (the text stays in place above).
  expect(card?.messages[0]?.content).toBe("");
  expect(
    toolCallsOf(
      getMessageGroups([ai("a2", "text", { presentFiles: [FILE] })]).at(-1),
    )?.[0]?.args,
  ).toEqual({ filepaths: [FILE] });
});

test("cards stay inside their own turn when the conversation continues", () => {
  const groups = getMessageGroups([
    human("h1", "first"),
    ai("a1", "done", { presentFiles: [FILE] }),
    tool("t1", "a1-present"),
    human("h2", "second"),
    ai("a2", "plain answer"),
  ]);

  expect(groups.map((group) => group.type)).toEqual([
    "human",
    "assistant",
    "assistant:present-files",
    "human",
    "assistant",
  ]);
  expect(groups[2]?.messages[0]?.id).toBe("a1");
});

test("a presenting message with other tool calls still shows its steps, and keeps its text", () => {
  const groups = getMessageGroups([
    human("h1", "go"),
    ai("a1", "writing", { presentFiles: [FILE], otherTool: "write_file" }),
  ]);

  expect(groups.map((group) => group.type)).toEqual([
    "human",
    "assistant:processing",
    "assistant:present-files",
  ]);
  expect(groups[1]?.messages[0]?.content).toBe("writing");
  expect(toolCallsOf(groups[1])?.map((call) => call.name)).toEqual([
    "write_file",
  ]);
});

test("the card copy keeps the run id so per-run archive lookups still resolve", () => {
  const groups = getMessageGroups([
    human("h1", "go"),
    ai("a1", "", { presentFiles: [FILE], runId: "run-1" }),
  ]);

  const card = groups.at(-1);
  expect(card?.type).toBe("assistant:present-files");
  expect((card?.messages[0] as { run_id?: string } | undefined)?.run_id).toBe(
    "run-1",
  );
});

test("a run that presents the same file three times renders one card", () => {
  // Mirrors the thread that reported this: the auto-present middleware injects
  // a call because the terminal response looked like it forgot, and the model
  // then presents twice more on the loop's following turns. Same run, same
  // path — the turn must stack the card once, not three times.
  const run = "run-1";
  const groups = getMessageGroups([
    human("h1", "完成产品设计吧"),
    ai("a1", "收到。", { otherTool: "write_file", runId: run }),
    tool("t1", "a1-other"),
    ai("a2", "已完成，文件保存在 …/PRD.md", { runId: run }),
    ai("a3", "", { presentFiles: [FILE], runId: run }),
    tool("t2", "a3-present"),
    ai("a4", "我已经为你整理了一份 PRD。", {
      presentFiles: [FILE],
      runId: run,
    }),
    tool("t3", "a4-present"),
    ai("a5", "收到。为了填补这一鸿沟，我为你整理了一份 PRD。", {
      presentFiles: [FILE],
      runId: run,
    }),
    tool("t4", "a5-present"),
    ai("a6", "以下是为你整理的完整产品设计包。"),
  ]);

  const cards = groups.filter(
    (group) => group.type === "assistant:present-files",
  );
  expect(cards).toHaveLength(1);
  // The card is still the last thing in the turn, and it is the run's final
  // presentation — the group the artifact archive anchors on.
  expect(groups.at(-1)?.type).toBe("assistant:present-files");
  expect(cards[0]?.messages[0]?.id).toBe("a5");
});

test("a later run presenting the same file keeps its own card", () => {
  const groups = getMessageGroups([
    human("h1", "first"),
    ai("a1", "", { presentFiles: [FILE], runId: "run-1" }),
    tool("t1", "a1-present"),
    ai("a2", "", { presentFiles: [FILE], runId: "run-2" }),
    tool("t2", "a2-present"),
  ]);

  const cards = groups.filter(
    (group) => group.type === "assistant:present-files",
  );
  expect(cards.map((group) => group.messages[0]?.id)).toEqual(["a1", "a2"]);
});

test("two different deliverables from one run keep two cards", () => {
  const other = "/mnt/user-data/outputs/plan.md";
  const groups = getMessageGroups([
    human("h1", "go"),
    ai("a1", "", { presentFiles: [FILE], runId: "run-1" }),
    tool("t1", "a1-present"),
    ai("a2", "", { presentFiles: [other], runId: "run-1" }),
    tool("t2", "a2-present"),
  ]);

  const cards = groups.filter(
    (group) => group.type === "assistant:present-files",
  );
  expect(cards.map((group) => group.messages[0]?.id)).toEqual(["a1", "a2"]);
});

test("re-presenting the same file in a later turn still shows a card", () => {
  const groups = getMessageGroups([
    human("h1", "first"),
    ai("a1", "", { presentFiles: [FILE], runId: "run-1" }),
    tool("t1", "a1-present"),
    human("h2", "second"),
    ai("a2", "", { presentFiles: [FILE], runId: "run-2" }),
    tool("t2", "a2-present"),
  ]);

  const cards = groups.filter(
    (group) => group.type === "assistant:present-files",
  );
  expect(cards).toHaveLength(2);
});
