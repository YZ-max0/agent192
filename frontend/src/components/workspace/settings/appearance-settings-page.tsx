"use client";

import {
  MonitorSmartphoneIcon,
  MoonIcon,
  PaletteIcon,
  SparklesIcon,
  SunIcon,
} from "lucide-react";
import { useTheme } from "next-themes";
import { useMemo, type ComponentType, type SVGProps } from "react";

import { useSkin } from "@/components/skin-provider";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { enUS, isLocale, zhCN, type Locale } from "@/core/i18n";
import { useI18n } from "@/core/i18n/hooks";
import { type SkinId } from "@/lib/skin";
import { cn } from "@/lib/utils";

import { SettingsSection } from "./settings-section";

const languageOptions: { value: Locale; label: string }[] = [
  { value: "en-US", label: enUS.locale.localName },
  { value: "zh-CN", label: zhCN.locale.localName },
];

/**
 * 预览缩略图用固定色值，而不是读当前令牌：
 * 否则选中的皮肤会把未选中的卡片也一起染色，用户看不出差别。
 * 数值与 styles/globals.css「皮肤层」保持一致。
 */
const SKIN_SWATCHES: Record<
  SkinId,
  {
    shell: string;
    rail: string;
    card: string;
    line: string;
    accent: string;
    ink: string;
  }
> = {
  default: {
    shell: "#f2f1ee",
    rail: "#e6e5e1",
    card: "#ffffff",
    line: "#d9d8d3",
    accent: "#171717",
    ink: "#b3b2ad",
  },
  qitian: {
    shell: "#05070c",
    rail: "#04060a",
    card: "#0a0d15",
    line: "#1b2130",
    accent: "#e01b33",
    ink: "#39404f",
  },
};

