"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  DashboardIcon,
  ConversationsIcon,
  LeadsIcon,
  AppointmentsIcon,
  KnowledgeIcon,
  AgentsIcon,
  AnalyticsIcon,
  SettingsIcon,
  MicIcon,
  CloseIcon,
  ChevronDownIcon,
} from "@/components/ui/icons";
import { cn } from "@/lib/utils";
import { apiClient } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { useBusiness } from "@/lib/business/BusinessContext";

interface SidebarProps {
  isOpen: boolean;
  onClose: () => void;
  activeItem?: string;
  onSelectItem?: (item: string) => void;
}

export interface SidebarNavItem {
  id: string;
  label: string;
  href?: string;
  icon: React.ComponentType<{ className?: string }>;
}

export const navItems: SidebarNavItem[] = [
  { id: "dashboard", label: "Dashboard", href: "/", icon: DashboardIcon },
  { id: "conversations", label: "Conversations", href: "/conversations", icon: ConversationsIcon },
  { id: "leads", label: "Leads", href: "/leads", icon: LeadsIcon },
  { id: "appointments", label: "Appointments", href: "/appointments", icon: AppointmentsIcon },
  { id: "knowledge", label: "Knowledge Base", href: "/knowledge", icon: KnowledgeIcon },
  { id: "agents", label: "AI Agents", href: "/agents", icon: AgentsIcon },
  { id: "voice", label: "Voice Simulator", href: "/voice", icon: MicIcon },
  { id: "analytics", label: "Analytics", href: "/analytics", icon: AnalyticsIcon },
  { id: "settings", label: "Settings", href: "/settings", icon: SettingsIcon },
];

export interface SidebarNavProps {
  activeItem?: string;
  pathname?: string | null;
  onSelectItem?: (item: string) => void;
  onClose?: () => void;
}

export function resolveSidebarActiveItem(
  activeItem: string | undefined,
  pathname: string | null | undefined
): string {
  if (pathname) {
    if (pathname === "/conversations" || pathname.startsWith("/conversations/")) return "conversations";
    if (pathname === "/leads" || pathname.startsWith("/leads/")) return "leads";
    if (pathname === "/appointments" || pathname.startsWith("/appointments/")) return "appointments";
    if (pathname === "/knowledge" || pathname.startsWith("/knowledge/")) return "knowledge";
    if (pathname === "/agents" || pathname.startsWith("/agents/")) return "agents";
    if (pathname === "/voice" || pathname.startsWith("/voice/")) return "voice";
    if (pathname === "/analytics" || pathname.startsWith("/analytics/")) return "analytics";
    if (pathname === "/settings" || pathname.startsWith("/settings/")) return "settings";
    if (pathname === "/") return "dashboard";
  }
  return activeItem || "dashboard";
}

export function SidebarNav({
  activeItem,
  pathname,
  onSelectItem,
  onClose,
}: SidebarNavProps) {
  const effectiveActive = resolveSidebarActiveItem(activeItem, pathname);

  return (
    <nav className="flex-1 px-3 py-2 space-y-1 overflow-y-auto" aria-label="Dashboard navigation">
      <div className="px-3 py-1.5 text-[11px] font-semibold uppercase tracking-wider text-muted-text">
        Navigation
      </div>
      {navItems.map((item) => {
        const Icon = item.icon;
        const isActive = effectiveActive === item.id;
        const itemClasses = cn(
          "w-full flex items-center gap-3 px-3 py-2 rounded-lg text-xs font-medium transition duration-150 group text-left focus:outline-none focus:ring-2 focus:ring-cherry/30",
          isActive
            ? "bg-cherry-light text-cherry font-medium border border-cherry/30 shadow-xs"
            : "text-secondary-text hover:text-main-text hover:bg-cherry-soft"
        );
        const content = (
          <>
            <Icon
              className={cn(
                "w-4 h-4 transition-colors",
                isActive
                  ? "text-cherry"
                  : "text-muted-text group-hover:text-secondary-text"
              )}
            />
            <span className="flex-1 truncate">{item.label}</span>
            {item.id === "dashboard" && (
              <span className="w-1.5 h-1.5 rounded-full bg-cherry" />
            )}
          </>
        );

        if (item.href) {
          return (
            <Link
              key={item.id}
              id={`nav-${item.id}`}
              href={item.href}
              aria-current={isActive ? "page" : undefined}
              onClick={() => {
                onSelectItem?.(item.id);
                onClose?.();
              }}
              className={itemClasses}
            >
              {content}
            </Link>
          );
        }

        return (
          <button
            key={item.id}
            id={`nav-${item.id}`}
            type="button"
            aria-current={isActive ? "page" : undefined}
            onClick={() => {
              onSelectItem?.(item.id);
              onClose?.();
            }}
            className={itemClasses}
          >
            {content}
          </button>
        );
      })}
    </nav>
  );
}

