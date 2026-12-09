"use client";

import { LogOutIcon, SettingsIcon, type LucideIcon } from "lucide-react";
import { useEffect, useState } from "react";

import {
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
} from "@/components/ui/sidebar";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";

import { useSettingsDialog } from "./settings";
import { useWorkspaceSidebarExpanded } from "./workspace-sidebar-frame";

function NavMenuButtonContent({
  isSidebarOpen,
  icon: Icon,
  label,
}: {
  isSidebarOpen: boolean;
  icon: LucideIcon;
  label: string;
}) {
  return isSidebarOpen ? (
    <div className="text-muted-foreground flex w-full items-center gap-2 text-left text-sm">
      <Icon className="size-4" />
      <span>{label}</span>
    </div>
  ) : (
    <div className="flex size-full items-center justify-center">
      <Icon className="text-muted-foreground size-4" />
    </div>
  );
}

export function WorkspaceNavMenu() {
  const { openSettings } = useSettingsDialog();
  const { logout } = useAuth();
  const [mounted, setMounted] = useState(false);
  const isSidebarOpen = useWorkspaceSidebarExpanded();
  const { t } = useI18n();

  useEffect(() => {
    setMounted(true);
  }, []);

  return (
    <SidebarMenu className="w-full">
      <SidebarMenuItem>
        <SidebarMenuButton
          size="lg"
          disabled={!mounted}
          tooltip={t.workspace.settingsAndMore}
          onClick={() => {
            openSettings("appearance");
          }}
          className={mounted ? "cursor-pointer" : "pointer-events-none"}
        >
          <NavMenuButtonContent
            isSidebarOpen={isSidebarOpen}
            icon={SettingsIcon}
            label={t.workspace.settingsAndMore}
          />
        </SidebarMenuButton>
      </SidebarMenuItem>
      <SidebarMenuItem>
        <SidebarMenuButton
          size="lg"
          disabled={!mounted}
          tooltip={t.workspace.logout}
          onClick={() => {
            void logout();
          }}
          className={mounted ? "cursor-pointer" : "pointer-events-none"}
        >
          <NavMenuButtonContent
            isSidebarOpen={isSidebarOpen}
            icon={LogOutIcon}
            label={t.workspace.logout}
          />
        </SidebarMenuButton>
      </SidebarMenuItem>
    </SidebarMenu>
  );
}
