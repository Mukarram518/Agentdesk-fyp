"""Meta WhatsApp Business Cloud API provider adapter using httpx (Phase 11 Stage 2)."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import re
from typing import Any, AsyncIterator, Dict, Optional, Tuple, Union
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.core.encryption import (
    EncryptionConfigurationError,
    EncryptionOperationError,
    decrypt_secret,
)
from app.core.logging import logger
from app.providers.messaging.base import (
    MessagingAuthenticationError,
    MessagingConfigurationError,
    MessagingPermissionError,
    MessagingProvider,
    MessagingRateLimitError,
    MessagingResponseError,
    MessagingTimeoutError,
    MessagingUnavailableError,
    MessagingValidationError,
    WhatsAppCredentialValidationResult,
    WhatsAppCredentials,
    WhatsAppSendResult,
    WhatsAppSendTextRequest,
    normalize_whatsapp_recipient,
)

META_GRAPH_API_BASE_URL = "https://graph.facebook.com"
_API_VERSION_REGEX = re.compile(r"^v\d+\.\d+$")

# Meta Cloud API error codes mapped to normalized domain errors
_META_AUTH_ERROR_CODES = frozenset({190, 102})
_META_PERMISSION_ERROR_CODES = frozenset({10, 200, 131030})
_META_RATE_LIMIT_ERROR_CODES = frozenset({4, 17, 80007, 130429, 131048, 131056})


def _parse_retry_after(headers: httpx.Headers) -> Optional[float]:
    raw = headers.get("Retry-After")
    if not raw:
        return None
    try:
        parsed = float(raw.strip())
        return parsed if parsed >= 0 else None
    except ValueError:
        return None


def _extract_meta_error_metadata(
    response: httpx.Response,
) -> Tuple[Optional[int], Optional[int], Optional[str]]:
    """Extract only numeric error code/subcode and sanitized error type; never raw bodies."""
    try:
        payload = response.json()
    except Exception:
        return None, None, None
    if not isinstance(payload, dict):
        return None, None, None
    err = payload.get("error")
    if not isinstance(err, dict):
        return None, None, None

    raw_code = err.get("code")
    code = raw_code if isinstance(raw_code, int) and not isinstance(raw_code, bool) else None
    raw_subcode = err.get("error_subcode")
    subcode = (
        raw_subcode if isinstance(raw_subcode, int) and not isinstance(raw_subcode, bool) else None
    )
    raw_type = err.get("type")
    err_type: Optional[str] = None
    if isinstance(raw_type, str) and raw_type.strip():
        err_type = re.sub(r"[^a-zA-Z0-9_.-]", "", raw_type.strip())[:64] or None
    return code, subcode, err_type


class MetaWhatsAppProvider(MessagingProvider):
    """MessagingProvider implementation backed by Meta's WhatsApp Business Cloud API."""

    provider_name = "meta"

    def __init__(
        self,
        *,
        api_version: str = "v27.0",
        timeout_seconds: float = 10.0,
        encryption_key: Optional[Union[str, SecretStr, bytes]] = None,
        api_base_url: str = META_GRAPH_API_BASE_URL,
        http_client: Optional[httpx.AsyncClient] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        if not isinstance(api_version, str) or not _API_VERSION_REGEX.fullmatch(api_version.strip()):
            raise MessagingConfigurationError(
                "WHATSAPP_API_VERSION must be in format 'v<major>.<minor>' (e.g. 'v27.0').",
                provider_name=self.provider_name,
            )
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or timeout_seconds <= 0
            or timeout_seconds > 60
        ):
            raise MessagingConfigurationError(
                "WHATSAPP_TIMEOUT_SECONDS must be greater than 0 and at most 60.",
                provider_name=self.provider_name,
            )

        self._api_version = api_version.strip()
        self._timeout_seconds = float(timeout_seconds)
        self._encryption_key = encryption_key
        self._api_base_url = api_base_url.rstrip("/")
        self._external_http_client = http_client
        self._transport = transport

    @asynccontextmanager
    async def _client_session(self) -> AsyncIterator[httpx.AsyncClient]:
        if self._external_http_client is not None:
            yield self._external_http_client
            return

        client_kwargs: Dict[str, Any] = {"timeout": self._timeout_seconds}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        async with httpx.AsyncClient(**client_kwargs) as client:
            yield client

    def _decrypt_access_token(self, credentials: WhatsAppCredentials) -> str:
        try:
            return decrypt_secret(
                credentials.encrypted_access_token,
                business_id=credentials.business_id,
                encryption_key=self._encryption_key,
            )
        except EncryptionConfigurationError as exc:
            logger.error(
                "WhatsApp encryption key misconfigured for business_id=%s",
                credentials.business_id,
            )
            raise MessagingConfigurationError(
                "Server encryption key is not configured for WhatsApp credentials.",
                provider_name=self.provider_name,
            ) from exc
        except EncryptionOperationError as exc:
            logger.warning(
                "Rejected invalid or cross-tenant WhatsApp access token for business_id=%s",
                credentials.business_id,
            )
            raise MessagingAuthenticationError(
                "Stored WhatsApp credentials could not be authenticated.",
                provider_name=self.provider_name,
            ) from exc

    async def validate_credentials(
        self,
        credentials: WhatsAppCredentials,
        *,
        expected_display_phone_number: Optional[str] = None,
    ) -> WhatsAppCredentialValidationResult:
        """Verify tenant credentials via read-only Meta Graph API GET without sending a message."""
        await super().validate_credentials(
            credentials,
            expected_display_phone_number=expected_display_phone_number,
        )
        access_token = self._decrypt_access_token(credentials)
        phone_number_id = credentials.phone_number_id.strip()
        encoded_phone_id = quote(phone_number_id, safe="")
        url = f"{self._api_base_url}/{self._api_version}/{encoded_phone_id}"

        headers = {
            "Authorization": f"Bearer {access_token}",
        }
        params = {
            "fields": "id,display_phone_number,verified_name",
        }

        try:
            async with self._client_session() as client:
                response = await client.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=self._timeout_seconds,
                )
        except httpx.TimeoutException as exc:
            logger.warning(
                "Meta WhatsApp credential verification timed out after %.1fs business_id=%s phone_number_id=%s",
                self._timeout_seconds,
                credentials.business_id,
                phone_number_id,
            )
            raise MessagingTimeoutError(
                "WhatsApp Cloud API credential check timed out.",
                provider_name=self.provider_name,
                timeout_seconds=self._timeout_seconds,
            ) from exc
        except httpx.RequestError as exc:
            logger.warning(
                "Meta WhatsApp credential verification network error error_type=%s business_id=%s phone_number_id=%s",
                type(exc).__name__,
                credentials.business_id,
                phone_number_id,
            )
            raise MessagingUnavailableError(
                "Unable to reach WhatsApp Cloud API to verify credentials.",
                provider_name=self.provider_name,
            ) from exc

        if not (200 <= response.status_code < 300):
            raise self._map_validation_http_error(
                response,
                business_id=credentials.business_id,
                phone_number_id=phone_number_id,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise MessagingResponseError(
                "WhatsApp Cloud API returned non-JSON response during credential validation.",
                provider_name=self.provider_name,
                error_code="invalid_validation_json",
            ) from exc

        if not isinstance(data, dict):
            raise MessagingResponseError(
                "WhatsApp Cloud API returned an unexpected payload during credential validation.",
                provider_name=self.provider_name,
                error_code="invalid_validation_payload",
            )

        raw_id = data.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise MessagingResponseError(
                "WhatsApp Cloud API did not return a phone number identity.",
                provider_name=self.provider_name,
                error_code="missing_phone_number_id",
            )
        returned_id = raw_id.strip()
        if returned_id != phone_number_id:
            logger.warning(
                "Meta WhatsApp credential check returned mismatched phone_number_id business_id=%s expected=%s",
                credentials.business_id,
                phone_number_id,
            )
            raise MessagingValidationError(
                "Meta Graph API returned a mismatched WhatsApp phone_number_id.",
                provider_name=self.provider_name,
            )

        raw_display = data.get("display_phone_number")
        returned_display = (
            raw_display.strip()[:32]
            if isinstance(raw_display, str) and raw_display.strip()
            else None
        )
        raw_verified_name = data.get("verified_name")
        verified_name = (
            raw_verified_name.strip()[:255]
            if isinstance(raw_verified_name, str) and raw_verified_name.strip()
            else None
        )

        if expected_display_phone_number and returned_display:
            expected_digits = normalize_whatsapp_recipient(expected_display_phone_number)
            try:
                actual_digits = normalize_whatsapp_recipient(returned_display)
            except MessagingValidationError:
                actual_digits = None
            if actual_digits is not None and actual_digits != expected_digits:
                logger.warning(
                    "Meta WhatsApp credential check display_phone_number mismatch business_id=%s phone_number_id=%s",
                    credentials.business_id,
                    phone_number_id,
                )
                raise MessagingValidationError(
                    "Provided display_phone_number does not match the Meta WhatsApp phone number record.",
                    provider_name=self.provider_name,
                )

        return WhatsAppCredentialValidationResult(
            provider=self.provider_name,
            phone_number_id=returned_id,
            display_phone_number=returned_display or expected_display_phone_number,
            verified_name=verified_name,
        )

    def _map_validation_http_error(
        self,
        response: httpx.Response,
        *,
        business_id: Any,
        phone_number_id: str,
    ) -> Exception:
        status_code = response.status_code
        meta_code, meta_subcode, meta_type = _extract_meta_error_metadata(response)
        logger.warning(
            "Meta WhatsApp credential check failed status=%s meta_code=%s meta_subcode=%s "
            "meta_type=%s business_id=%s phone_number_id=%s",
            status_code,
            meta_code,
            meta_subcode,
            meta_type,
            business_id,
            phone_number_id,
        )

        if status_code == 401 or meta_code in _META_AUTH_ERROR_CODES:
            return MessagingAuthenticationError(
                "WhatsApp access token was rejected or has expired.",
                provider_name=self.provider_name,
                error_code=f"meta_{meta_code}" if meta_code is not None else "unauthorized",
            )

        if status_code == 429 or meta_code in _META_RATE_LIMIT_ERROR_CODES:
            return MessagingRateLimitError(
                "WhatsApp Cloud API rate limit exceeded. Please retry shortly.",
                provider_name=self.provider_name,
                retry_after=_parse_retry_after(response.headers),
                error_code=f"meta_{meta_code}" if meta_code is not None else "rate_limited",
                is_retryable=True,
                is_ambiguous=False,
            )

        if status_code == 403 or meta_code in _META_PERMISSION_ERROR_CODES:
            return MessagingPermissionError(
                "WhatsApp access token lacks permission for this phone_number_id.",
                provider_name=self.provider_name,
                error_code=f"meta_{meta_code}" if meta_code is not None else "permission_denied",
            )

        if status_code in (400, 404) or meta_code == 100:
            return MessagingValidationError(
                "Invalid or inaccessible WhatsApp phone_number_id.",
                provider_name=self.provider_name,
            )

        if 500 <= status_code < 600:
            return MessagingUnavailableError(
                f"WhatsApp Cloud API temporarily unavailable (HTTP {status_code}).",
                provider_name=self.provider_name,
                error_code=f"http_{status_code}",
            )

        return MessagingResponseError(
            f"WhatsApp Cloud API rejected credential validation (HTTP {status_code}).",
            provider_name=self.provider_name,
            error_code=f"meta_{meta_code}" if meta_code is not None else f"http_{status_code}",
        )

    def _map_http_error(
        self,
        response: httpx.Response,
        *,
        business_id: Any,
        phone_number_id: str,
    ) -> Exception:
        status_code = response.status_code
        meta_code, meta_subcode, meta_type = _extract_meta_error_metadata(response)
        logger.warning(
            "Meta WhatsApp API rejected send status=%s meta_code=%s meta_subcode=%s "
            "meta_type=%s business_id=%s phone_number_id=%s",
            status_code,
            meta_code,
            meta_subcode,
            meta_type,
            business_id,
            phone_number_id,
        )

        if status_code == 401 or meta_code in _META_AUTH_ERROR_CODES:
            return MessagingAuthenticationError(
                "WhatsApp access token was rejected or has expired.",
                provider_name=self.provider_name,
                error_code=f"meta_{meta_code}" if meta_code is not None else "unauthorized",
            )

        if status_code == 429 or meta_code in _META_RATE_LIMIT_ERROR_CODES:
            return MessagingRateLimitError(
                "WhatsApp Cloud API rate limit exceeded.",
                provider_name=self.provider_name,
                retry_after=_parse_retry_after(response.headers),
                error_code=f"meta_{meta_code}" if meta_code is not None else "rate_limited",
                is_retryable=True,
                is_ambiguous=False,
            )

        if status_code == 403 or meta_code in _META_PERMISSION_ERROR_CODES:
            return MessagingPermissionError(
                "WhatsApp Business account lacks permission for this recipient or number.",
                provider_name=self.provider_name,
                error_code=f"meta_{meta_code}" if meta_code is not None else "permission_denied",
            )

        if 500 <= status_code < 600:
            return MessagingUnavailableError(
                f"WhatsApp Cloud API temporarily unavailable (HTTP {status_code}).",
                provider_name=self.provider_name,
                error_code=f"http_{status_code}",
                is_retryable=False,
                is_ambiguous=True,
            )

        code_label = f"meta_{meta_code}" if meta_code is not None else f"http_{status_code}"
        return MessagingResponseError(
            f"WhatsApp Cloud API request failed (HTTP {status_code}, code={meta_code}).",
            provider_name=self.provider_name,
            error_code=code_label,
            is_retryable=False,
            is_ambiguous=False,
        )

    async def send_text(self, request: WhatsAppSendTextRequest) -> WhatsAppSendResult:
        if not isinstance(request, WhatsAppSendTextRequest):
            raise MessagingValidationError(
                "request must be a WhatsAppSendTextRequest instance.",
                provider_name=self.provider_name,
            )

        access_token = self._decrypt_access_token(request.credentials)
        phone_number_id = request.credentials.phone_number_id.strip()
        encoded_phone_id = quote(phone_number_id, safe="")
        url = f"{self._api_base_url}/{self._api_version}/{encoded_phone_id}/messages"

        payload: Dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": request.recipient_phone,
            "type": "text",
            "text": {
                "preview_url": request.preview_url,
                "body": request.text_body,
            },
        }
        if request.reply_to_message_id is not None:
            payload["context"] = {"message_id": request.reply_to_message_id}

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }

        try:
            async with self._client_session() as client:
                response = await client.post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=self._timeout_seconds,
                )
        except (httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            logger.warning(
                "Meta WhatsApp API pre-submission timeout (%s) after %.1fs business_id=%s phone_number_id=%s",
                type(exc).__name__,
                self._timeout_seconds,
                request.credentials.business_id,
                phone_number_id,
            )
            raise MessagingTimeoutError(
                "WhatsApp Cloud API connection attempt timed out before submission.",
                provider_name=self.provider_name,
                timeout_seconds=self._timeout_seconds,
                error_code=type(exc).__name__.lower(),
                is_retryable=True,
                is_ambiguous=False,
            ) from exc
        except httpx.TimeoutException as exc:
            logger.warning(
                "Meta WhatsApp API ambiguous timeout (%s) after %.1fs business_id=%s phone_number_id=%s",
                type(exc).__name__,
                self._timeout_seconds,
                request.credentials.business_id,
                phone_number_id,
            )
            raise MessagingTimeoutError(
                "WhatsApp Cloud API send request timed out with ambiguous delivery outcome.",
                provider_name=self.provider_name,
                timeout_seconds=self._timeout_seconds,
                error_code="ambiguous_timeout",
                is_retryable=False,
                is_ambiguous=True,
            ) from exc
        except httpx.ConnectError as exc:
            logger.warning(
                "Meta WhatsApp API connection failed before submission business_id=%s phone_number_id=%s",
                request.credentials.business_id,
                phone_number_id,
            )
            raise MessagingUnavailableError(
                "Unable to establish connection to WhatsApp Cloud API.",
                provider_name=self.provider_name,
                error_code="connect_error",
                is_retryable=True,
                is_ambiguous=False,
            ) from exc
        except httpx.RequestError as exc:
            logger.warning(
                "Meta WhatsApp API ambiguous transport error error_type=%s business_id=%s phone_number_id=%s",
                type(exc).__name__,
                request.credentials.business_id,
                phone_number_id,
            )
            raise MessagingUnavailableError(
                "WhatsApp Cloud API connection dropped with ambiguous delivery outcome.",
                provider_name=self.provider_name,
                error_code=f"ambiguous_{type(exc).__name__}"[:64],
                is_retryable=False,
                is_ambiguous=True,
            ) from exc

        if not (200 <= response.status_code < 300):
            raise self._map_http_error(
                response,
                business_id=request.credentials.business_id,
                phone_number_id=phone_number_id,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise MessagingResponseError(
                "WhatsApp Cloud API returned non-JSON response after HTTP 2xx.",
                provider_name=self.provider_name,
                error_code="malformed_success_json",
                is_retryable=False,
                is_ambiguous=True,
            ) from exc

        if not isinstance(data, dict):
            raise MessagingResponseError(
                "WhatsApp Cloud API returned an unexpected payload after HTTP 2xx.",
                provider_name=self.provider_name,
                error_code="malformed_success_payload",
                is_retryable=False,
                is_ambiguous=True,
            )

        messages = data.get("messages")
        if (
            not isinstance(messages, list)
            or not messages
            or not isinstance(messages[0], dict)
            or not isinstance(messages[0].get("id"), str)
            or not messages[0]["id"].strip()
        ):
            raise MessagingResponseError(
                "WhatsApp Cloud API 2xx response omitted messages[0].id.",
                provider_name=self.provider_name,
                error_code="missing_wamid_after_2xx",
                is_retryable=False,
                is_ambiguous=True,
            )

        wamid = messages[0]["id"].strip()
        return WhatsAppSendResult(
            provider=self.provider_name,
            message_id=wamid,
            recipient_phone=request.recipient_phone,
            phone_number_id=phone_number_id,
            sent_at=datetime.now(timezone.utc),
        )
