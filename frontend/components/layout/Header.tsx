"use client";

import React, { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import {
  MenuIcon,
  SearchIcon,
  SparklesIcon,
} from "@/components/ui/icons";
import { Button } from "@/components/ui/Button";
import { NotificationBellDrawer } from "@/components/notifications/NotificationBellDrawer";
import { GlobalSearchModal } from "@/components/search/GlobalSearchModal";
import { useBusiness } from "@/lib/business/BusinessContext";

interface HeaderProps {
  onOpenSidebar: () => void;
  activeItemTitle?: string;
  onConfigureWorkspace?: () => void;
}

export function Header({
  onOpenSidebar,
  activeItemTitle = "Dashboard",
  onConfigureWorkspace,
}: HeaderProps) {
  const router = useRouter();
  const { currentBusiness, isLoadingBusiness, businessError } = useBusiness();
  const [isSearchOpen, setIsSearchOpen] = useState(false);

  useEffect(() => {
    function handleKeyDown(e: KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setIsSearchOpen((prev) => !prev);
      }
    }
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, []);

  return (
    <>
      <header className="h-16 px-6 border-b border-border-main bg-white/90 backdrop-blur-md sticky top-0 z-30 flex items-center justify-between gap-4">
      {/* Left: Mobile Menu Toggle & Title */}
      <div className="flex items-center gap-3">
        <button
          id="mobile-sidebar-toggle"
          onClick={onOpenSidebar}
          className="lg:hidden p-2 rounded-lg text-secondary-text hover:text-main-text hover:bg-cherry-soft transition"
          aria-label="Open sidebar"
        >
          <MenuIcon className="w-5 h-5" />
        </button>
        <div className="flex items-center gap-2">
          <h1 className="text-base font-semibold text-main-text tracking-tight">
            {activeItemTitle}
          </h1>

          {/* Business Status Badge */}
          {isLoadingBusiness ? (
            <span className="hidden sm:inline-flex items-center gap-1.5 text-xs px-2.5 py-0.5 rounded-full bg-warm-ivory border border-border-soft text-muted-text font-medium animate-pulse">
              <span className="w-1.5 h-1.5 rounded-full bg-cherry/40 animate-ping" />
              <span>Loading...</span>
            </span>
          ) : businessError ? (
            <span className="hidden sm:inline-block text-xs px-2.5 py-0.5 rounded-full bg-warm-ivory text-muted-text border border-border-main font-medium">
              Workspace Unavailable
            </span>
          ) : currentBusiness ? (
            <span
              className="hidden sm:inline-block text-xs px-2.5 py-0.5 rounded-full bg-cherry-soft text-cherry border border-border-soft font-medium max-w-[200px] truncate"
              title={currentBusiness.name}
            >
              {currentBusiness.name}
            </span>
          ) : (
            <span className="hidden sm:inline-block text-xs px-2.5 py-0.5 rounded-full bg-warm-ivory text-secondary-text border border-border-main font-medium">
              No Workspace
            </span>
          )}
        </div>
      </div>

      {/* Middle: Global Search Trigger */}
      <div className="hidden md:flex items-center flex-1 max-w-md mx-4">
        <button
          id="global-search-trigger"
          type="button"
          onClick={() => setIsSearchOpen(true)}
          aria-label="Open workspace search (Ctrl+K or Command+K)"
          className="w-full relative flex items-center pl-9 pr-4 py-1.5 rounded-lg bg-warm-ivory border border-border-main text-xs text-muted-text hover:border-cherry/50 focus:outline-none focus:border-cherry transition text-left"
        >
          <SearchIcon className="w-4 h-4 text-muted-text absolute left-3 top-1/2 -translate-y-1/2" />
          <span className="truncate flex-1">
            Search conversations, leads, appointments, or knowledge...
          </span>
          <kbd className="ml-2 px-1.5 py-0.5 text-[10px] font-medium rounded border border-border-main bg-white text-secondary-text">
            ⌘K
          </kbd>
        </button>
      </div>

      {/* Right: Search (mobile), Notifications & Quick Actions */}
      <div className="flex items-center gap-2 sm:gap-3">
        <button
          type="button"
          onClick={() => setIsSearchOpen(true)}
          aria-label="Search workspace"
          className="md:hidden p-2 rounded-lg text-secondary-text hover:text-main-text hover:bg-cherry-soft transition"
        >
          <SearchIcon className="w-4 h-4" />
        </button>

        {/* Notification Bell & Drawer */}
        <NotificationBellDrawer />

        {/* Primary Workspace Action: Only rendered when no workspace is active and no error or loading */}
        {!isLoadingBusiness && !businessError && !currentBusiness && (
          <Button
            variant="primary"
            size="sm"
            onClick={onConfigureWorkspace}
            className="gap-1.5 text-xs font-medium"
          >
            <SparklesIcon className="w-3.5 h-3.5" />
            <span className="hidden sm:inline">Configure</span> Workspace
          </Button>
        )}
      </div>
    </header>
    <GlobalSearchModal
      isOpen={isSearchOpen}
      onClose={() => setIsSearchOpen(false)}
      onNavigate={(href) => router.push(href)}
    />
    </>
  );
}
