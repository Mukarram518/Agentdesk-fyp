/**
 * Centralized client-side session cache cleanup registry (Phase 16 Stage 5).
 *
 * Ensures that SPA logout or session invalidation immediately clears all
 * module-level tenant store caches (`sharedStoresByClient` maps and singleton
 * VoiceStore state) so no customer/business PII lingers in browser memory.
 */

import { apiClient, type ApiClient } from "@/lib/api/client";

export type SessionCacheCleaner = (client: ApiClient) => void;

const cleaners = new Set<SessionCacheCleaner>();

/**
 * Registers a cleanup callback invoked when the authenticated user logs out or loses session auth.
 * Returns an unsubscribe handle (primarily for isolated tests).
 */
export function registerSessionCacheCleaner(cleaner: SessionCacheCleaner): () => void {
  cleaners.add(cleaner);
  return () => {
    cleaners.delete(cleaner);
  };
}

/**
 * Invokes all registered cache cleaners for the target ApiClient (defaulting to singleton `apiClient`).
 */
export function clearAllSessionCaches(client: ApiClient = apiClient): void {
  for (const cleaner of cleaners) {
    try {
      cleaner(client);
    } catch {
      // Never allow a single store cleanup failure to prevent clearing remaining caches
    }
  }
}
