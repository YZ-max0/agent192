/**
 * 皮肤（Skin）维度。
 *
 * 刻意与主题（light / dark / system）正交：
 *   - 主题由 next-themes 控制，作用在 <html class="...">
 *   - 皮肤由本模块控制，作用在 <html data-skin="...">
 *
 * 两者组合出「经典浅色 / 经典深色 / 齐天浅色 / 齐天深色」四种结果。
 * 皮肤只覆盖 CSS 设计令牌（见 styles/globals.css 的「皮肤层」注释），
 * 不参与任何组件逻辑，因此切换皮肤不会影响功能。
 */

export const SKIN_STORAGE_KEY = "deerflow.skin";

export const SKIN_IDS = ["default", "qitian"] as const;

export type SkinId = (typeof SKIN_IDS)[number];

export const DEFAULT_SKIN: SkinId = "default";

export function isSkinId(value: unknown): value is SkinId {
  return (
    typeof value === "string" && (SKIN_IDS as readonly string[]).includes(value)
  );
}

/**
 * 把皮肤写到 <html> 上。`default` 表示移除属性，回落到 :root / .dark 原生令牌。
 */
export function applySkin(skin: SkinId): void {
  if (typeof document === "undefined") {
    return;
  }
  const root = document.documentElement;
  if (skin === DEFAULT_SKIN) {
    delete root.dataset.skin;
  } else {
    root.dataset.skin = skin;
  }
}

export function readStoredSkin(): SkinId {
  if (typeof window === "undefined") {
    return DEFAULT_SKIN;
  }
  try {
    const raw = window.localStorage.getItem(SKIN_STORAGE_KEY);
    return isSkinId(raw) ? raw : DEFAULT_SKIN;
  } catch {
    return DEFAULT_SKIN;
  }
}

export function writeStoredSkin(skin: SkinId): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    window.localStorage.setItem(SKIN_STORAGE_KEY, skin);
  } catch {
    // 隐私模式 / 存储被禁用时静默降级：本次会话仍然生效，只是不记忆。
  }
}

/**
 * 首屏内联脚本。必须在 hydration 之前执行，否则会先闪一帧默认配色。
 * 用字符串常量而不是组件，方便直接塞进 <head>。
 */
export const SKIN_INIT_SCRIPT = `(function(){try{var k=localStorage.getItem(${JSON.stringify(
  SKIN_STORAGE_KEY,
)});if(k&&k!==${JSON.stringify(DEFAULT_SKIN)}&&${JSON.stringify(
  SKIN_IDS,
)}.indexOf(k)>-1){document.documentElement.dataset.skin=k}}catch(e){}})();`;
