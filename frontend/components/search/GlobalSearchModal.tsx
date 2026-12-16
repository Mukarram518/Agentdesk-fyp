"use client";

import React, {
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import Link from "next/link";
import { type ApiClient } from "@/lib/api/client";
import { BusinessContext } from "@/lib/business/BusinessContext";
import {
  buildSearchSections,
  flattenSearchResults,
  type GlobalSearchStore,
  MAX_SEARCH_QUERY_LENGTH,
} from "@/lib/search/search-store";
import { useGlobalSearch } from "@/lib/search/use-global-search";
import type { GlobalSearchResultItem } from "@/types/search";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import {
  AlertCircleIcon,
  ArrowRightIcon,
  CloseIcon,
  SearchIcon,
} from "@/components/ui/icons";

export interface GlobalSearchModalProps {
  isOpen: boolean;
  onClose: () => void;
  businessId?: string | null;
  isOwner?: boolean;
  client?: ApiClient;
  store?: GlobalSearchStore;
  onNavigate?: (href: string) => void;
  onSelectResult?: (item: GlobalSearchResultItem) => void;
}

function getSafeHref(href: string | null | undefined): string {
  if (!href || typeof href !== "string") return "/";
  const trimmed = href.trim();
  if (!trimmed.startsWith("/") || trimmed.startsWith("//")) return "/";
  return trimmed;
}

export function GlobalSearchModal({
  isOpen,
  onClose,
  businessId: explicitBusinessId,
  isOwner: explicitIsOwner,
  client,
  store,
  onNavigate,
  onSelectResult,
}: GlobalSearchModalProps) {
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

  const {
    results,
    isLoading,
    error,
    isForbidden,
    hasSearched,
    runSearch,
    clearSearch,
  } = useGlobalSearch({
    businessId: resolvedIsOwner ? resolvedBusinessId : null,
    client,
    store,
  });

  const [inputValue, setInputValue] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const sections = useMemo(() => buildSearchSections(results), [results]);
  const flatItems = useMemo(() => flattenSearchResults(results), [results]);

  const indexMap = useMemo(() => {
    const map = new Map<string, number>();
    flatItems.forEach((item, idx) => {
      map.set(`${item.entity_type}:${item.id}`, idx);
    });
    return map;
  }, [flatItems]);

  useEffect(() => {
    if (!isOpen) return;
    const focusTimer = setTimeout(() => {
      inputRef.current?.focus();
    }, 10);
    return () => {
      clearTimeout(focusTimer);
    };
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen || !resolvedBusinessId || !resolvedIsOwner) return;
    const trimmed = inputValue.trim();
    if (!trimmed) {
      clearSearch();
      return;
    }
    const debounceTimer = setTimeout(() => {
      void runSearch(trimmed);
    }, 220);
    return () => {
      clearTimeout(debounceTimer);
    };
  }, [
    isOpen,
    inputValue,
    resolvedBusinessId,
    resolvedIsOwner,
    runSearch,
    clearSearch,
  ]);

  const handleClose = useCallback(() => {
    setInputValue("");
    setActiveIndex(0);
    clearSearch();
    onClose();
  }, [clearSearch, onClose]);

  const handleSelectItem = useCallback(
    (item: GlobalSearchResultItem) => {
      if (onSelectResult) {
        onSelectResult(item);
      } else if (onNavigate) {
        onNavigate(getSafeHref(item.href));
      }
      handleClose();
    },
    [handleClose, onNavigate, onSelectResult]
  );

  const clampedActiveIndex =
    flatItems.length === 0 ? 0 : Math.min(activeIndex, flatItems.length - 1);

  const handleKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "Escape") {
      e.preventDefault();
      handleClose();
      return;
    }
    if (flatItems.length === 0) return;

    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActiveIndex((prev) => (prev + 1) % flatItems.length);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActiveIndex((prev) => (prev - 1 + flatItems.length) % flatItems.length);
    } else if (e.key === "Enter" && flatItems[clampedActiveIndex]) {
      e.preventDefault();
      handleSelectItem(flatItems[clampedActiveIndex]);
    }
  };

  if (!isOpen) {
    return null;
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center bg-main-text/40 backdrop-blur-[1px] px-3 pt-16 sm:pt-24"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) {
          handleClose();
        }
      }}
      onKeyDown={handleKeyDown}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Global workspace search"
        data-testid="global-search-modal"
        className="w-full max-w-2xl rounded-2xl bg-white border border-border-main shadow-xl overflow-hidden flex flex-col max-h-[75vh]"
      >
        {/* Input Row */}
        <div className="flex items-center gap-2.5 px-4 py-3 border-b border-border-main bg-warm-ivory/40">
          <SearchIcon className="w-4 h-4 text-cherry shrink-0" />
              <input
            ref={inputRef}
            id="global-search-input"
            type="text"
            disabled={!resolvedBusinessId || !resolvedIsOwner}
            value={inputValue}
            maxLength={MAX_SEARCH_QUERY_LENGTH}
            onChange={(e) => {
              setInputValue(e.target.value);
              setActiveIndex(0);
            }}
            placeholder={
              !resolvedBusinessId
                ? "Select a workspace to search..."
                : !resolvedIsOwner
                  ? "Search requires business owner access"
                  : "Search conversations, leads, appointments, or knowledge..."
            }
            aria-label="Search conversations, leads, appointments, or knowledge"
            className="flex-1 bg-transparent text-sm text-main-text placeholder:text-muted-text focus:outline-none disabled:opacity-60 disabled:cursor-not-allowed"
          />
          {inputValue && (
            <button
              type="button"
              onClick={() => {
                setInputValue("");
                setActiveIndex(0);
                clearSearch();
                inputRef.current?.focus();
              }}
              className="text-[11px] font-medium text-secondary-text hover:text-main-text px-2 py-1 rounded hover:bg-warm-ivory transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry/40"
            >
              Clear
            </button>
          )}
          <button
            type="button"
            onClick={handleClose}
            aria-label="Close search"
            className="p-1 rounded-md text-secondary-text hover:text-main-text hover:bg-warm-ivory transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry/40"
          >
            <CloseIcon className="w-4 h-4" />
          </button>
        </div>

        {/* Results Body */}
        <div className="overflow-y-auto flex-1 divide-y divide-border-soft">
          {!resolvedBusinessId && (
            <div className="p-8 text-center space-y-1.5">
              <p className="text-xs font-medium text-main-text">
                No active workspace selected
              </p>
              <p className="text-xs text-secondary-text">
                Select or create a business workspace to search your records.
              </p>
            </div>
          )}

          {resolvedBusinessId && (!resolvedIsOwner || isForbidden) && (
            <div className="p-8 text-center space-y-1.5">
              <AlertCircleIcon className="w-6 h-6 text-secondary-text mx-auto" />
              <p className="text-xs font-medium text-main-text">
                Owner access required
              </p>
              <p className="text-xs text-secondary-text">
                Workspace search is available only to business owners.
              </p>
            </div>
          )}

          {resolvedBusinessId &&
            resolvedIsOwner &&
            !isForbidden &&
            !inputValue.trim() && (
              <div
                className="p-8 text-center space-y-1.5"
                data-testid="global-search-idle"
              >
                <p className="text-xs font-medium text-main-text">
                  Search across your entire workspace
                </p>
                <p className="text-xs text-secondary-text">
                  Find customer transcripts, leads, scheduled appointments, FAQs,
                  and uploaded documents.
                </p>
              </div>
            )}

          {resolvedBusinessId &&
            resolvedIsOwner &&
            !isForbidden &&
            isLoading && (
              <div
                className="p-6 space-y-3"
                aria-busy="true"
                data-testid="global-search-loading"
              >
                <div className="h-10 rounded-lg bg-warm-ivory animate-pulse" />
                <div className="h-10 rounded-lg bg-warm-ivory animate-pulse" />
                <div className="h-10 rounded-lg bg-warm-ivory animate-pulse" />
              </div>
            )}

          {resolvedBusinessId &&
            resolvedIsOwner &&
            !isForbidden &&
            !isLoading &&
            error && (
              <div
                role="alert"
                data-testid="global-search-error"
                className="p-5 bg-status-error/5 space-y-2.5"
              >
                <div className="flex items-start gap-2 text-xs text-status-error">
                  <AlertCircleIcon className="w-4 h-4 shrink-0 mt-0.5" />
                  <span>{error}</span>
                </div>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => void runSearch(inputValue)}
                >
                  Retry Search
                </Button>
              </div>
            )}

          {resolvedBusinessId &&
            resolvedIsOwner &&
            !isForbidden &&
            !isLoading &&
            !error &&
            hasSearched &&
            results &&
            results.total === 0 && (
              <div
                className="p-8 text-center space-y-1.5"
                data-testid="global-search-empty"
              >
                <p className="text-xs font-semibold text-main-text">
                  No matching results
                </p>
                <p className="text-xs text-secondary-text">
                  Nothing matched &ldquo;{results.query}&rdquo; across your
                  conversations, leads, appointments, or knowledge base.
                </p>
              </div>
            )}

          {resolvedBusinessId &&
            resolvedIsOwner &&
            !isForbidden &&
            !isLoading &&
            !error &&
            sections.map((section) => (
              <div key={section.key} className="py-2">
                <div className="px-4 py-1.5 flex items-center justify-between">
                  <span className="text-[11px] font-semibold uppercase tracking-wide text-secondary-text">
                    {section.label}
                  </span>
                  <span className="text-[11px] text-muted-text">
                    {section.items.length}
                  </span>
                </div>
                <div role="listbox" aria-label={section.label}>
                  {section.items.map((item) => {
                    const globalIdx =
                      indexMap.get(`${item.entity_type}:${item.id}`) ?? -1;
                    const isSelected = globalIdx === clampedActiveIndex;
                    const safeHref = getSafeHref(item.href);
                    return (
                      <Link
                        key={`${item.entity_type}:${item.id}`}
                        href={safeHref}
                        role="option"
                        aria-selected={isSelected}
                        onMouseEnter={() => {
                          if (globalIdx >= 0) setActiveIndex(globalIdx);
                        }}
                        onClick={(e) => {
                          if (onSelectResult) {
                            e.preventDefault();
                            onSelectResult(item);
                          }
                          handleClose();
                        }}
                        className={`w-full text-left px-4 py-2.5 flex items-center justify-between gap-3 transition ${
                          isSelected
                            ? "bg-cherry-soft/60 text-main-text"
                            : "hover:bg-warm-ivory/60 text-main-text"
                        }`}
                      >
                        <div className="min-w-0 flex-1 space-y-0.5">
                          <div className="flex items-center gap-2 flex-wrap">
                            <span className="text-xs font-semibold text-main-text truncate">
                              {item.title}
                            </span>
                            {item.badge && (
                              <Badge variant="outline" className="text-[10px]">
                                {item.badge}
                              </Badge>
                            )}
                          </div>
                          {item.subtitle && (
                            <p className="text-[11px] text-secondary-text truncate">
                              {item.subtitle}
                            </p>
                          )}
                        </div>
                        <ArrowRightIcon className="w-3.5 h-3.5 text-secondary-text shrink-0" />
                      </Link>
                    );
                  })}
                </div>
              </div>
            ))}
        </div>

        {/* Footer Shortcuts */}
        <div className="px-4 py-2 border-t border-border-main bg-warm-ivory/40 flex items-center justify-between text-[11px] text-muted-text">
          <span className="hidden sm:inline">Use Up/Down arrows and Enter to open</span>
          <span className="sm:hidden">Tap any result to open</span>
          <span>Esc to close</span>
        </div>
      </div>
    </div>
  );
}