export function AppearanceSettingsPage() {
  const { t, locale, changeLocale } = useI18n();
  const { theme, setTheme, systemTheme } = useTheme();
  const { skin, setSkin } = useSkin();
  const currentTheme = (theme ?? "system") as "system" | "light" | "dark";

  const themeOptions = useMemo(
    () => [
      {
        id: "system",
        label: t.settings.appearance.system,
        description: t.settings.appearance.systemDescription,
        icon: MonitorSmartphoneIcon,
      },
      {
        id: "light",
        label: t.settings.appearance.light,
        description: t.settings.appearance.lightDescription,
        icon: SunIcon,
      },
      {
        id: "dark",
        label: t.settings.appearance.dark,
        description: t.settings.appearance.darkDescription,
        icon: MoonIcon,
      },
    ],
    [
      t.settings.appearance.dark,
      t.settings.appearance.darkDescription,
      t.settings.appearance.light,
      t.settings.appearance.lightDescription,
      t.settings.appearance.system,
      t.settings.appearance.systemDescription,
    ],
  );

  const skinOptions = useMemo(
    () => [
      {
        id: "default" as SkinId,
        label: t.settings.appearance.skinDefault,
        description: t.settings.appearance.skinDefaultDescription,
        icon: PaletteIcon,
      },
      {
        id: "qitian" as SkinId,
        label: t.settings.appearance.skinQitian,
        description: t.settings.appearance.skinQitianDescription,
        icon: SparklesIcon,
      },
    ],
    [
      t.settings.appearance.skinDefault,
      t.settings.appearance.skinDefaultDescription,
      t.settings.appearance.skinQitian,
      t.settings.appearance.skinQitianDescription,
    ],
  );

  return (
    <div className="space-y-8">
      <SettingsSection
        title={t.settings.appearance.themeTitle}
        description={t.settings.appearance.themeDescription}
      >
        <div className="grid gap-3 lg:grid-cols-3">
          {themeOptions.map((option) => (
            <ThemePreviewCard
              key={option.id}
              icon={option.icon}
              label={option.label}
              description={option.description}
              active={currentTheme === option.id}
              mode={option.id as "system" | "light" | "dark"}
              systemTheme={systemTheme}
              onSelect={(value) => setTheme(value)}
            />
          ))}
        </div>
      </SettingsSection>

      <SettingsSection
        title={t.settings.appearance.skinTitle}
        description={t.settings.appearance.skinDescription}
      >
        <div className="grid gap-3 lg:grid-cols-2">
          {skinOptions.map((option) => (
            <SkinPreviewCard
              key={option.id}
              icon={option.icon}
              label={option.label}
              description={option.description}
              active={skin === option.id}
              skin={option.id}
              onSelect={setSkin}
            />
          ))}
        </div>
      </SettingsSection>

      <Separator />

      <SettingsSection
        title={t.settings.appearance.languageTitle}
        description={t.settings.appearance.languageDescription}
      >
        <Select
          value={locale}
          onValueChange={(value) => {
            if (isLocale(value)) {
              changeLocale(value);
            }
          }}
        >
          <SelectTrigger className="w-[220px]">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {languageOptions.map((item) => (
              <SelectItem key={item.value} value={item.value}>
                {item.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </SettingsSection>
    </div>
  );
}

function ThemePreviewCard({
  icon: Icon,
  label,
  description,
  active,
  mode,
  systemTheme,
  onSelect,
}: {
  icon: ComponentType<SVGProps<SVGSVGElement>>;
  label: string;
  description: string;
  active: boolean;
  mode: "system" | "light" | "dark";
  systemTheme?: string;
  onSelect: (mode: "system" | "light" | "dark") => void;
}) {
  const previewMode =
    mode === "system" ? (systemTheme === "dark" ? "dark" : "light") : mode;
  return (
    <button
      type="button"
      onClick={() => onSelect(mode)}
      className={cn(
        "group flex h-full flex-col gap-3 rounded-lg border p-4 text-left transition-all",
        active
          ? "border-primary ring-primary/30 shadow-sm ring-2"
          : "hover:border-border hover:shadow-sm",
      )}
    >
      <div className="flex items-start gap-3">
        <div className="bg-muted rounded-md p-2">
          <Icon className="size-4" />
        </div>
        <div className="space-y-1">
          <div className="text-sm leading-none font-semibold">{label}</div>
          <p className="text-muted-foreground text-xs leading-snug">
            {description}
          </p>
        </div>
      </div>
      <div
        className={cn(
          "relative overflow-hidden rounded-md border text-xs transition-colors",
          previewMode === "dark"
            ? "border-neutral-800 bg-neutral-900 text-neutral-200"
            : "border-slate-200 bg-white text-slate-900",
        )}
      >
        <div className="border-border/50 flex items-center gap-2 border-b px-3 py-2">
          <div
            className={cn(
              "h-2 w-2 rounded-full",
              previewMode === "dark" ? "bg-emerald-400" : "bg-emerald-500",
            )}
          />
          <div className="h-2 w-10 rounded-full bg-current/20" />
          <div className="h-2 w-6 rounded-full bg-current/15" />
        </div>
        <div className="grid grid-cols-[1fr_240px] gap-3 px-3 py-3">
          <div className="space-y-2">
            <div className="h-3 w-3/4 rounded-full bg-current/15" />
            <div className="h-3 w-1/2 rounded-full bg-current/10" />
            <div className="h-[90px] rounded-md border border-current/10 bg-current/5" />
          </div>
          <div className="space-y-2">
            <div className="flex items-center gap-2">
              <div className="h-8 w-8 rounded-md bg-current/10" />
              <div className="space-y-2">
                <div className="h-2 w-14 rounded-full bg-current/15" />
                <div className="h-2 w-10 rounded-full bg-current/10" />
              </div>
            </div>
            <div className="flex flex-col gap-1 rounded-md border border-dashed border-current/15 p-2">
              <div className="h-2 w-3/5 rounded-full bg-current/15" />
              <div className="h-2 w-2/5 rounded-full bg-current/10" />
            </div>
          </div>
        </div>
      </div>
    </button>
  );
}

function SkinPreviewCard({
  icon: Icon,
  label,
  description,
  active,
  skin,
  onSelect,
}: {
  icon: ComponentType<SVGProps<SVGSVGElement>>;
  label: string;
  description: string;
  active: boolean;
  skin: SkinId;
  onSelect: (skin: SkinId) => void;
}) {
  const swatch = SKIN_SWATCHES[skin];
  return (
    <button
      type="button"
      onClick={() => onSelect(skin)}
      aria-pressed={active}
      data-testid={`skin-option-${skin}`}
      className={cn(
        "group flex h-full flex-col gap-3 rounded-lg border p-4 text-left transition-all",
        active
          ? "border-primary ring-primary/30 shadow-sm ring-2"
          : "hover:border-border hover:shadow-sm",
      )}
    >
      <div className="flex items-start gap-3">
        <div className="bg-muted rounded-md p-2">
          <Icon className="size-4" />
        </div>
        <div className="space-y-1">
          <div className="text-sm leading-none font-semibold">{label}</div>
          <p className="text-muted-foreground text-xs leading-snug">
            {description}
          </p>
        </div>
      </div>
      <div
        className="overflow-hidden rounded-md border"
        style={{ borderColor: swatch.line, backgroundColor: swatch.shell }}
      >
        <div
          className="flex items-center gap-2 border-b px-3 py-2"
          style={{ borderColor: swatch.line }}
        >
          <span
            className="h-2 w-2 rounded-full"
            style={{ backgroundColor: swatch.accent }}
          />
          <span
            className="h-2 w-10 rounded-full"
            style={{ backgroundColor: swatch.ink }}
          />
          <span
            className="h-2 w-6 rounded-full"
            style={{ backgroundColor: swatch.ink, opacity: 0.55 }}
          />
        </div>
        <div className="flex gap-2 p-3">
          <div
            className="flex w-[42%] flex-col gap-1.5 rounded-md p-2"
            style={{ backgroundColor: swatch.rail }}
          >
            <span
              className="h-2 w-4/5 rounded-full"
              style={{ backgroundColor: swatch.accent, opacity: 0.9 }}
            />
            <span
              className="h-2 w-3/5 rounded-full"
              style={{ backgroundColor: swatch.ink }}
            />
            <span
              className="h-2 w-2/3 rounded-full"
              style={{ backgroundColor: swatch.ink, opacity: 0.6 }}
            />
          </div>
          <div
            className="flex flex-1 flex-col gap-1.5 rounded-md border p-2"
            style={{ backgroundColor: swatch.card, borderColor: swatch.line }}
          >
            <span
              className="h-2 w-2/3 rounded-full"
              style={{ backgroundColor: swatch.ink }}
            />
            <span
              className="h-[38px] rounded border"
              style={{ borderColor: swatch.line }}
            />
            <span
              className="h-2 w-1/2 rounded-full"
              style={{ backgroundColor: swatch.ink, opacity: 0.6 }}
            />
          </div>
        </div>
      </div>
    </button>
  );
}
