import React from "react";
import { Button } from "@/components/ui/Button";

export interface AppointmentPaginationProps {
  total: number;
  limit: number;
  offset: number;
  currentCount: number;
  isLoading: boolean;
  onPageChange: (nextOffset: number) => void;
}

/**
 * Pagination controls derived strictly from backend `{ total, limit, offset }`.
 */
export function AppointmentPagination({
  total,
  limit,
  offset,
  currentCount,
  isLoading,
  onPageChange,
}: AppointmentPaginationProps) {
  const safeLimit = Math.max(1, limit);
  const safeOffset = Math.max(0, offset);
  const currentPage = Math.floor(safeOffset / safeLimit) + 1;
  const totalPages = Math.max(1, Math.ceil(total / safeLimit));

  const startItem = total === 0 || currentCount === 0 ? 0 : safeOffset + 1;
  const endItem =
    total === 0 || currentCount === 0
      ? 0
      : Math.min(total, safeOffset + currentCount);

  const hasPrevious = safeOffset > 0;
  const hasNext = safeOffset + safeLimit < total;

  return (
    <nav
      aria-label="Appointments pagination"
      className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pt-2"
    >
      <p className="text-xs text-secondary-text">
        {total === 0 ? (
          "Showing 0 of 0 appointments"
        ) : (
          <>
            Showing{" "}
            <span className="font-semibold text-main-text">{startItem}</span>–
            <span className="font-semibold text-main-text">{endItem}</span> of{" "}
            <span className="font-semibold text-main-text">{total}</span>{" "}
            appointments (Page{" "}
            <span className="font-semibold text-main-text">
              {Math.min(currentPage, totalPages)}
            </span>{" "}
            of <span className="font-semibold text-main-text">{totalPages}</span>
            )
          </>
        )}
      </p>

      <div className="flex items-center gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={!hasPrevious || isLoading}
          onClick={() => onPageChange(Math.max(0, safeOffset - safeLimit))}
          aria-label="Previous page"
        >
          Previous
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={!hasNext || isLoading}
          onClick={() => onPageChange(safeOffset + safeLimit)}
          aria-label="Next page"
        >
          Next
        </Button>
      </div>
    </nav>
  );
}
