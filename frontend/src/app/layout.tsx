import "@/styles/globals.css";

import { type Metadata } from "next";
import localFont from "next/font/local";

import { SkinProvider } from "@/components/skin-provider";
import { ThemeProvider } from "@/components/theme-provider";
import { ArtifactDraftsProvider } from "@/core/artifacts/draft-context";
import { DEFAULT_LOCALE } from "@/core/i18n/locale";
import { SKIN_INIT_SCRIPT } from "@/lib/skin";

const newsreader = localFont({
  src: [
    {
      path: "./fonts/newsreader-latin.woff2",
      weight: "400 600",
      style: "normal",
    },
    {
      path: "./fonts/newsreader-italic-latin.woff2",
      weight: "400 600",
      style: "italic",
    },
  ],
  variable: "--font-landing-serif",
  display: "swap",
  preload: false,
});

const dmSans = localFont({
  src: "./fonts/dm-sans-latin.woff2",
  weight: "400 700",
  style: "normal",
  variable: "--font-landing-sans",
  display: "swap",
  preload: false,
});

const jetbrainsMono = localFont({
  src: "./fonts/jetbrains-mono-latin.woff2",
  weight: "400 600",
  style: "normal",
  variable: "--font-mono",
  fallback: [
    "ui-monospace",
    "SFMono-Regular",
    "Menlo",
    "Monaco",
    "Consolas",
    "Liberation Mono",
    "Courier New",
    "monospace",
  ],
  adjustFontFallback: false,
  display: "swap",
  preload: false,
});

export const metadata: Metadata = {
  title: "磅旗科技",
  description: "磅旗科技企业级超级智能体平台。",
  icons: {
    // ?v=2 用于破除浏览器对 favicon 的顽固缓存：后续更换图标时把版本号 +1，
    // 客户端即会立即拉取新图标，无需用户手动清缓存。
    icon: [{ url: "/favicon.ico?v=2", type: "image/x-icon" }],
    apple: [
      { url: "/apple-touch-icon.png", sizes: "180x180", type: "image/png" },
    ],
  },
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html
      lang={DEFAULT_LOCALE}
      className={`${newsreader.variable} ${dmSans.variable} ${jetbrainsMono.variable}`}
      suppressContentEditableWarning
      suppressHydrationWarning
    >
      <head>
        {/*
          皮肤首屏脚本：在首次绘制前把 data-skin 写到 <html>，
          否则选过皮肤的深色用户会先看到一帧默认灰蓝配色（FOUC）。
          与 theme-provider 的注入脚本同层，互不干扰。
        */}
        <script
          suppressHydrationWarning
          dangerouslySetInnerHTML={{ __html: SKIN_INIT_SCRIPT }}
        />
      </head>
      <body>
        <ThemeProvider attribute="class" enableSystem disableTransitionOnChange>
          <SkinProvider>
            <ArtifactDraftsProvider>{children}</ArtifactDraftsProvider>
          </SkinProvider>
        </ThemeProvider>
      </body>
    </html>
  );
}
