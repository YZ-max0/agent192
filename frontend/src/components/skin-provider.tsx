"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";

import {
  applySkin,
  DEFAULT_SKIN,
  readStoredSkin,
  SKIN_STORAGE_KEY,
  type SkinId,
  writeStoredSkin,
} from "@/lib/skin";

type SkinContextValue = {
  skin: SkinId;
  setSkin: (skin: SkinId) => void;
  /** SSR / 首次 hydration 期间为 false，用于避免在读到 localStorage 前闪烁选中态。 */
  resolved: boolean;
};

const SkinContext = createContext<SkinContextValue>({
  skin: DEFAULT_SKIN,
  // Provider 之外调用时静默忽略：设置页可能被单独渲染（单测 / 预览），
  // 抛错造成的破坏比「写入无效但无副作用」更大。
  setSkin: (next: SkinId) => {
    void next;
  },
  resolved: false,
});

export function SkinProvider({ children }: { children: React.ReactNode }) {
  const [skin, setSkinState] = useState<SkinId>(DEFAULT_SKIN);
  const [resolved, setResolved] = useState(false);

  // 挂载后与「首屏脚本已写入的 data-skin」对齐，保证 UI 状态和实际渲染一致。
  useEffect(() => {
    const stored = readStoredSkin();
    setSkinState(stored);
    applySkin(stored);
    setResolved(true);
  }, []);

  // 跨标签页同步。
  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key !== SKIN_STORAGE_KEY) {
        return;
      }
      const next: SkinId =
        event.newValue === null
          ? DEFAULT_SKIN
          : readStoredSkin();
      setSkinState(next);
      applySkin(next);
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const setSkin = useCallback((next: SkinId) => {
    setSkinState(next);
    applySkin(next);
    writeStoredSkin(next);
  }, []);

  const value = useMemo(
    () => ({ skin, setSkin, resolved }),
    [resolved, setSkin, skin],
  );

  return <SkinContext.Provider value={value}>{children}</SkinContext.Provider>;
}

export function useSkin(): SkinContextValue {
  return useContext(SkinContext);
}
