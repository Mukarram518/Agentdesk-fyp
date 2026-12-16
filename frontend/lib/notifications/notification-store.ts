/**
 * AgentDesk Owner Notifications Store (Phase 17 Stage 2).
 *
 * Guarantees:
 * 1. Tenant isolation via `tenantEpoch` and immediate cache clearing on switch/reset.
 * 2. Defense-in-depth `business_id` verification on returned items.
 * 3. Safe handling of empty/forbidden/offline states without console spam.
 * 4. Immutable snapshots compatible with React 19 `useSyncExternalStore`.
 */

import {
  apiClient,
  ApiHttpError,
  isApiClientError,
  type ApiClient,
} from "@/lib/api/client";
import type {
  NotificationItem,
  NotificationListResponse,
} from "@/types/notifications";

export interface NotificationStoreState {
  items: NotificationItem[];
  total: number;
  unreadCount: number;
  isLoading: boolean;
  isLoadingMore: boolean;
  isMutating: boolean;
  error: string | null;
  isForbidden: boolean;
  hasLoaded: boolean;
}

export const INITIAL_NOTIFICATION_STATE: NotificationStoreState = Object.freeze({
  items: [],
  total: 0,
  unreadCount: 0,
  isLoading: false,
  isLoadingMore: false,
  isMutating: false,
  error: null,
  isForbidden: false,
  hasLoaded: false,
});

export interface NotificationStoreOptions {
  businessId?: string | null;
  client?: ApiClient;
  pageSize?: number;
}

export class NotificationStore {
  private state: NotificationStoreState = INITIAL_NOTIFICATION_STATE;
  private listeners = new Set<() => void>();
  private currentBusinessId: string | null = null;
  private tenantEpoch = 0;
  private client: ApiClient;
  private pageSize: number;
  private activeFetchPromise: Promise<NotificationListResponse | null> | null = null;

  constructor(options: NotificationStoreOptions = {}) {
    this.client = options.client || apiClient;
    this.currentBusinessId =
      options.businessId && options.businessId.trim()
        ? options.businessId.trim()
        : null;
    this.pageSize = options.pageSize ?? 20;
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): NotificationStoreState => this.state;

  getServerSnapshot = (): NotificationStoreState => INITIAL_NOTIFICATION_STATE;

  getBusinessId(): string | null {
    return this.currentBusinessId;
  }

  getTenantEpoch(): number {
    return this.tenantEpoch;
  }

  getListenerCount(): number {
    return this.listeners.size;
  }

  private emit(): void {
    const snapshotListeners = Array.from(this.listeners);
    for (const listener of snapshotListeners) {
      listener();
    }
  }

  private patchState(patch: Partial<NotificationStoreState>): void {
    let hasChange = false;
    for (const key of Object.keys(patch) as Array<keyof NotificationStoreState>) {
      if (!Object.is(this.state[key], patch[key])) {
        hasChange = true;
        break;
      }
    }
    if (!hasChange) {
      return;
    }
    this.state = {
      ...this.state,
      ...patch,
    };
    this.emit();
  }

  setBusinessId(businessId: string | null, shouldEmit = true): void {
    const normalized =
      businessId && businessId.trim() ? businessId.trim() : null;
    if (this.currentBusinessId === normalized) {
      return;
    }
    this.tenantEpoch += 1;
    this.currentBusinessId = normalized;
    this.activeFetchPromise = null;
    this.state = INITIAL_NOTIFICATION_STATE;
    if (shouldEmit) {
      this.emit();
    }
  }

  reset(): void {
    this.tenantEpoch += 1;
    this.currentBusinessId = null;
    this.activeFetchPromise = null;
    this.state = INITIAL_NOTIFICATION_STATE;
    this.emit();
  }

  async fetchUnreadCount(): Promise<number | null> {
    const targetBusinessId = this.currentBusinessId;
    if (!targetBusinessId) {
      return null;
    }
    const epoch = this.tenantEpoch;
    try {
      const response = await this.client.getUnreadNotificationCount();
      if (this.tenantEpoch !== epoch || this.currentBusinessId !== targetBusinessId) {
        return null;
      }
      this.patchState({
        unreadCount: Math.max(0, Number(response.unread_count) || 0),
        isForbidden: false,
      });
      return response.unread_count;
    } catch (err: unknown) {
      if (this.tenantEpoch !== epoch || this.currentBusinessId !== targetBusinessId) {
        return null;
      }
      if (err instanceof ApiHttpError && err.status === 403) {
        this.patchState({ isForbidden: true, unreadCount: 0 });
      }
      return null;
    }
  }

