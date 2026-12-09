/**
 * OpenAI-protocol equivalent of the host plugin's interrupted-tool repair.
 *
 * The plugin repairs pi-ai `replayState` metadata, a concept that does not
 * exist on the wire. What the upstream vendor actually validates is the pairing
 * between `assistant.tool_calls` and `role: "tool"` replies, so this module
 * repairs exactly that: orphan tool replies, unanswered tool calls (a tool that
 * was interrupted or cancelled never produced its reply) and empty assistant
 * messages left behind by the cleanup.
 */
export function repairToolHistory(messages) {
  if (!Array.isArray(messages)) return { messages, changes: { toolCalls: 0, toolMessages: 0, messages: 0 } };

  const declared = new Set();
  for (const message of messages) {
    if (message?.role !== "assistant" || !Array.isArray(message.tool_calls)) continue;
    for (const call of message.tool_calls) if (typeof call?.id === "string") declared.add(call.id);
  }
  const answered = new Set();
  for (const message of messages) {
    if (message?.role === "tool" && typeof message.tool_call_id === "string") answered.add(message.tool_call_id);
  }

  const changes = { toolCalls: 0, toolMessages: 0, messages: 0 };
  const repaired = [];
  for (const message of messages) {
    if (message?.role === "tool") {
      if (typeof message.tool_call_id !== "string" || !declared.has(message.tool_call_id)) {
        changes.toolMessages += 1;
        continue;
      }
      repaired.push(message);
      continue;
    }

    if (message?.role === "assistant" && Array.isArray(message.tool_calls)) {
      const kept = message.tool_calls.filter((call) => typeof call?.id === "string" && answered.has(call.id));
      if (kept.length !== message.tool_calls.length) {
        changes.toolCalls += message.tool_calls.length - kept.length;
        const content = message.content;
        const emptyContent = content === undefined
          || content === null
          || (typeof content === "string" && content.trim() === "")
          || (Array.isArray(content) && content.every((part) => typeof part?.text === "string" && part.text.trim() === ""));
        if (kept.length === 0 && emptyContent) {
          changes.messages += 1;
          continue;
        }
        repaired.push({ ...message, tool_calls: kept });
        continue;
      }
    }

    repaired.push(message);
  }

  const touched = changes.toolCalls + changes.toolMessages + changes.messages > 0;
  return { messages: touched ? repaired : messages, changes };
}