export function Sidebar({
  isOpen,
  onClose,
  activeItem = "dashboard",
  onSelectItem,
}: SidebarProps) {
  const router = useRouter();
  const pathname = usePathname();
  const { user, logout } = useAuth();
  const { currentBusiness, isLoadingBusiness, businessError } = useBusiness();
  const [systemOnline, setSystemOnline] = useState<boolean | null>(null);

  useEffect(() => {
    // Non-intrusive background check for operational status using centralized API client
    const checkSystem = async () => {
      const isOnline = await apiClient.checkOperationalStatus();
      setSystemOnline(isOnline);
    };
    checkSystem();
  }, []);

  const handleLogout = async () => {
    await logout();
    router.replace("/login");
  };

  const userInitial = user?.full_name
    ? user.full_name[0].toUpperCase()
    : user?.email
    ? user.email[0].toUpperCase()
    : "A";
  const userDisplayName = user?.full_name || user?.email || "User Account";
  const userRoleText = user?.email || "Owner Account";

  return (
    <>
      {/* Mobile Backdrop */}
      {isOpen && (
        <div
          className="fixed inset-0 z-40 bg-main-text/30 backdrop-blur-sm lg:hidden transition-opacity"
          onClick={onClose}
        />
      )}

      {/* Sidebar Container */}
      <aside
        className={cn(
          "fixed top-0 bottom-0 left-0 z-50 w-64 bg-sidebar-bg border-r border-border-main flex flex-col transition-transform duration-200 ease-in-out lg:translate-x-0 lg:static backdrop-blur-md",
          isOpen ? "translate-x-0" : "-translate-x-full"
        )}
      >
        {/* Brand Header */}
        <div className="h-16 px-5 border-b border-border-main flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="w-8 h-8 rounded-lg bg-cherry flex items-center justify-center font-bold text-white shadow-xs shadow-cherry/20">
              A
            </div>
            <div className="flex flex-col">
              <span className="font-semibold text-sm tracking-tight text-main-text leading-none">
                AgentDesk
              </span>
              <span className="text-[10px] text-secondary-text font-medium tracking-wide mt-1">
                AI Business Platform
              </span>
            </div>
          </div>

          <button
            onClick={onClose}
            className="lg:hidden p-1.5 rounded-lg text-secondary-text hover:text-main-text hover:bg-cherry-soft transition"
            aria-label="Close menu"
          >
            <CloseIcon className="w-5 h-5" />
          </button>
        </div>

        {/* Business Workspace Switcher */}
        <div className="p-3">
          {isLoadingBusiness ? (
            <div className="w-full flex items-center gap-2.5 px-3 py-2 rounded-lg bg-white border border-border-main shadow-xs animate-pulse">
              <div className="w-6 h-6 rounded bg-cherry-light/50 shrink-0" />
              <div className="flex-1 min-w-0 space-y-1">
                <div className="w-20 h-3 bg-warm-ivory border border-border-soft rounded" />
                <div className="w-14 h-2.5 bg-warm-ivory border border-border-soft rounded" />
              </div>
            </div>
          ) : businessError ? (
            <div className="w-full flex items-center gap-2.5 px-3 py-2 rounded-lg bg-status-error/5 border border-status-error/20 text-left shadow-xs">
              <div className="w-6 h-6 rounded bg-status-error/10 text-status-error border border-status-error/20 text-xs font-semibold flex items-center justify-center shrink-0">
                !
              </div>
              <div className="min-w-0 flex-1">
                <p className="text-xs font-medium text-main-text truncate leading-none">
                  Workspace Error
                </p>
                <p className="text-[10px] text-secondary-text mt-0.5 truncate">
                  Unable to load workspace
                </p>
              </div>
            </div>
          ) : currentBusiness ? (
            <button
              type="button"
              className="w-full flex items-center justify-between px-3 py-2 rounded-lg bg-white border border-border-main hover:border-cherry/40 transition text-left group shadow-xs"
            >
              <div className="flex items-center gap-2.5 overflow-hidden min-w-0 flex-1">
                <div className="w-6 h-6 rounded bg-cherry-light text-cherry border border-cherry/20 text-xs font-semibold flex items-center justify-center shrink-0">
                  {(currentBusiness.name.trim()[0] || "B").toUpperCase()}
                </div>
                <div className="truncate min-w-0 flex-1">
                  <p
                    className="text-xs font-medium text-main-text truncate leading-none"
                    title={currentBusiness.name}
                  >
                    {currentBusiness.name}
                  </p>
                  <p className="text-[10px] text-secondary-text mt-0.5 truncate capitalize">
                    {currentBusiness.role || "Member"}
                  </p>
                </div>
              </div>
              <ChevronDownIcon className="w-3.5 h-3.5 text-secondary-text group-hover:text-main-text shrink-0 ml-1.5" />
            </button>
          ) : (
            <button
              type="button"
              className="w-full flex items-center justify-between px-3 py-2 rounded-lg bg-white border border-border-main hover:border-cherry/40 transition text-left group shadow-xs"
            >
              <div className="flex items-center gap-2.5 overflow-hidden min-w-0 flex-1">
                <div className="w-6 h-6 rounded bg-cherry-soft text-cherry border border-border-soft text-xs font-semibold flex items-center justify-center shrink-0">
                  —
                </div>
                <div className="truncate min-w-0 flex-1">
                  <p className="text-xs font-medium text-main-text truncate leading-none">
                    No Workspace
                  </p>
                  <p className="text-[10px] text-secondary-text mt-0.5 truncate">
                    Set up your business
                  </p>
                </div>
              </div>
              <ChevronDownIcon className="w-3.5 h-3.5 text-secondary-text group-hover:text-main-text shrink-0 ml-1.5" />
            </button>
          )}
        </div>

        {/* Navigation Items */}
        <SidebarNav
          activeItem={activeItem}
          pathname={pathname}
          onSelectItem={onSelectItem}
          onClose={onClose}
        />

        {/* Operational Status & Owner Profile */}
        <div className="p-3 border-t border-border-main space-y-2">
          {/* Subtle System Status Pill */}
          <div className="flex items-center justify-between px-3 py-1.5 rounded-md bg-white border border-border-soft text-[11px]">
            <span className="text-secondary-text">Platform Status</span>
            <div className="flex items-center gap-1.5">
              <span
                className={cn(
                  "w-2 h-2 rounded-full",
                  systemOnline === null
                    ? "bg-status-warning animate-pulse"
                    : systemOnline
                    ? "bg-status-success"
                    : "bg-status-error"
                )}
              />
              <span
                className={cn(
                  "font-medium",
                  systemOnline ? "text-status-success" : "text-secondary-text"
                )}
              >
                {systemOnline === null
                  ? "Checking"
                  : systemOnline
                  ? "Operational"
                  : "Standby"}
              </span>
            </div>
          </div>

          {/* User Account */}
          <div className="flex items-center gap-2.5 px-3 py-2 rounded-lg bg-white border border-border-soft">
            <div className="w-7 h-7 rounded-full bg-cherry-soft border border-border-main flex items-center justify-center text-xs font-semibold text-cherry shrink-0">
              {userInitial}
            </div>
            <div className="flex flex-col min-w-0 flex-1">
              <span className="text-xs font-medium text-main-text truncate">
                {userDisplayName}
              </span>
              <span className="text-[10px] text-muted-text truncate">
                {userRoleText}
              </span>
            </div>
            <button
              id="sidebar-logout-btn"
              type="button"
              onClick={handleLogout}
              className="p-1 rounded text-muted-text hover:text-cherry hover:bg-cherry-soft transition shrink-0"
              title="Sign out"
              aria-label="Sign out"
            >
              <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth={2}
                  d="M17 16l4-4m0 0l-4-4m4 4H7m6 4v1a3 3 0 01-3 3H6a3 3 0 01-3-3V7a3 3 0 013-3h4a3 3 0 013 3v1"
                />
              </svg>
            </button>
          </div>
        </div>
      </aside>
    </>
  );
}
