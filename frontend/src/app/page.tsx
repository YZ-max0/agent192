import { redirect } from "next/navigation";

/**
 * 二开改造：站点根路径不再展示上游的营销落地页，统一进入登录页。
 *
 * 登录态闭环由 (auth)/layout.tsx 的守卫负责：
 *   /  --307-->  /login
 *   /login --(已登录)--> /workspace
 *                    --(未登录)--> 渲染登录表单
 *
 * 上游 landing 组件（components/landing/*）保留未删除，便于需要时回退。
 */
export default function RootPage() {
  redirect("/login");
}
