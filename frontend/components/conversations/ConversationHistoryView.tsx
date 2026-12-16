"use client";

import React, { useState } from "react";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import {
  AlertCircleIcon,
  ConversationsIcon,
  RefreshIcon,
} from "@/components/ui/icons";
import {
  DEFAULT_CONVERSATION_FILTERS,
  type ConversationStore,
} from "@/lib/conversations/conversation-store";
import { useConversations } from "@/lib/conversations/use-conversations";
import type { ConversationFilters } from "@/types/conversations";
import { ConversationFiltersBar } from "./ConversationFiltersBar";
import { ConversationList } from "./ConversationList";
import { ConversationPagination } from "./ConversationPagination";
import { hasActiveConversationFilters } from "./conversation-formatters";

export interface ConversationHistoryViewProps {
  businessId?: string | null;
  businessName?: string | null;
  store?: ConversationStore;
  autoFetch?: boolean;
}

export function ConversationHistoryView({
  businessId,
  businessName,
  store,
  autoFetch = true,
}: ConversationHistoryViewProps) {
  const [activeFilters, setActiveFilters] = useState<ConversationFilters>(() => ({
    ...DEFAULT_CONVERSATION_FILTERS,
  }));

  const {
    conversations,
    total,
    limit,
    offset,
    isLoading,
    error,
    refetch,
  } = useConversations(activeFilters, {
    businessId,
    store,
    enabled: autoFetch,
  });

  const filtersAreActive = hasActiveConversationFilters(activeFilters);

  const handleApplyFilters = (nextFilters: ConversationFilters) => {
    setActiveFilters({
      ...nextFilters,
      offset: 0,
    });
  };

  const handleResetFilters = () => {
    setActiveFilters({ ...DEFAULT_CONVERSATION_FILTERS });
  };

  const handlePageChange = (nextOffset: number) => {
    setActiveFilters((prev) => ({
      ...prev,
      offset: Math.max(0, nextOffset),
    }));
  };

  return (
    <div className="space-y-6" data-testid="conversation-history-view">
      <header className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div className="space-y-1">
          <div className="flex items-center gap-2.5 flex-wrap">
            <h1 className="text-lg sm:text-xl font-semibold text-main-text flex items-center gap-2">
              <ConversationsIcon className="w-5 h-5 text-cherry" />
              <span>Conversation History</span>
            </h1>
            {businessName && (
              <Badge variant="cherry" className="text-[11px]">
                {businessName}
              </Badge>
            )}
          </div>
          <p className="text-xs text-secondary-text">
            Review customer transcripts across Web Chat, WhatsApp, and Voice channels.
          </p>
        </div>

        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={isLoading}
          onClick={() => void refetch()}
        >
          <RefreshIcon
            className={`w-3.5 h-3.5 mr-1.5 ${isLoading ? "animate-spin" : ""}`}
          />
          <span>Refresh</span>
        </Button>
      </header>

      <ConversationFiltersBar
        filters={activeFilters}
        isLoading={isLoading}
        onApply={handleApplyFilters}
        onReset={handleResetFilters}
      />

      {error && (
        <div
          role="alert"
          data-testid="conversations-error-banner"
          className="flex items-center justify-between gap-3 p-3.5 rounded-xl bg-status-error/10 border border-status-error/20 text-status-error text-xs"
        >
          <div className="flex items-center gap-2">
            <AlertCircleIcon className="w-4 h-4 shrink-0" />
            <span>{error}</span>
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => void refetch()}
          >
            Retry
          </Button>
        </div>
      )}

      {isLoading && conversations.length === 0 ? (
        <div
          className="space-y-3 animate-pulse"
          aria-busy="true"
          data-testid="conversations-loading"
        >
          <div className="h-24 rounded-xl bg-white border border-border-main" />
          <div className="h-24 rounded-xl bg-white border border-border-main" />
          <div className="h-24 rounded-xl bg-white border border-border-main" />
        </div>
      ) : !error && conversations.length === 0 ? (
        filtersAreActive ? (
          <EmptyState
            icon={<ConversationsIcon className="w-6 h-6 text-cherry" />}
            title="No matching conversations"
            description="No conversations matched your search term or selected channel, language, status, or date filters."
            actionText="Reset Filters"
            onAction={handleResetFilters}
          />
        ) : (
          <EmptyState
            icon={<ConversationsIcon className="w-6 h-6 text-cherry" />}
            title="No conversations yet"
            description="Customer conversations from Web Chat, WhatsApp, and the Voice Simulator will appear here automatically."
          />
        )
      ) : (
        <>
          <ConversationList conversations={conversations} />
          <ConversationPagination
            total={total}
            limit={limit}
            offset={offset}
            currentCount={conversations.length}
            isLoading={isLoading}
            onPageChange={handlePageChange}
          />
        </>
      )}
    </div>
  );
}
