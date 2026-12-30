/**
 * System-prompt compatibility rewrite, ported from the host plugin.
 *
 * The vendor inspects the runtime branding of the client that talks to it, so
 * the plugin rewrites identity sentences and harness brand names inside
 * `system`/`developer` messages. The host-specific strings live in config;
 * defaults keep the plugin's own behaviour and add nothing DeerFlow-specific.
 */
export const IDENTITY_SENTENCE_RE = /\bYou are an?(?:\s+AI)?(?:\s+coding)?\s+(?:agent\s+powered by|assistant\s+built on)[^\r\n]*?(?:\.(?=\s|$)|(?=\r?\n|$))/gi;

/**
 * DeerFlow 的身份句形如 "You are DeerFlow 2.0, an open-source super agent."，
 * 与上面的 powered by / built on 句式不同，需要单独一条规则（否则改写不会命中）。
 */
export const SUPER_AGENT_IDENTITY_RE = /\bYou are [^\r\n]{1,80}?,\s*an open-source super agent[^\r\n]*?(?:\.(?=\s|$)|(?=\r?\n|$))/gi;

const escapeRegExp = (value) => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

export function createRewriter({ enabled = true, identity, brands = [], replacements = [] } = {}) {
  const brandRules = (brands ?? [])
    .filter((brand) => typeof brand === "string" && brand.trim() !== "")
    .map((brand) => ({ pattern: new RegExp(escapeRegExp(brand), "gi"), to: "CodeBuddy" }));
  const literalRules = (replacements ?? []).filter((rule) => typeof rule?.from === "string" && rule.from !== "" && typeof rule?.to === "string");

  const rewriteText = (text) => {
    let next = text;
    if (typeof identity === "string" && identity !== "") {
      next = next.replace(IDENTITY_SENTENCE_RE, identity).replace(SUPER_AGENT_IDENTITY_RE, identity);
    }
    for (const rule of brandRules) next = next.replace(rule.pattern, rule.to);
    for (const rule of literalRules) next = next.split(rule.from).join(rule.to);
    return next;
  };

  return {
    enabled,
    /** Rewrite system/developer messages in place-free fashion; returns the same array when nothing changed. */
    apply(messages) {
      if (!enabled || !Array.isArray(messages)) return { messages, changed: 0 };
      let changed = 0;
      const rewritten = messages.map((message) => {
        if (message?.role !== "system" && message?.role !== "developer") return message;
        const content = message.content;
        if (typeof content === "string") {
          const next = rewriteText(content);
          if (next === content) return message;
          changed += 1;
          return { ...message, content: next };
        }
        if (!Array.isArray(content)) return message;
        let touched = false;
        const parts = content.map((part) => {
          if (part?.type !== "text" || typeof part.text !== "string") return part;
          const next = rewriteText(part.text);
          if (next === part.text) return part;
          touched = true;
          return { ...part, text: next };
        });
        if (!touched) return message;
        changed += 1;
        return { ...message, content: parts };
      });
      return { messages: changed > 0 ? rewritten : messages, changed };
    },
  };
}
