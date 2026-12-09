import type { Message } from "@langchain/langgraph-sdk";
import { expect, test } from "@rstest/core";

import { getMessageGroups, type MessageGroup } from "@/core/messages/utils";

function ai(
  id: string,
  content: string,
  options: {
    presentFiles?: string[];
    otherTool?: string;
    task?: boolean;
    runId?: string;
  } = {},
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
  if (options.task) {
    toolCalls.push({
      id: `${id}-task`,
      name: "task",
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
    content: "OK",
    tool_call_id: toolCallId,
  } as Message;
}

const FILE = "/mnt/user-data/outputs/PRD_LearnLifeGame.md";

function textsInGroups(groups: MessageGroup[]): string[] {
  return groups.flatMap((group) =>
    group.messages
      .map((message) =>
        typeof message.content === "string" ? message.content : "",
      )
      .filter((content) => content.length > 0),
  );
}

test("the same paragraph repeated by the agent loop renders once, at its last position", () => {
  // Mirrors a real turn: the model wrote the same 633-character paragraph three
  // times because each `present_files` call pushed the loop back to the model.
  const paragraph = "收到。这是将学习转化为沉浸式知识体验的关键一步。";
  const groups = getMessageGroups([
    human("h1", "选择去图书馆看书，需要给出两个知识"),
    ai("a1", "收到。我来设计学习模块。", { otherTool: "write_file" }),
    tool("t1", "a1-other"),
    ai("a2", paragraph, { presentFiles: [FILE] }),
    tool("t2", "a2-present"),
    ai("a3", paragraph, { presentFiles: [FILE] }),
    tool("t3", "a3-present"),
    ai("a4", paragraph, { presentFiles: [FILE] }),
    tool("t4", "a4-present"),
    ai("a5", "以下是本次设计的最终总结。"),
  ]);

  expect(textsInGroups(groups).filter((text) => text === paragraph)).toEqual([
    paragraph,
  ]);
  // The kept copy is the turn's last one, so the turn's tail is untouched.
  const bubble = groups.find(
    (group) => group.messages[0]?.content === paragraph,
  );
  expect(bubble?.messages[0]?.id).toBe("a4");
  // The deliverable card still closes the turn.
  expect(groups.at(-1)?.type).toBe("assistant:present-files");
});

test("the same paragraph in a later turn still renders in both turns", () => {
  const paragraph = "已完成，文件保存在 outputs/PRD.md。";
  const groups = getMessageGroups([
    human("h1", "first"),
    ai("a1", paragraph),
    human("h2", "second"),
    ai("a2", paragraph),
  ]);

  expect(
    textsInGroups(groups).filter((text) => text === paragraph),
  ).toHaveLength(2);
  expect(groups.map((group) => group.type)).toEqual([
    "human",
    "assistant",
    "human",
    "assistant",
  ]);
});

test("a repeated step keeps its tool call but drops the duplicated text", () => {
  const paragraph = "收到。为了填补原型与设计之间的鸿沟，我整理了 PRD。";
  const groups = getMessageGroups([
    human("h1", "完成产品设计吧"),
    ai("a1", paragraph, { otherTool: "write_file" }),
    tool("t1", "a1-other"),
    ai("a2", paragraph, { otherTool: "write_file" }),
  ]);

  const processing = groups.find(
    (group) => group.type === "assistant:processing",
  );
  const byId = new Map(
    processing?.messages.map((message) => [message.id, message]),
  );
  expect(byId.get("a1")?.content).toBe("");
  expect(byId.get("a2")?.content).toBe(paragraph);
  // The activity of the deduplicated step is still visible.
  const first = byId.get("a1");
  expect(first?.type === "ai" ? first.tool_calls?.[0]?.name : undefined).toBe(
    "write_file",
  );
});

test("a repeated answer that still streams stays in the steps panel once", () => {
  const paragraph = "收到。这是一个非常关键的结局设计。";
  const groups = getMessageGroups(
    [human("h1", "结局设计"), ai("a1", paragraph), ai("a2", paragraph)],
    { isCurrentTurnLoading: true },
  );

  expect(textsInGroups(groups).filter((text) => text === paragraph)).toEqual([
    paragraph,
  ]);
  expect(groups.filter((group) => group.type === "assistant")).toHaveLength(0);
});

test("a subagent message neither repeats nor supersedes a paragraph", () => {
  // Subagent groups render their tasks rather than their own text, so such a
  // message must never become the position that "keeps" a duplicated paragraph.
  const paragraph = "我来并行处理这两件事。";
  const groups = getMessageGroups([
    human("h1", "go"),
    ai("a1", paragraph),
    ai("a2", paragraph, { task: true }),
  ]);

  expect(
    textsInGroups(groups).filter((text) => text === paragraph),
  ).toHaveLength(2);
  expect(groups.map((group) => group.type)).toEqual([
    "human",
    "assistant",
    "assistant:subagent",
  ]);
});

test("reasoning of a deduplicated bubble stays visible as a step", () => {
  const paragraph = "已完成设计。";
  const withReasoning = (id: string): Message =>
    ({
      ...(ai(id, paragraph) as object),
      additional_kwargs: { reasoning_content: "让我先梳理需求。" },
    }) as unknown as Message;

  const groups = getMessageGroups([
    human("h1", "go"),
    withReasoning("a1"),
    withReasoning("a2"),
  ]);

  const processing = groups.find(
    (group) => group.type === "assistant:processing",
  );
  expect(processing?.messages.map((message) => message.id)).toEqual(["a1"]);
  expect(processing?.messages[0]?.content).toBe("");
  expect(groups.at(-1)?.messages[0]?.id).toBe("a2");
});
