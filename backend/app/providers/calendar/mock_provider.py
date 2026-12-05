"""Deterministic in-memory MockCalendarProvider for development and automated tests (Phase 10 Step 3)."""

from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple
import uuid

from app.providers.calendar.base import (
    CalendarAuthenticationError,
    CalendarAvailabilityRequest,
    CalendarAvailabilityResult,
    CalendarBusyInterval,
    CalendarConflictError,
    CalendarCredentials,
    CalendarEventCancelRequest,
    CalendarEventCreateRequest,
    CalendarEventResult,
    CalendarEventUpdateRequest,
    CalendarInfo,
    CalendarPermissionError,
    CalendarProvider,
    CalendarRateLimitError,
    CalendarResponseError,
    CalendarTimeoutError,
    CalendarUnavailableError,
    CalendarValidationError,
    validate_tenant_match,
)

SUPPORTED_MOCK_FAILURE_MODES = (
    "auth",
    "permission",
    "conflict",
    "rate_limit",
    "timeout",
    "unavailable",
    "invalid_response",
)


class MockCalendarProvider(CalendarProvider):
    """Deterministic in-memory CalendarProvider with configurable conflict/failure simulation."""

    provider_name = "mock"

    def __init__(
        self,
        *,
        calendars: Optional[List[CalendarInfo]] = None,
        busy_intervals: Optional[List[CalendarBusyInterval]] = None,
        detect_conflicts: bool = True,
        failure_mode: Optional[str] = None,
        failure_message: Optional[str] = None,
    ) -> None:
        if failure_mode is not None and failure_mode not in SUPPORTED_MOCK_FAILURE_MODES:
            raise ValueError(
                f"Unsupported failure_mode '{failure_mode}'. Expected one of: {SUPPORTED_MOCK_FAILURE_MODES}"
            )
        self.failure_mode = failure_mode
        self.failure_message = failure_message
        self.detect_conflicts = detect_conflicts
        self._calendars: List[CalendarInfo] = list(
            calendars
            if calendars is not None
            else [
                CalendarInfo(
                    id="primary",
                    summary="Primary Business Calendar",
                    primary=True,
                    time_zone="Asia/Karachi",
                    access_role="owner",
                ),
                CalendarInfo(
                    id="consultations@group.calendar.google.com",
                    summary="Consultations",
                    primary=False,
                    time_zone="Asia/Karachi",
                    access_role="writer",
                ),
            ]
        )
        self._static_busy: List[CalendarBusyInterval] = list(busy_intervals or [])
        # Stored per (business_id, calendar_id, event_id)
        self._events: Dict[Tuple[uuid.UUID, str, str], CalendarEventResult] = {}
        self._seq: int = 0

    def _raise_if_configured_to_fail(self) -> None:
        mode = self.failure_mode
        if mode is None:
            return
        msg = self.failure_message
        if mode == "auth":
            raise CalendarAuthenticationError(
                msg or "Simulated mock calendar authentication failure.",
                provider_name=self.provider_name,
            )
        if mode == "permission":
            raise CalendarPermissionError(
                msg or "Simulated mock calendar permission failure.",
                provider_name=self.provider_name,
            )
        if mode == "conflict":
            raise CalendarConflictError(
                msg or "Simulated mock calendar slot conflict.",
                provider_name=self.provider_name,
            )
        if mode == "rate_limit":
            raise CalendarRateLimitError(
                msg or "Simulated mock calendar rate limit.",
                provider_name=self.provider_name,
                retry_after=30.0,
            )
        if mode == "timeout":
            raise CalendarTimeoutError(
                msg or "Simulated mock calendar request timeout.",
                provider_name=self.provider_name,
                timeout_seconds=8.0,
            )
        if mode == "unavailable":
            raise CalendarUnavailableError(
                msg or "Simulated mock calendar unavailability.",
                provider_name=self.provider_name,
            )
        if mode == "invalid_response":
            raise CalendarResponseError(
                msg or "Simulated mock calendar invalid response.",
                provider_name=self.provider_name,
            )

    def _active_intervals_for_calendar(
        self,
        business_id: uuid.UUID,
        calendar_id: str,
        *,
        exclude_event_id: Optional[str] = None,
    ) -> List[CalendarBusyInterval]:
        intervals = list(self._static_busy)
        for (ev_biz_id, ev_cal_id, ev_id), event in self._events.items():
            if ev_biz_id != business_id or ev_cal_id != calendar_id:
                continue
            if exclude_event_id is not None and ev_id == exclude_event_id:
                continue
            if event.status == "cancelled" or event.start_at is None or event.end_at is None:
                continue
            intervals.append(CalendarBusyInterval(start_at=event.start_at, end_at=event.end_at))
        return sorted(intervals, key=lambda item: item.start_at.astimezone(timezone.utc))

    async def list_calendars(
        self,
        credentials: CalendarCredentials,
    ) -> List[CalendarInfo]:
        self._raise_if_configured_to_fail()
        return list(self._calendars)

    async def get_availability(
        self,
        credentials: CalendarCredentials,
        request: CalendarAvailabilityRequest,
    ) -> CalendarAvailabilityResult:
        validate_tenant_match(credentials, request.business_id)
        self._raise_if_configured_to_fail()

        matching = [
            interval
            for interval in self._active_intervals_for_calendar(
                request.business_id, request.calendar_id
            )
            if interval.overlaps(request.start_at, request.end_at)
        ]
        return CalendarAvailabilityResult(
            calendar_id=request.calendar_id,
            busy_intervals=matching,
            provider=self.provider_name,
        )

    async def create_event(
        self,
        credentials: CalendarCredentials,
        request: CalendarEventCreateRequest,
    ) -> CalendarEventResult:
        validate_tenant_match(credentials, request.business_id)
        self._raise_if_configured_to_fail()

        if self.detect_conflicts:
            for busy in self._active_intervals_for_calendar(
                request.business_id, request.calendar_id
            ):
                if busy.overlaps(request.start_at, request.end_at):
                    raise CalendarConflictError(
                        "Requested time overlaps with an existing busy interval on mock calendar.",
                        provider_name=self.provider_name,
                    )

        self._seq += 1
        event_id = f"mock-evt-{self._seq:04d}"
        event = CalendarEventResult(
            event_id=event_id,
            calendar_id=request.calendar_id,
            provider=self.provider_name,
            status="confirmed",
            summary=request.summary,
            start_at=request.start_at,
            end_at=request.end_at,
            html_link=f"https://calendar.google.com/calendar/event?eid={event_id}",
        )
        self._events[(request.business_id, request.calendar_id, event_id)] = event
        return event

    async def update_event(
        self,
        credentials: CalendarCredentials,
        request: CalendarEventUpdateRequest,
    ) -> CalendarEventResult:
        validate_tenant_match(credentials, request.business_id)
        self._raise_if_configured_to_fail()

        key = (request.business_id, request.calendar_id, request.event_id)
        existing = self._events.get(key)
        if existing is None or existing.status == "cancelled":
            raise CalendarResponseError(
                "Mock calendar event was not found or has been cancelled.",
                provider_name=self.provider_name,
            )

        new_start = request.start_at if request.start_at is not None else existing.start_at
        new_end = request.end_at if request.end_at is not None else existing.end_at
        new_summary = request.summary if request.summary is not None else existing.summary

        if self.detect_conflicts and new_start is not None and new_end is not None:
            for busy in self._active_intervals_for_calendar(
                request.business_id,
                request.calendar_id,
                exclude_event_id=request.event_id,
            ):
                if busy.overlaps(new_start, new_end):
                    raise CalendarConflictError(
                        "Updated time overlaps with an existing busy interval on mock calendar.",
                        provider_name=self.provider_name,
                    )

        updated = CalendarEventResult(
            event_id=existing.event_id,
            calendar_id=existing.calendar_id,
            provider=self.provider_name,
            status="confirmed",
            summary=new_summary,
            start_at=new_start,
            end_at=new_end,
            html_link=existing.html_link,
        )
        self._events[key] = updated
        return updated

    async def cancel_event(
        self,
        credentials: CalendarCredentials,
        request: CalendarEventCancelRequest,
    ) -> CalendarEventResult:
        validate_tenant_match(credentials, request.business_id)
        self._raise_if_configured_to_fail()

        key = (request.business_id, request.calendar_id, request.event_id)
        existing = self._events.get(key)
        if existing is None:
            raise CalendarResponseError(
                "Mock calendar event was not found.",
                provider_name=self.provider_name,
            )

        cancelled = CalendarEventResult(
            event_id=existing.event_id,
            calendar_id=existing.calendar_id,
            provider=self.provider_name,
            status="cancelled",
            summary=existing.summary,
            start_at=existing.start_at,
            end_at=existing.end_at,
            html_link=existing.html_link,
        )
        self._events[key] = cancelled
        return cancelled

    def set_busy_intervals(self, intervals: List[CalendarBusyInterval]) -> None:
        self._static_busy = list(intervals)

    def clear(self) -> None:
        self._events.clear()
        self._static_busy.clear()
        self._seq = 0