  async fetchNotifications(options: {
    unreadOnly?: boolean;
    limit?: number;
    offset?: number;
    append?: boolean;
  } = {}): Promise<NotificationListResponse | null> {
    const targetBusinessId = this.currentBusinessId;
    if (!targetBusinessId) {
      return null;
    }

    const append = Boolean(options.append);
    if (!append && this.activeFetchPromise) {
      return this.activeFetchPromise;
    }

    const epoch = this.tenantEpoch;
    const limit = options.limit ?? this.pageSize;
    const offset = options.offset ?? (append ? this.state.items.length : 0);

    this.patchState(
      append
        ? { isLoadingMore: true, error: null }
        : { isLoading: true, error: null, isForbidden: false }
    );

    let reqPromise: Promise<NotificationListResponse | null> | null = null;
    reqPromise = (async () => {
      try {
        const res = await this.client.listNotifications({
          unread_only: options.unreadOnly,
          limit,
          offset,
        });
        if (
          this.tenantEpoch !== epoch ||
          this.currentBusinessId !== targetBusinessId
        ) {
          return null;
        }

        const safeItems = res.items.filter(
          (item) => !item.business_id || item.business_id === targetBusinessId
        );
        const mergedItems = append
          ? [
              ...this.state.items,
              ...safeItems.filter(
                (candidate) =>
                  !this.state.items.some((existing) => existing.id === candidate.id)
              ),
            ]
          : safeItems;

        this.patchState({
          items: mergedItems,
          total: res.total,
          unreadCount: res.unread_count,
          isLoading: false,
          isLoadingMore: false,
          error: null,
          isForbidden: false,
          hasLoaded: true,
        });
        return res;
      } catch (err: unknown) {
        if (
          this.tenantEpoch !== epoch ||
          this.currentBusinessId !== targetBusinessId
        ) {
          return null;
        }
        const forbidden = err instanceof ApiHttpError && err.status === 403;
        const message = forbidden
          ? "Only business owners can view workspace notifications."
          : isApiClientError(err)
          ? err.message || "Unable to load notifications."
          : "Unable to load notifications right now.";
        this.patchState({
          isLoading: false,
          isLoadingMore: false,
          error: message,
          isForbidden: forbidden,
          hasLoaded: true,
        });
        return null;
      } finally {
        if (!append && this.activeFetchPromise === reqPromise) {
          this.activeFetchPromise = null;
        }
      }
    })();

    if (!append) {
      this.activeFetchPromise = reqPromise;
    }
    return reqPromise;
  }

  async markRead(notificationId: string): Promise<NotificationItem | null> {
    const targetBusinessId = this.currentBusinessId;
    if (!targetBusinessId || !notificationId) {
      return null;
    }
    const epoch = this.tenantEpoch;
    this.patchState({ isMutating: true, error: null });
    try {
      const updated = await this.client.markNotificationRead(notificationId);
      if (this.tenantEpoch !== epoch || this.currentBusinessId !== targetBusinessId) {
        return null;
      }
      if (updated.business_id && updated.business_id !== targetBusinessId) {
        this.patchState({ isMutating: false });
        return null;
      }

      let decremented = 0;
      const nextItems = this.state.items.map((item) => {
        if (item.id === notificationId) {
          if (!item.is_read && updated.is_read) {
            decremented = 1;
          }
          return updated;
        }
        return item;
      });
      this.patchState({
        items: nextItems,
        unreadCount: Math.max(0, this.state.unreadCount - decremented),
        isMutating: false,
      });
      return updated;
    } catch (err: unknown) {
      if (this.tenantEpoch !== epoch || this.currentBusinessId !== targetBusinessId) {
        return null;
      }
      const message = isApiClientError(err)
        ? err.message || "Unable to mark notification as read."
        : "Unable to mark notification as read.";
      this.patchState({ isMutating: false, error: message });
      return null;
    }
  }

  async markAllRead(): Promise<boolean> {
    const targetBusinessId = this.currentBusinessId;
    if (!targetBusinessId) {
      return false;
    }
    const epoch = this.tenantEpoch;
    this.patchState({ isMutating: true, error: null });
    try {
      await this.client.markAllNotificationsRead();
      if (this.tenantEpoch !== epoch || this.currentBusinessId !== targetBusinessId) {
        return false;
      }
      const nowIso = new Date().toISOString();
      this.patchState({
        items: this.state.items.map((item) =>
          item.is_read ? item : { ...item, is_read: true, read_at: item.read_at ?? nowIso }
        ),
        unreadCount: 0,
        isMutating: false,
      });
      return true;
    } catch (err: unknown) {
      if (this.tenantEpoch !== epoch || this.currentBusinessId !== targetBusinessId) {
        return false;
      }
      const message = isApiClientError(err)
        ? err.message || "Unable to mark notifications as read."
        : "Unable to mark notifications as read.";
      this.patchState({ isMutating: false, error: message });
      return false;
    }
  }
}
