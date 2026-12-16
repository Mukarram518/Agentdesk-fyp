"use client";

import React, { useState } from "react";
import { Card } from "@/components/ui/Card";
import { Button } from "@/components/ui/Button";
import { AlertCircleIcon, SearchIcon } from "@/components/ui/icons";
import {
  CONVERSATION_CHANNELS,
  CONVERSATION_LANGUAGES,
  CONVERSATION_SORT_FIELDS,
  CONVERSATION_SORT_ORDERS,
  CONVERSATION_STATUSES,
  type ConversationChannel,
  type ConversationFilters,
  type ConversationLanguage,
  type ConversationSortField,
  type ConversationSortOrder,
  type ConversationStatus,
} from "@/types/conversations";
import {
  CONVERSATION_CHANNEL_META,
  CONVERSATION_LANGUAGE_LABELS,
  CONVERSATION_ORDER_LABELS,
  CONVERSATION_SORT_LABELS,
  CONVERSATION_STATUS_META,
  fromIsoToDateInput,
  toDateRangeIso,
} from "./conversation-formatters";

export interface ConversationFiltersBarProps {
  filters: ConversationFilters;
  isLoading: boolean;
  onApply: (nextFilters: ConversationFilters) => void;
  onReset: () => void;
}

interface DraftFilterState {
  channel: string;
  language: string;
  status: string;
  q: string;
  dateFrom: string;
  dateTo: string;
  sort: ConversationSortField;
  order: ConversationSortOrder;
  limit: number;
}

function toDraft(filters: ConversationFilters): DraftFilterState {
  return {
    channel: filters.channel ?? "",
    language: filters.language ?? "",
    status: filters.status ?? "",
    q: filters.q ?? "",
    dateFrom: fromIsoToDateInput(filters.date_from),
    dateTo: fromIsoToDateInput(filters.date_to),
    sort: filters.sort ?? "started_at",
    order: filters.order ?? "desc",
    limit: filters.limit ?? 20,
  };
}

