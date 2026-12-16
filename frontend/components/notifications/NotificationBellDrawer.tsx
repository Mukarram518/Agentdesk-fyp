"use client";

import React, { useCallback, useContext, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { BusinessContext } from "@/lib/business/BusinessContext";
import { type ApiClient } from "@/lib/api/client";
import { useNotifications } from "@/lib/notifications/use-notifications";
import { type NotificationStore } from "@/lib/notifications/notification-store";
import type { NotificationItem, NotificationSeverity } from "@/types/notifications";
import {
  AlertCircleIcon,
  BellIcon,
  CheckCircleIcon,
  CloseIcon,
  ExternalLinkIcon,
} from "@/components/ui/icons";
import { Button } from "@/components/ui/Button";

export interface NotificationBellDrawerProps {
  businessId?: string | null;
  isOwner?: boolean;
  client?: ApiClient;
  store?: NotificationStore;
  autoPollUnread?: boolean;
}

function formatRelativeTime(isoDate: string): string {
  const parsed = Date.parse(isoDate);
  if (Number.isNaN(parsed)) {
    return "";
  }
  const diffSeconds = Math.max(0, Math.floor((Date.now() - parsed) / 1000));
  if (diffSeconds < 60) return "Just now";
  const diffMinutes = Math.floor(diffSeconds / 60);
  if (diffMinutes < 60) return `${diffMinutes}m ago`;
  const diffHours = Math.floor(diffMinutes / 60);
  if (diffHours < 24) return `${diffHours}h ago`;
  const diffDays = Math.floor(diffHours / 24);
  if (diffDays < 7) return `${diffDays}d ago`;
  return new Date(parsed).toLocaleDateString();
}

function getSeverityDotClass(severity: NotificationSeverity): string {
  switch (severity) {
    case "success":
      return "bg-status-success";
    case "warning":
      return "bg-status-warning";
    case "error":
      return "bg-status-error";
    default:
      return "bg-cherry";
  }
}

function getSafeInternalHref(linkUrl: string | null | undefined): string | null {
  if (!linkUrl || typeof linkUrl !== "string") {
    return null;
  }
  const trimmed = linkUrl.trim();
  if (!trimmed.startsWith("/") || trimmed.startsWith("//")) {
    return null;
  }
  return trimmed;
}

export function NotificationBellDrawer({
  businessId: explicitBusinessId,
  isOwner: explicitIsOwner,
  client,
  store,
  autoPollUnread = true,
}: NotificationBellDrawerProps) {
  const businessContext = useContext(BusinessContext);
  const resolvedBusinessId =
    explicitBusinessId !== undefined
      ? explicitBusinessId
      : (businessContext?.currentBusiness?.id ?? null);
  const resolvedIsOwner =
    explicitIsOwner !== undefined
      ? explicitIsOwner
      : !businessContext?.currentBusiness?.role ||
        businessContext.currentBusiness.role === "owner";

  const [isOpen, setIsOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement | null>(null);

  const {
    items,
    total,
    unreadCount,
    isLoading,
    isLoadingMore,
    isMutating,
    error,
    isForbidden,
    hasLoaded,
    fetchNotifications,
    markRead,
    markAllRead,
  } = useNotifications({
    businessId: resolvedIsOwner ? resolvedBusinessId : null,
    client,
    store,
    autoPollUnread: autoPollUnread && resolvedIsOwner && Boolean(resolvedBusinessId),
  });

  useEffect(() => {
    if (!isOpen) return;

    function handleClickOutside(event: MouseEvent) {
      if (
        containerRef.current &&
        !containerRef.current.contains(event.target as Node)
      ) {
        setIsOpen(false);
      }
    }

    function handleEscape(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setIsOpen(false);
      }
    }

    document.addEventListener("mousedown", handleClickOutside);
    document.addEventListener("keydown", handleEscape);
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
      document.removeEventListener("keydown", handleEscape);
    };
  }, [isOpen]);

  const handleToggle = useCallback(() => {
    setIsOpen((prev) => !prev);
  }, []);

  useEffect(() => {
    if (!isOpen || !resolvedBusinessId || !resolvedIsOwner) {
      return;
    }
    void fetchNotifications();
  }, [isOpen, resolvedBusinessId, resolvedIsOwner, fetchNotifications]);

  const handleMarkItemRead = useCallback(
    async (item: NotificationItem) => {
      if (!item.is_read) {
        await markRead(item.id);
      }
    },
    [markRead]
  );

  const handleLoadMore = useCallback(() => {
    void fetchNotifications({ append: true, offset: items.length });
  }, [fetchNotifications, items.length]);

  const displayBadge =
    unreadCount > 99 ? "99+" : unreadCount > 0 ? String(unreadCount) : null;

  return (
    <div ref={containerRef} className="relative">
      <button
        id="notifications-btn"
        type="button"
        onClick={handleToggle}
        aria-label={
          unreadCount > 0
            ? `Notifications (${unreadCount} unread)`
            : "Notifications"
        }
        aria-expanded={isOpen}
        aria-haspopup="dialog"
        className="p-2 rounded-lg text-secondary-text hover:text-main-text hover:bg-cherry-soft transition relative focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry/40"
      >
        <BellIcon className="w-4 h-4" />
        {displayBadge && (
          <span
            data-testid="notification-unread-badge"
            className="min-w-[16px] h-4 px-1 rounded-full bg-cherry text-white text-[10px] font-semibold leading-4 text-center absolute -top-0.5 -right-0.5 shadow-xs"
          >
            {displayBadge}
          </span>
        )}
      </button>

      {isOpen && (
        <div
          role="dialog"
          aria-label="Workspace Notifications"
          className="fixed sm:absolute right-3 sm:right-0 top-14 sm:top-full sm:mt-2 w-[calc(100vw-1.5rem)] sm:w-96 max-h-[75vh] bg-white rounded-xl border border-border-main shadow-lg flex flex-col z-50 overflow-hidden"
        >
          {/* Header */}
          <div className="px-4 py-3 border-b border-border-main bg-warm-ivory/60 flex items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-main-text flex items-center gap-2">
                <span>Notifications</span>
                {unreadCount > 0 && (
                  <span className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-cherry-soft text-cherry">
                    {unreadCount} unread
                  </span>
                )}
              </h2>
            </div>

            <div className="flex items-center gap-2">
              {resolvedBusinessId && resolvedIsOwner && unreadCount > 0 && (
                <button
                  type="button"
                  disabled={isMutating}
                  onClick={() => void markAllRead()}
                  className="text-xs font-medium text-cherry hover:underline rounded px-1 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry/40 disabled:opacity-50"
                >
                  Mark all read
                </button>
              )}
              <button
                type="button"
                onClick={() => setIsOpen(false)}
                aria-label="Close notifications"
                className="p-1 rounded-md text-secondary-text hover:text-main-text hover:bg-warm-ivory transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry/40"
              >
                <CloseIcon className="w-4 h-4" />
              </button>
            </div>
          </div>

          {/* Body */}
          <div className="overflow-y-auto divide-y divide-border-main/60 flex-1">
            {!resolvedBusinessId && (
              <div className="p-6 text-center space-y-2">
                <BellIcon className="w-6 h-6 text-muted-text mx-auto" />
                <p className="text-xs font-medium text-main-text">
                  No active workspace selected
                </p>
                <p className="text-xs text-secondary-text">
                  Select or create a business workspace to view alerts.
                </p>
              </div>
            )}

            {resolvedBusinessId && (!resolvedIsOwner || isForbidden) && (
              <div className="p-6 text-center space-y-2">
                <AlertCircleIcon className="w-6 h-6 text-secondary-text mx-auto" />
                <p className="text-xs font-medium text-main-text">
                  Owner access required
                </p>
                <p className="text-xs text-secondary-text">
                  Workspace notifications are available only to business owners.
                </p>
              </div>
            )}

            {resolvedBusinessId && resolvedIsOwner && !isForbidden && isLoading && !hasLoaded && (
              <div className="p-4 space-y-3" aria-busy="true">
                <div className="h-12 rounded-lg bg-warm-ivory animate-pulse" />
                <div className="h-12 rounded-lg bg-warm-ivory animate-pulse" />
              </div>
            )}

            {resolvedBusinessId && resolvedIsOwner && !isForbidden && error && (
              <div className="p-4 bg-status-error/5 space-y-2">
                <div className="flex items-start gap-2 text-xs text-status-error">
                  <AlertCircleIcon className="w-4 h-4 shrink-0 mt-0.5" />
                  <span>{error}</span>
                </div>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => void fetchNotifications()}
                >
                  Retry
                </Button>
              </div>
            )}

            {resolvedBusinessId &&
              resolvedIsOwner &&
              !isForbidden &&
              !isLoading &&
              !error &&
              items.length === 0 && (
                <div className="p-6 text-center space-y-2">
                  <CheckCircleIcon className="w-6 h-6 text-status-success mx-auto" />
                  <p className="text-xs font-medium text-main-text">
                    All caught up
                  </p>
                  <p className="text-xs text-secondary-text">
                    Important hot leads, bookings, disconnections, and knowledge
                    base alerts will appear here.
                  </p>
                </div>
              )}

            {resolvedBusinessId &&
              resolvedIsOwner &&
              !isForbidden &&
              items.map((item) => {
                const safeHref = getSafeInternalHref(item.link_url);
                return (
                  <div
                    key={item.id}
                    className={`p-3.5 transition ${
                      item.is_read ? "bg-white" : "bg-cherry-soft/25"
                    }`}
                  >
                    <div className="flex items-start gap-2.5">
                      <span
                        className={`w-2 h-2 rounded-full mt-1.5 shrink-0 ${getSeverityDotClass(
                          item.severity
                        )}`}
                        aria-hidden="true"
                      />
                      <div className="flex-1 min-w-0 space-y-1">
                        <div className="flex items-start justify-between gap-2">
                          <p
                            className={`text-xs ${
                              item.is_read
                                ? "font-medium text-main-text"
                                : "font-semibold text-main-text"
                            }`}
                          >
                            {item.title}
                          </p>
                          <span className="text-[11px] text-muted-text whitespace-nowrap shrink-0">
                            {formatRelativeTime(item.created_at)}
                          </span>
                        </div>
                        <p className="text-xs text-secondary-text leading-relaxed break-words">
                          {item.message}
                        </p>
                        <div className="flex items-center gap-3 pt-1">
                          {safeHref && (
                            <Link
                              href={safeHref}
                              onClick={() => {
                                void handleMarkItemRead(item);
                                setIsOpen(false);
                              }}
                              className="inline-flex items-center gap-1 text-[11px] font-medium text-cherry hover:underline"
                            >
                              <span>Open details</span>
                              <ExternalLinkIcon className="w-3 h-3" />
                            </Link>
                          )}
                          {!item.is_read && (
                            <button
                              type="button"
                              disabled={isMutating}
                              onClick={() => void handleMarkItemRead(item)}
                              className="text-[11px] font-medium text-secondary-text hover:text-main-text rounded px-1 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry/40 disabled:opacity-50"
                            >
                              Mark as read
                            </button>
                          )}
                        </div>
                      </div>
                    </div>
                  </div>
                );
              })}

            {resolvedBusinessId &&
              resolvedIsOwner &&
              !isForbidden &&
              items.length > 0 &&
              items.length < total && (
                <div className="p-3 text-center">
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={isLoadingMore}
                    onClick={handleLoadMore}
                    className="w-full text-xs"
                  >
                    {isLoadingMore ? "Loading..." : "Load older notifications"}
                  </Button>
                </div>
              )}
          </div>

          {/* Footer */}
          <div className="px-4 py-2.5 border-t border-border-main bg-warm-ivory/40 flex items-center justify-between text-xs">
            <Link
              href="/settings"
              onClick={() => setIsOpen(false)}
              className="text-cherry font-medium hover:underline"
            >
              Manage alert preferences
            </Link>
            <span className="text-[11px] text-muted-text">
              {total > 0 ? `${total} total` : "Ready"}
            </span>
          </div>
        </div>
      )}
    </div>
  );
}