export function ConversationFiltersBar({
  filters,
  isLoading,
  onApply,
  onReset,
}: ConversationFiltersBarProps) {
  const [prevFilters, setPrevFilters] = useState<ConversationFilters>(filters);
  const [draft, setDraft] = useState<DraftFilterState>(() => toDraft(filters));
  const [dateError, setDateError] = useState<string | null>(null);

  if (filters !== prevFilters) {
    setPrevFilters(filters);
    setDraft(toDraft(filters));
    setDateError(null);
  }

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (draft.dateFrom && draft.dateTo && draft.dateFrom > draft.dateTo) {
      setDateError("Start date must be on or before end date.");
      return;
    }
    setDateError(null);
    const trimmedQuery = draft.q.trim();
    onApply({
      channel: draft.channel ? (draft.channel as ConversationChannel) : null,
      language: draft.language ? (draft.language as ConversationLanguage) : null,
      status: draft.status ? (draft.status as ConversationStatus) : null,
      q: trimmedQuery ? trimmedQuery : null,
      date_from: toDateRangeIso(draft.dateFrom, "start"),
      date_to: toDateRangeIso(draft.dateTo, "end"),
      sort: draft.sort,
      order: draft.order,
      limit: draft.limit,
      offset: 0,
    });
  };

  const handleReset = () => {
    setDateError(null);
    onReset();
  };

  const selectClass =
    "w-full rounded-lg border border-border-main bg-white px-3 py-2 text-xs text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry transition";
  const inputClass =
    "w-full rounded-lg border border-border-main bg-white px-3 py-1.5 text-xs text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry transition";

  return (
    <Card className="p-4 sm:p-5">
      <form
        onSubmit={handleSubmit}
        aria-label="Filter conversations"
        className="space-y-4"
      >
        <div className="space-y-1">
          <label
            htmlFor="conv-filter-search"
            className="block text-[11px] font-medium text-secondary-text"
          >
            Keyword search
          </label>
          <div className="relative">
            <SearchIcon className="w-3.5 h-3.5 text-muted-text absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              id="conv-filter-search"
              type="text"
              maxLength={120}
              value={draft.q}
              onChange={(e) =>
                setDraft((prev) => ({ ...prev, q: e.target.value }))
              }
              placeholder="Search messages, customer name, phone, or topic..."
              className="w-full rounded-lg border border-border-main bg-white pl-9 pr-3 py-1.5 text-xs text-main-text placeholder:text-muted-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry transition"
            />
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-3">
          <div>
            <label
              htmlFor="conv-filter-channel"
              className="block text-[11px] font-medium text-secondary-text mb-1"
            >
              Channel
            </label>
            <select
              id="conv-filter-channel"
              value={draft.channel}
              onChange={(e) =>
                setDraft((prev) => ({ ...prev, channel: e.target.value }))
              }
              className={selectClass}
            >
              <option value="">All channels</option>
              {CONVERSATION_CHANNELS.map((ch) => (
                <option key={ch} value={ch}>
                  {CONVERSATION_CHANNEL_META[ch].label}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="conv-filter-language"
              className="block text-[11px] font-medium text-secondary-text mb-1"
            >
              Language
            </label>
            <select
              id="conv-filter-language"
              value={draft.language}
              onChange={(e) =>
                setDraft((prev) => ({ ...prev, language: e.target.value }))
              }
              className={selectClass}
            >
              <option value="">All languages</option>
              {CONVERSATION_LANGUAGES.map((lang) => (
                <option key={lang} value={lang}>
                  {CONVERSATION_LANGUAGE_LABELS[lang] || lang}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="conv-filter-status"
              className="block text-[11px] font-medium text-secondary-text mb-1"
            >
              Status
            </label>
            <select
              id="conv-filter-status"
              value={draft.status}
              onChange={(e) =>
                setDraft((prev) => ({ ...prev, status: e.target.value }))
              }
              className={selectClass}
            >
              <option value="">All statuses</option>
              {CONVERSATION_STATUSES.map((st) => (
                <option key={st} value={st}>
                  {CONVERSATION_STATUS_META[st].label}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="conv-filter-date-from"
              className="block text-[11px] font-medium text-secondary-text mb-1"
            >
              Date from
            </label>
            <input
              id="conv-filter-date-from"
              type="date"
              value={draft.dateFrom}
              onChange={(e) => {
                setDateError(null);
                setDraft((prev) => ({ ...prev, dateFrom: e.target.value }));
              }}
              className={inputClass}
            />
          </div>

          <div>
            <label
              htmlFor="conv-filter-date-to"
              className="block text-[11px] font-medium text-secondary-text mb-1"
            >
              Date to
            </label>
            <input
              id="conv-filter-date-to"
              type="date"
              value={draft.dateTo}
              onChange={(e) => {
                setDateError(null);
                setDraft((prev) => ({ ...prev, dateTo: e.target.value }));
              }}
              className={inputClass}
            />
          </div>

          <div>
            <label
              htmlFor="conv-filter-order"
              className="block text-[11px] font-medium text-secondary-text mb-1"
            >
              Order
            </label>
            <select
              id="conv-filter-order"
              value={draft.order}
              onChange={(e) =>
                setDraft((prev) => ({
                  ...prev,
                  order: e.target.value as ConversationSortOrder,
                }))
              }
              className={selectClass}
            >
              {CONVERSATION_SORT_ORDERS.map((ord) => (
                <option key={ord} value={ord}>
                  {CONVERSATION_ORDER_LABELS[ord]}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pt-1">
          <div className="flex flex-wrap items-center gap-3">
            <div className="flex items-center gap-2">
              <label
                htmlFor="conv-filter-sort"
                className="text-[11px] font-medium text-secondary-text"
              >
                Sort by
              </label>
              <select
                id="conv-filter-sort"
                value={draft.sort}
                onChange={(e) =>
                  setDraft((prev) => ({
                    ...prev,
                    sort: e.target.value as ConversationSortField,
                  }))
                }
                className="rounded-lg border border-border-main bg-white px-2.5 py-1.5 text-xs text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry"
              >
                {CONVERSATION_SORT_FIELDS.map((field) => (
                  <option key={field} value={field}>
                    {CONVERSATION_SORT_LABELS[field]}
                  </option>
                ))}
              </select>
            </div>

            <div className="flex items-center gap-2">
              <label
                htmlFor="conv-filter-limit"
                className="text-[11px] font-medium text-secondary-text"
              >
                Per page
              </label>
              <select
                id="conv-filter-limit"
                value={draft.limit}
                onChange={(e) =>
                  setDraft((prev) => ({
                    ...prev,
                    limit: Number(e.target.value) || 20,
                  }))
                }
                className="rounded-lg border border-border-main bg-white px-2.5 py-1.5 text-xs text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry"
              >
                {[10, 20, 50, 100].map((size) => (
                  <option key={size} value={size}>
                    {size}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={isLoading}
              onClick={handleReset}
            >
              Reset
            </Button>
            <Button
              type="submit"
              variant="primary"
              size="sm"
              disabled={isLoading}
            >
              Apply Filters
            </Button>
          </div>
        </div>

        {dateError && (
          <div
            role="alert"
            className="flex items-center gap-2 text-xs text-status-error pt-1"
          >
            <AlertCircleIcon className="w-3.5 h-3.5 shrink-0" />
            <span>{dateError}</span>
          </div>
        )}
      </form>
    </Card>
  );
}
