"""Rate limiting protection across authentication, tenant, and public endpoints."""

from collections import OrderedDict
import hashlib
import ipaddress
import time
from typing import List, Literal, Optional, Sequence, Tuple
import uuid
from fastapi import Request, HTTPException, status
from starlette.requests import HTTPConnection
from redis.exceptions import RedisError
from app.core.config import get_settings
from app.core.logging import logger
from app.core.redis import get_redis_client
from app.core.widget_auth import normalize_origin

settings = get_settings()

MAX_IN_MEMORY_RATE_LIMIT_KEYS: int = 4096

# Bounded LRU fallback cache (only used when callers explicitly opt into fail_closed=False)
_IN_MEMORY_RATE_LIMITS: "OrderedDict[str, List[float]]" = OrderedDict()


async def reset_rate_limits() -> None:
    """Clears in-memory and Redis rate limits (primarily for testing)."""
    _IN_MEMORY_RATE_LIMITS.clear()
    try:
        redis_client = get_redis_client()
        if redis_client:
            keys = await redis_client.keys("rate_limit:*")
            if keys:
                await redis_client.delete(*keys)
    except Exception:
        pass


def _hash_rate_limit_identifier(raw_value: str) -> str:
    """Hashes PII such as login email before using it in Redis rate-limit keys."""
    normalized = (raw_value or "").strip().lower().encode("utf-8")
    return hashlib.sha256(normalized).hexdigest()


def _check_bounded_in_memory_rate_limit(
    key: str,
    max_requests: int,
    window_seconds: int,
) -> None:
    """Bounded LRU in-memory sliding-window fallback preserving finite memory."""
    now = time.time()
    cutoff = now - window_seconds

    stale_keys = [
        existing_key
        for existing_key, ts_list in _IN_MEMORY_RATE_LIMITS.items()
        if not any(t > cutoff for t in ts_list)
    ]
    for existing_key in stale_keys:
        _IN_MEMORY_RATE_LIMITS.pop(existing_key, None)

    valid_timestamps = [t for t in _IN_MEMORY_RATE_LIMITS.get(key, []) if t > cutoff]
    if len(valid_timestamps) >= max_requests:
        oldest = min(valid_timestamps) if valid_timestamps else now
        retry_after = max(1, int((oldest + window_seconds) - now) + 1)
        _IN_MEMORY_RATE_LIMITS[key] = valid_timestamps
        _IN_MEMORY_RATE_LIMITS.move_to_end(key)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many attempts. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    valid_timestamps.append(now)
    if key not in _IN_MEMORY_RATE_LIMITS and len(_IN_MEMORY_RATE_LIMITS) >= MAX_IN_MEMORY_RATE_LIMIT_KEYS:
        _IN_MEMORY_RATE_LIMITS.popitem(last=False)
    _IN_MEMORY_RATE_LIMITS[key] = valid_timestamps
    _IN_MEMORY_RATE_LIMITS.move_to_end(key)


async def check_rate_limit(
    key: str,
    max_requests: int,
    window_seconds: int = 60,
    *,
    fail_closed: bool = True,
    redis_client: Optional[object] = None,
) -> None:
    """Checks an atomic Redis rate limit for `key` (failing closed by default)."""
    if fail_closed:
        await _enforce_atomic_redis_limits(
            rules=[(f"rate_limit:{key}", max_requests, window_seconds)],
            rate_limit_detail="Too many attempts. Please try again later.",
            unavailable_detail="Authentication rate-limit service temporarily unavailable. Please retry shortly.",
            config_error_detail="Rate-limit configuration is invalid.",
            redis_client=redis_client,
        )
        return

    try:
        await _enforce_atomic_redis_limits(
            rules=[(f"rate_limit:{key}", max_requests, window_seconds)],
            rate_limit_detail="Too many attempts. Please try again later.",
            unavailable_detail="Rate-limit service temporarily unavailable.",
            config_error_detail="Rate-limit configuration is invalid.",
            redis_client=redis_client,
        )
        return
    except HTTPException as exc:
        if exc.status_code != status.HTTP_503_SERVICE_UNAVAILABLE:
            raise
        logger.warning("Redis rate limiter unavailable, using bounded memory fallback key=%s", key)
        _check_bounded_in_memory_rate_limit(key, max_requests, window_seconds)


def get_client_ip(request: Request) -> str:
    """Extracts client IP safely honoring TRUSTED_PROXY_IPS."""
    return get_trusted_client_ip(request)


async def enforce_login_rate_limit(
    request: Request,
    email: str,
    redis_client: Optional[object] = None,
) -> None:
    """Atomically enforces both trusted-IP and per-account login throttling in Redis."""
    current_settings = get_settings()
    client_ip = get_trusted_client_ip(
        request, trusted_proxies=current_settings.TRUSTED_PROXY_IPS
    )
    email_hash = _hash_rate_limit_identifier(email)
    window = current_settings.AUTH_RATE_LIMIT_WINDOW_SECONDS

    rules: List[Tuple[str, int, int]] = [
        (
            f"rate_limit:auth:login:ip:{client_ip}",
            current_settings.AUTH_RATE_LIMIT_LOGIN,
            window,
        ),
        (
            f"rate_limit:auth:login:account:{email_hash}",
            current_settings.AUTH_RATE_LIMIT_LOGIN_ACCOUNT,
            window,
        ),
    ]

    await _enforce_atomic_redis_limits(
        rules=rules,
        rate_limit_detail="Too many attempts. Please try again later.",
        unavailable_detail="Authentication service temporarily unavailable. Please retry shortly.",
        config_error_detail="Login rate-limit configuration is invalid.",
        redis_client=redis_client,
    )


async def rate_limit_login(request: Request) -> None:
    """IP-only rate limit dependency for login route when called directly."""
    current_settings = get_settings()
    client_ip = get_trusted_client_ip(
        request, trusted_proxies=current_settings.TRUSTED_PROXY_IPS
    )
    await check_rate_limit(
        f"auth:login:ip:{client_ip}",
        max_requests=current_settings.AUTH_RATE_LIMIT_LOGIN,
        window_seconds=current_settings.AUTH_RATE_LIMIT_WINDOW_SECONDS,
        fail_closed=True,
    )


async def rate_limit_register(request: Request) -> None:
    """Atomic, proxy-safe Redis rate limit dependency for registration endpoint."""
    current_settings = get_settings()
    client_ip = get_trusted_client_ip(
        request, trusted_proxies=current_settings.TRUSTED_PROXY_IPS
    )
    await check_rate_limit(
        f"auth:register:ip:{client_ip}",
        max_requests=current_settings.AUTH_RATE_LIMIT_REGISTER,
        window_seconds=current_settings.AUTH_RATE_LIMIT_WINDOW_SECONDS,
        fail_closed=True,
    )


async def enforce_oauth_rate_limit(
    request: Request,
    *,
    scope: str = "google_auth",
    max_requests: Optional[int] = None,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis IP rate limits on OAuth initiation and callback routes."""
    current_settings = get_settings()
    client_ip = get_trusted_client_ip(
        request, trusted_proxies=current_settings.TRUSTED_PROXY_IPS
    )
    limit = (
        max_requests
        if max_requests is not None
        else current_settings.AUTH_RATE_LIMIT_OAUTH_IP
    )
    window = current_settings.AUTH_RATE_LIMIT_WINDOW_SECONDS

    await _enforce_atomic_redis_limits(
        rules=[(f"rate_limit:oauth:{scope}:ip:{client_ip}", limit, window)],
        rate_limit_detail="Too many authentication attempts. Please try again later.",
        unavailable_detail="Authentication service temporarily unavailable. Please retry shortly.",
        config_error_detail="OAuth rate-limit configuration is invalid.",
        redis_client=redis_client,
    )


async def _enforce_ip_and_optional_account_auth_limit(
    request: Request,
    *,
    scope: str,
    ip_limit: int,
    account_limit: Optional[int] = None,
    identifier: Optional[str] = None,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis IP and optional hashed-account rate limits for auth actions."""
    current_settings = get_settings()
    client_ip = get_trusted_client_ip(
        request, trusted_proxies=current_settings.TRUSTED_PROXY_IPS
    )
    window = current_settings.AUTH_RATE_LIMIT_WINDOW_SECONDS

    rules: List[Tuple[str, int, int]] = [
        (f"rate_limit:auth:{scope}:ip:{client_ip}", ip_limit, window)
    ]
    if identifier and account_limit is not None:
        ident_hash = _hash_rate_limit_identifier(identifier)
        rules.append((f"rate_limit:auth:{scope}:account:{ident_hash}", account_limit, window))

    await _enforce_atomic_redis_limits(
        rules=rules,
        rate_limit_detail="Too many attempts. Please try again later.",
        unavailable_detail="Authentication service temporarily unavailable. Please retry shortly.",
        config_error_detail=f"{scope} rate-limit configuration is invalid.",
        redis_client=redis_client,
    )


async def enforce_verify_email_rate_limit(
    request: Request,
    identifier: Optional[str] = None,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces IP + optional account rate limits for email verification code submission."""
    current_settings = get_settings()
    await _enforce_ip_and_optional_account_auth_limit(
        request,
        scope="verify_email",
        ip_limit=current_settings.AUTH_RATE_LIMIT_VERIFY_EMAIL_IP,
        account_limit=current_settings.AUTH_RATE_LIMIT_VERIFY_EMAIL_ACCOUNT,
        identifier=identifier,
        redis_client=redis_client,
    )


async def enforce_resend_verification_rate_limit(
    request: Request,
    identifier: Optional[str] = None,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces IP + optional account rate limits for resending signup verification emails."""
    current_settings = get_settings()
    await _enforce_ip_and_optional_account_auth_limit(
        request,
        scope="resend_verification",
        ip_limit=current_settings.AUTH_RATE_LIMIT_RESEND_VERIFICATION_IP,
        account_limit=current_settings.AUTH_RATE_LIMIT_RESEND_VERIFICATION_ACCOUNT,
        identifier=identifier,
        redis_client=redis_client,
    )


async def enforce_forgot_password_rate_limit(
    request: Request,
    email: str,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces IP + account rate limits for password reset requests."""
    current_settings = get_settings()
    await _enforce_ip_and_optional_account_auth_limit(
        request,
        scope="forgot_password",
        ip_limit=current_settings.AUTH_RATE_LIMIT_FORGOT_PASSWORD_IP,
        account_limit=current_settings.AUTH_RATE_LIMIT_FORGOT_PASSWORD_ACCOUNT,
        identifier=email,
        redis_client=redis_client,
    )


async def enforce_reset_password_rate_limit(
    request: Request,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces IP rate limits for password reset token validation and submission."""
    current_settings = get_settings()
    await _enforce_ip_and_optional_account_auth_limit(
        request,
        scope="reset_password",
        ip_limit=current_settings.AUTH_RATE_LIMIT_RESET_PASSWORD_IP,
        redis_client=redis_client,
    )


# =====================================================================
# Public Widget Session Rate Limiting (Phase 7A.2.3)
# =====================================================================

# Atomic fixed-window check-and-increment across both client IP and public_widget_id.
# KEYS[1] = IP counter key, KEYS[2] = widget counter key
# ARGV[1] = ip_limit, ARGV[2] = widget_limit, ARGV[3] = window_seconds
# Returns {allowed (1|0), limit_kind (0=ok, 1=ip, 2=widget), retry_after_seconds}.
WIDGET_SESSION_RATE_LIMIT_LUA = """
local ip_key = KEYS[1]
local widget_key = KEYS[2]
local ip_limit = tonumber(ARGV[1])
local widget_limit = tonumber(ARGV[2])
local window = tonumber(ARGV[3])

local ip_count = tonumber(redis.call("GET", ip_key) or "0")
if ip_count >= ip_limit then
    local ttl = redis.call("TTL", ip_key)
    if ttl < 1 then ttl = window end
    return {0, 1, ttl}
end

local widget_count = tonumber(redis.call("GET", widget_key) or "0")
if widget_count >= widget_limit then
    local ttl = redis.call("TTL", widget_key)
    if ttl < 1 then ttl = window end
    return {0, 2, ttl}
end

local new_ip = redis.call("INCR", ip_key)
if new_ip == 1 or redis.call("TTL", ip_key) < 0 then
    redis.call("EXPIRE", ip_key, window)
end

local new_widget = redis.call("INCR", widget_key)
if new_widget == 1 or redis.call("TTL", widget_key) < 0 then
    redis.call("EXPIRE", widget_key, window)
end

return {1, 0, 0}
"""


def _is_trusted_proxy(candidate_ip: str, trusted_proxies: Sequence[str]) -> bool:
    """Returns True if candidate_ip falls within any configured trusted proxy IP or CIDR."""
    if not trusted_proxies:
        return False
    try:
        addr = ipaddress.ip_address(candidate_ip)
    except ValueError:
        return False

    for entry in trusted_proxies:
        if not entry or not isinstance(entry, str):
            continue
        try:
            network = ipaddress.ip_network(entry.strip(), strict=False)
            if addr in network:
                return True
        except ValueError:
            continue
    return False


def get_trusted_client_ip(
    request: HTTPConnection,
    trusted_proxies: Optional[Sequence[str]] = None,
) -> str:
    """Extracts client IP safely without trusting arbitrary X-Forwarded-For headers.

    Security rules:
    - Uses request.client.host by default.
    - Only inspects X-Forwarded-For when an explicit TRUSTED_PROXY_IPS policy is
      configured AND the direct TCP peer (request.client.host) matches a trusted proxy.
    - Walks X-Forwarded-For from right to left to find the first untrusted valid IP,
      preventing client-controlled left-side spoofing.
    """
    direct_raw = request.client.host if (request.client and request.client.host) else ""
    direct_ip = direct_raw.strip() if isinstance(direct_raw, str) else ""
    if not direct_ip:
        return "unknown"

    try:
        direct_ip = str(ipaddress.ip_address(direct_ip))
    except ValueError:
        pass

    configured_proxies = (
        trusted_proxies if trusted_proxies is not None else get_settings().TRUSTED_PROXY_IPS
    )
    if not configured_proxies or not _is_trusted_proxy(direct_ip, configured_proxies):
        return direct_ip

    forwarded_header = request.headers.get("X-Forwarded-For")
    if forwarded_header is None and hasattr(request.headers, "items"):
        for k, v in request.headers.items():
            if isinstance(k, str) and k.lower() == "x-forwarded-for":
                forwarded_header = v
                break

    if not forwarded_header or not isinstance(forwarded_header, str):
        return direct_ip

    hops = [part.strip() for part in forwarded_header.split(",") if part.strip()]
    for hop in reversed(hops):
        try:
            canonical_hop = str(ipaddress.ip_address(hop))
        except ValueError:
            return direct_ip
        if not _is_trusted_proxy(canonical_hop, configured_proxies):
            return canonical_hop

    return direct_ip


async def enforce_public_widget_session_rate_limit(
    request: Request,
    public_widget_id: uuid.UUID,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis rate limits per client IP and per public_widget_id.

    Security guarantees:
    - Fixed-window counters keyed by normalized client IP and public_widget_id.
    - Atomic Lua check-and-increment with atomic TTL expiration.
    - Never trusts arbitrary X-Forwarded-For headers.
    - Fails closed with sanitized HTTP 503 if Redis is unavailable (no memory fallback).
    - Returns HTTP 429 with Retry-After header when either limit is exceeded.
    """
    current_settings = get_settings()
    ip_limit = current_settings.WIDGET_SESSION_RATE_LIMIT_IP
    widget_limit = current_settings.WIDGET_SESSION_RATE_LIMIT_WIDGET
    window_seconds = current_settings.WIDGET_SESSION_RATE_LIMIT_WINDOW_SECONDS

    if ip_limit <= 0 or widget_limit <= 0 or window_seconds <= 0:
        logger.error("Invalid public widget session rate-limit configuration detected.")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Widget session rate-limit configuration is invalid.",
        )

    client_ip = get_trusted_client_ip(request, trusted_proxies=current_settings.TRUSTED_PROXY_IPS)
    ip_key = f"rate_limit:widget_session:ip:{client_ip}"
    widget_key = f"rate_limit:widget_session:widget:{public_widget_id}"

    try:
        client = redis_client if redis_client is not None else get_redis_client()
        if client is None:
            raise RedisError("Redis client is not initialized.")

        result = await client.eval(
            WIDGET_SESSION_RATE_LIMIT_LUA,
            2,
            ip_key,
            widget_key,
            ip_limit,
            widget_limit,
            window_seconds,
        )
        if not isinstance(result, (list, tuple)) or len(result) < 3:
            raise RedisError("Unexpected response from Redis rate-limit script.")
        allowed = int(result[0])
        retry_after = max(1, int(result[2]) if int(result[2]) > 0 else window_seconds)
    except HTTPException:
        raise
    except (RedisError, OSError, TimeoutError, ValueError, TypeError) as exc:
        logger.error(f"Redis unavailable during public widget session rate limiting: {exc}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Widget session service temporarily unavailable. Please retry shortly.",
            headers={"Retry-After": "5"},
        ) from exc
    except Exception as exc:
        logger.error(f"Unexpected Redis failure during public widget session rate limiting: {exc}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Widget session service temporarily unavailable. Please retry shortly.",
            headers={"Retry-After": "5"},
        ) from exc

    if allowed != 1:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many widget session requests. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )


# =====================================================================
# Chat Message & Preview Token Rate Limiting (Phase 7A.3.1)
# =====================================================================

# Generic atomic multi-dimension fixed-window rate limiter.
# Checks ALL keys against their limits before incrementing ANY counter.
# KEYS[1..N] = Redis keys
# ARGV[1..2N] = pairs (limit_i, window_seconds_i) for i = 1..N
# Returns {allowed (1|0), violated_key_index (1-based or 0), retry_after_seconds}.
MULTI_WINDOW_RATE_LIMIT_LUA = """
local n = #KEYS
for i = 1, n do
    local limit = tonumber(ARGV[(i - 1) * 2 + 1])
    local window = tonumber(ARGV[(i - 1) * 2 + 2])
    local count = tonumber(redis.call("GET", KEYS[i]) or "0")
    if count >= limit then
        local ttl = redis.call("TTL", KEYS[i])
        if ttl < 1 then ttl = window end
        return {0, i, ttl}
    end
end

for i = 1, n do
    local window = tonumber(ARGV[(i - 1) * 2 + 2])
    local next_count = redis.call("INCR", KEYS[i])
    if next_count == 1 or redis.call("TTL", KEYS[i]) < 0 then
        redis.call("EXPIRE", KEYS[i], window)
    end
end

return {1, 0, 0}
"""


async def _enforce_atomic_redis_limits(
    rules: Sequence[Tuple[str, int, int]],
    rate_limit_detail: str,
    unavailable_detail: str,
    config_error_detail: str,
    redis_client: Optional[object] = None,
) -> None:
    """Evaluates all (key, limit, window_seconds) rules atomically in a single Redis Lua script."""
    if not rules:
        return

    keys: List[str] = []
    args: List[int] = []
    max_window = 1
    for redis_key, limit, window_seconds in rules:
        if (
            type(limit) is not int
            or limit <= 0
            or type(window_seconds) is not int
            or window_seconds <= 0
        ):
            logger.error(config_error_detail)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=config_error_detail,
            )
        keys.append(redis_key)
        args.extend([limit, window_seconds])
        if window_seconds > max_window:
            max_window = window_seconds

    try:
        client = redis_client if redis_client is not None else get_redis_client()
        if client is None:
            raise RedisError("Redis client is not initialized.")

        result = await client.eval(
            MULTI_WINDOW_RATE_LIMIT_LUA,
            len(keys),
            *keys,
            *args,
        )
        if not isinstance(result, (list, tuple)) or len(result) < 3:
            raise RedisError("Unexpected response from Redis rate-limit script.")
        allowed = int(result[0])
        retry_after = max(1, int(result[2]) if int(result[2]) > 0 else max_window)
    except HTTPException:
        raise
    except (RedisError, OSError, TimeoutError, ValueError, TypeError) as exc:
        logger.error(f"Redis unavailable during rate limiting: {exc}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=unavailable_detail,
            headers={"Retry-After": "5"},
        ) from exc
    except Exception as exc:
        logger.error(f"Unexpected Redis failure during rate limiting: {exc}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=unavailable_detail,
            headers={"Retry-After": "5"},
        ) from exc

    if allowed != 1:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=rate_limit_detail,
            headers={"Retry-After": str(retry_after)},
        )


async def enforce_chat_message_rate_limit(
    request: Request,
    business_id: uuid.UUID,
    is_preview: bool = False,
    origin: Optional[str] = None,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic multi-dimension Redis rate limits on POST /api/v1/chat/messages.

    Dimensions:
    - Always: IP burst (5/10s), IP sustained (20/60s), and verified business sustained (120/60s).
    - Public tokens (is_preview=False): also enforces verified public origin sustained (60/60s).
    - Preview tokens (is_preview=True): skips the public-origin bucket.

    Fails closed with sanitized HTTP 503 if Redis is unavailable.
    """
    current_settings = get_settings()
    client_ip = get_trusted_client_ip(
        request, trusted_proxies=current_settings.TRUSTED_PROXY_IPS
    )

    burst_window = current_settings.CHAT_RATE_LIMIT_BURST_WINDOW_SECONDS
    sustained_window = current_settings.CHAT_RATE_LIMIT_WINDOW_SECONDS

    rules: List[Tuple[str, int, int]] = [
        (
            f"rate_limit:chat_msg:ip_burst:{client_ip}",
            current_settings.CHAT_RATE_LIMIT_IP_BURST,
            burst_window,
        ),
        (
            f"rate_limit:chat_msg:ip:{client_ip}",
            current_settings.CHAT_RATE_LIMIT_IP_SUSTAINED,
            sustained_window,
        ),
        (
            f"rate_limit:chat_msg:biz:{business_id}",
            current_settings.CHAT_RATE_LIMIT_BUSINESS_SUSTAINED,
            sustained_window,
        ),
    ]

    if not is_preview:
        normalized_origin = normalize_origin(origin)
        if not normalized_origin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Missing or invalid request origin header.",
            )
        rules.append(
            (
                f"rate_limit:chat_msg:origin:{business_id}:{normalized_origin}",
                current_settings.CHAT_RATE_LIMIT_ORIGIN_SUSTAINED,
                sustained_window,
            )
        )

    await _enforce_atomic_redis_limits(
        rules=rules,
        rate_limit_detail="Too many chat requests. Please try again later.",
        unavailable_detail="Chat service temporarily unavailable. Please retry shortly.",
        config_error_detail="Chat message rate-limit configuration is invalid.",
        redis_client=redis_client,
    )


async def enforce_preview_token_rate_limit(
    request: Request,
    user_id: uuid.UUID,
    business_id: uuid.UUID,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis rate limits on POST /api/v1/chat/preview-token.

    Dimensions (60s window defaults):
    - Client IP (15/60s)
    - Authenticated user (10/60s)
    - Verified business (30/60s)

    Fails closed with sanitized HTTP 503 if Redis is unavailable.
    """
    current_settings = get_settings()
    client_ip = get_trusted_client_ip(
        request, trusted_proxies=current_settings.TRUSTED_PROXY_IPS
    )
    window = current_settings.CHAT_PREVIEW_RATE_LIMIT_WINDOW_SECONDS

    rules: List[Tuple[str, int, int]] = [
        (
            f"rate_limit:chat_preview:ip:{client_ip}",
            current_settings.CHAT_PREVIEW_RATE_LIMIT_IP,
            window,
        ),
        (
            f"rate_limit:chat_preview:user:{user_id}",
            current_settings.CHAT_PREVIEW_RATE_LIMIT_USER,
            window,
        ),
        (
            f"rate_limit:chat_preview:biz:{business_id}",
            current_settings.CHAT_PREVIEW_RATE_LIMIT_BUSINESS,
            window,
        ),
    ]

    await _enforce_atomic_redis_limits(
        rules=rules,
        rate_limit_detail="Too many preview token requests. Please try again later.",
        unavailable_detail="Preview token service temporarily unavailable. Please retry shortly.",
        config_error_detail="Preview token rate-limit configuration is invalid.",
        redis_client=redis_client,
    )


async def enforce_public_widget_embed_config_rate_limit(
    request: Request,
    public_widget_id: uuid.UUID,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis rate limits on GET /api/v1/chat/widget/embed-config.

    Dimensions (60s window defaults):
    - Client IP (60/60s)
    - Public widget ID (120/60s)

    Checks all dimensions before incrementing any key and fails closed with sanitized
    HTTP 503 if Redis is unavailable.
    """
    current_settings = get_settings()
    client_ip = get_trusted_client_ip(
        request, trusted_proxies=current_settings.TRUSTED_PROXY_IPS
    )
    window = current_settings.WIDGET_EMBED_CONFIG_RATE_LIMIT_WINDOW_SECONDS

    rules: List[Tuple[str, int, int]] = [
        (
            f"rate_limit:widget_embed_config:ip:{client_ip}",
            current_settings.WIDGET_EMBED_CONFIG_RATE_LIMIT_IP,
            window,
        ),
        (
            f"rate_limit:widget_embed_config:widget:{public_widget_id}",
            current_settings.WIDGET_EMBED_CONFIG_RATE_LIMIT_WIDGET,
            window,
        ),
    ]

    await _enforce_atomic_redis_limits(
        rules=rules,
        rate_limit_detail="Too many widget configuration requests. Please try again later.",
        unavailable_detail="Widget configuration service temporarily unavailable. Please retry shortly.",
        config_error_detail="Widget embed-config rate-limit configuration is invalid.",
        redis_client=redis_client,
    )


async def enforce_internal_widget_embed_config_rate_limit(
    public_widget_id: uuid.UUID,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis per-widget rate limits on GET /api/v1/internal/widget/embed-config.

    Security guarantees:
    - Executed ONLY after HMAC signature, timestamp, and replay verification succeed.
    - Scoped per public_widget_id (120/60s default) without collapsing onto the Next.js server IP.
    - Never inspects or trusts X-Forwarded-For headers.
    - Fails closed with sanitized HTTP 503 if Redis is unavailable.
    """
    current_settings = get_settings()
    window = current_settings.INTERNAL_WIDGET_CONFIG_RATE_LIMIT_WINDOW_SECONDS

    rules: List[Tuple[str, int, int]] = [
        (
            f"rate_limit:widget_embed_config:internal:widget:{public_widget_id}",
            current_settings.INTERNAL_WIDGET_CONFIG_RATE_LIMIT_WIDGET,
            window,
        ),
    ]

    await _enforce_atomic_redis_limits(
        rules=rules,
        rate_limit_detail="Too many widget configuration requests. Please try again later.",
        unavailable_detail="Widget configuration service temporarily unavailable. Please retry shortly.",
        config_error_detail="Internal widget embed-config rate-limit configuration is invalid.",
        redis_client=redis_client,
    )


async def enforce_internal_hosted_chat_session_rate_limit(
    public_widget_id: uuid.UUID,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis per-widget rate limits on POST /api/v1/internal/widget/hosted-session.

    Executed only after internal HMAC signature, timestamp, and nonce verification succeed,
    avoiding collapsing unrelated customer browsers onto Next.js's server IP.
    """
    current_settings = get_settings()
    window = current_settings.WIDGET_SESSION_RATE_LIMIT_WINDOW_SECONDS

    rules: List[Tuple[str, int, int]] = [
        (
            f"rate_limit:hosted_chat_session:widget:{public_widget_id}",
            current_settings.WIDGET_SESSION_RATE_LIMIT_WIDGET,
            window,
        ),
    ]

    await _enforce_atomic_redis_limits(
        rules=rules,
        rate_limit_detail="Too many public chat session requests. Please try again later.",
        unavailable_detail="Public chat service is temporarily unavailable. Please retry shortly.",
        config_error_detail="Hosted chat session rate-limit configuration is invalid.",
        redis_client=redis_client,
    )


async def enforce_lead_export_rate_limit(
    user_id: uuid.UUID,
    business_id: uuid.UUID,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis rate limits on authenticated Lead CSV exports.

    Dimensions (60s window defaults):
    - Authenticated user (`rate_limit:lead_export:user:{user_id}`, 5/60s)
    - Verified business tenant (`rate_limit:lead_export:biz:{business_id}`, 15/60s)

    Security guarantees:
    - Requires canonical `uuid.UUID` user_id and business_id derived strictly from
      trusted server-side authentication and business membership dependencies.
    - Uses `MULTI_WINDOW_RATE_LIMIT_LUA` so both limits are checked before either
      counter is incremented and TTLs are attached atomically.
    - Fails closed with sanitized HTTP 503 (`Retry-After: 5`) on Redis outage.
    - Raises HTTP 429 (`Retry-After` from Redis TTL) when exceeded.
    """
    if not isinstance(user_id, uuid.UUID) or not isinstance(business_id, uuid.UUID):
        logger.error("Invalid identity supplied to lead export rate limiter.")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Lead export rate-limit identity is invalid.",
        )

    current_settings = get_settings()
    window = current_settings.LEAD_EXPORT_RATE_LIMIT_WINDOW_SECONDS

    rules: List[Tuple[str, int, int]] = [
        (
            f"rate_limit:lead_export:user:{user_id}",
            current_settings.LEAD_EXPORT_RATE_LIMIT_USER,
            window,
        ),
        (
            f"rate_limit:lead_export:biz:{business_id}",
            current_settings.LEAD_EXPORT_RATE_LIMIT_BUSINESS,
            window,
        ),
    ]

    await _enforce_atomic_redis_limits(
        rules=rules,
        rate_limit_detail="Too many lead export requests. Please try again later.",
        unavailable_detail="Lead export service temporarily unavailable. Please retry shortly.",
        config_error_detail="Lead export rate-limit configuration is invalid.",
        redis_client=redis_client,
    )


async def enforce_whatsapp_webhook_rate_limit(
    request: Request,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis IP rate limits on POST /api/v1/webhooks/whatsapp.

    Security & reliability guarantees:
    - Uses trusted client IP extraction (`TRUSTED_PROXY_IPS`-aware) to prevent header spoofing.
    - Generous default (300 requests / 60s per IP) preserves legitimate Meta webhook bursts.
    - Fails closed with sanitized HTTP 503 (`Retry-After: 5`) if Redis is unavailable so Meta
      safely retries delivery rather than permitting unthrottled floods.
    """
    current_settings = get_settings()
    client_ip = get_trusted_client_ip(
        request, trusted_proxies=current_settings.TRUSTED_PROXY_IPS
    )
    window = current_settings.WHATSAPP_WEBHOOK_RATE_LIMIT_WINDOW_SECONDS

    rules: List[Tuple[str, int, int]] = [
        (
            f"rate_limit:wa_webhook:ip:{client_ip}",
            current_settings.WHATSAPP_WEBHOOK_RATE_LIMIT_IP,
            window,
        ),
    ]

    await _enforce_atomic_redis_limits(
        rules=rules,
        rate_limit_detail="Too many WhatsApp webhook requests. Please try again later.",
        unavailable_detail="WhatsApp webhook service temporarily unavailable. Please retry shortly.",
        config_error_detail="WhatsApp webhook rate-limit configuration is invalid.",
        redis_client=redis_client,
    )


async def enforce_whatsapp_integration_rate_limit(
    user_id: uuid.UUID,
    business_id: uuid.UUID,
    *,
    is_mutation: bool,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis rate limits on owner WhatsApp integration APIs.

    Dimensions (60s window defaults):
    - Read-only `GET /status`: user (60/60s), business (120/60s).
    - State-mutating `POST /connect` and `POST /disconnect`: user (10/60s), business (20/60s).
    Separate namespaces ensure status checks never exhaust credential update/disconnect capacity.
    """
    if not isinstance(user_id, uuid.UUID) or not isinstance(business_id, uuid.UUID):
        logger.error("Invalid identity supplied to WhatsApp integration rate limiter.")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="WhatsApp integration rate-limit identity is invalid.",
        )

    current_settings = get_settings()
    window = current_settings.WHATSAPP_INTEGRATION_RATE_LIMIT_WINDOW_SECONDS
    if is_mutation:
        scope = "mutation"
        user_limit = current_settings.WHATSAPP_INTEGRATION_MUTATION_RATE_LIMIT_USER
        business_limit = current_settings.WHATSAPP_INTEGRATION_MUTATION_RATE_LIMIT_BUSINESS
    else:
        scope = "status"
        user_limit = current_settings.WHATSAPP_INTEGRATION_STATUS_RATE_LIMIT_USER
        business_limit = current_settings.WHATSAPP_INTEGRATION_STATUS_RATE_LIMIT_BUSINESS

    rules: List[Tuple[str, int, int]] = [
        (
            f"rate_limit:wa_integration:{scope}:user:{user_id}",
            user_limit,
            window,
        ),
        (
            f"rate_limit:wa_integration:{scope}:biz:{business_id}",
            business_limit,
            window,
        ),
    ]

    await _enforce_atomic_redis_limits(
        rules=rules,
        rate_limit_detail="Too many WhatsApp integration requests. Please try again later.",
        unavailable_detail="WhatsApp integration service temporarily unavailable. Please retry shortly.",
        config_error_detail="WhatsApp integration rate-limit configuration is invalid.",
        redis_client=redis_client,
    )


async def enforce_voice_session_rate_limit(
    user_id: uuid.UUID,
    business_id: uuid.UUID,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis rate limits on voice session creation & WebSocket initiation."""
    if not isinstance(user_id, uuid.UUID) or not isinstance(business_id, uuid.UUID):
        logger.error("Invalid identity supplied to voice session rate limiter.")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Voice session rate-limit identity is invalid.",
        )

    current_settings = get_settings()
    window = current_settings.VOICE_SESSION_RATE_LIMIT_WINDOW_SECONDS

    rules: List[Tuple[str, int, int]] = [
        (
            f"rate_limit:voice_session:user:{user_id}",
            current_settings.VOICE_SESSION_RATE_LIMIT_USER,
            window,
        ),
        (
            f"rate_limit:voice_session:biz:{business_id}",
            current_settings.VOICE_SESSION_RATE_LIMIT_BUSINESS,
            window,
        ),
    ]

    await _enforce_atomic_redis_limits(
        rules=rules,
        rate_limit_detail="Too many voice session requests. Please try again later.",
        unavailable_detail="Voice service temporarily unavailable. Please retry shortly.",
        config_error_detail="Voice session rate-limit configuration is invalid.",
        redis_client=redis_client,
    )


async def enforce_voice_ws_handshake_rate_limit(
    connection: HTTPConnection,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis IP rate limits on WebSocket /ws/v1/voice handshakes."""
    current_settings = get_settings()
    client_ip = get_trusted_client_ip(
        connection, trusted_proxies=current_settings.TRUSTED_PROXY_IPS
    )
    window = current_settings.VOICE_SESSION_RATE_LIMIT_WINDOW_SECONDS

    await _enforce_atomic_redis_limits(
        rules=[
            (
                f"rate_limit:voice_ws_handshake:ip:{client_ip}",
                current_settings.VOICE_WS_HANDSHAKE_RATE_LIMIT_IP,
                window,
            )
        ],
        rate_limit_detail="Too many voice WebSocket connection attempts. Please try again later.",
        unavailable_detail="Voice WebSocket service temporarily unavailable. Please retry shortly.",
        config_error_detail="Voice WebSocket handshake rate-limit configuration is invalid.",
        redis_client=redis_client,
    )


async def _enforce_tenant_action_rate_limit(
    *,
    scope: str,
    user_id: uuid.UUID,
    business_id: Optional[uuid.UUID],
    user_limit: int,
    business_limit: Optional[int],
    window_seconds: int,
    rate_limit_detail: str,
    unavailable_detail: str,
    redis_client: Optional[object] = None,
) -> None:
    """Shared atomic user-and-business rate limiter helper for tenant-scoped endpoints."""
    if not isinstance(user_id, uuid.UUID) or (
        business_id is not None and not isinstance(business_id, uuid.UUID)
    ):
        logger.error("Invalid identity supplied to rate limiter scope=%s", scope)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Rate-limit identity is invalid.",
        )

    rules: List[Tuple[str, int, int]] = [
        (f"rate_limit:{scope}:user:{user_id}", user_limit, window_seconds),
    ]
    if business_id is not None and business_limit is not None:
        rules.append((f"rate_limit:{scope}:biz:{business_id}", business_limit, window_seconds))

    await _enforce_atomic_redis_limits(
        rules=rules,
        rate_limit_detail=rate_limit_detail,
        unavailable_detail=unavailable_detail,
        config_error_detail=f"{scope} rate-limit configuration is invalid.",
        redis_client=redis_client,
    )


async def enforce_whatsapp_webhook_verify_rate_limit(
    request: Request,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis IP rate limits on GET /api/v1/webhooks/whatsapp."""
    current_settings = get_settings()
    client_ip = get_trusted_client_ip(
        request, trusted_proxies=current_settings.TRUSTED_PROXY_IPS
    )
    window = current_settings.WHATSAPP_WEBHOOK_RATE_LIMIT_WINDOW_SECONDS

    await _enforce_atomic_redis_limits(
        rules=[
            (
                f"rate_limit:wa_webhook_verify:ip:{client_ip}",
                current_settings.WHATSAPP_WEBHOOK_VERIFY_RATE_LIMIT_IP,
                window,
            )
        ],
        rate_limit_detail="Too many WhatsApp verification requests. Please try again later.",
        unavailable_detail="WhatsApp webhook service temporarily unavailable. Please retry shortly.",
        config_error_detail="WhatsApp webhook verify rate-limit configuration is invalid.",
        redis_client=redis_client,
    )


async def enforce_google_calendar_rate_limit(
    user_id: uuid.UUID,
    business_id: uuid.UUID,
    *,
    is_mutation: bool,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis rate limits on authenticated Google Calendar endpoints."""
    current_settings = get_settings()
    window = current_settings.GENERAL_RATE_LIMIT_WINDOW_SECONDS
    if is_mutation:
        scope = "gcal:mutation"
        user_limit = current_settings.GOOGLE_CALENDAR_MUTATION_RATE_LIMIT_USER
        business_limit = current_settings.GOOGLE_CALENDAR_MUTATION_RATE_LIMIT_BUSINESS
    else:
        scope = "gcal:status"
        user_limit = current_settings.GOOGLE_CALENDAR_STATUS_RATE_LIMIT_USER
        business_limit = current_settings.GOOGLE_CALENDAR_STATUS_RATE_LIMIT_BUSINESS

    await _enforce_tenant_action_rate_limit(
        scope=scope,
        user_id=user_id,
        business_id=business_id,
        user_limit=user_limit,
        business_limit=business_limit,
        window_seconds=window,
        rate_limit_detail="Too many Google Calendar requests. Please try again later.",
        unavailable_detail="Google Calendar integration service temporarily unavailable. Please retry shortly.",
        redis_client=redis_client,
    )


async def enforce_google_calendar_callback_rate_limit(
    request: Request,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis IP rate limits on GET /integrations/google-calendar/callback."""
    current_settings = get_settings()
    await enforce_oauth_rate_limit(
        request,
        scope="gcal_callback",
        max_requests=current_settings.GOOGLE_CALENDAR_CALLBACK_RATE_LIMIT_IP,
        redis_client=redis_client,
    )


async def enforce_knowledge_rate_limit(
    user_id: uuid.UUID,
    business_id: uuid.UUID,
    *,
    action: Literal["upload", "search", "mutation"],
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis rate limits on knowledge uploads, semantic searches, and FAQ/file mutations."""
    current_settings = get_settings()
    window = current_settings.GENERAL_RATE_LIMIT_WINDOW_SECONDS

    if action == "upload":
        user_limit = current_settings.KNOWLEDGE_UPLOAD_RATE_LIMIT_USER
        business_limit = current_settings.KNOWLEDGE_UPLOAD_RATE_LIMIT_BUSINESS
    elif action == "search":
        user_limit = current_settings.KNOWLEDGE_SEARCH_RATE_LIMIT_USER
        business_limit = current_settings.KNOWLEDGE_SEARCH_RATE_LIMIT_BUSINESS
    else:
        user_limit = current_settings.KNOWLEDGE_MUTATION_RATE_LIMIT_USER
        business_limit = current_settings.KNOWLEDGE_MUTATION_RATE_LIMIT_BUSINESS

    await _enforce_tenant_action_rate_limit(
        scope=f"knowledge:{action}",
        user_id=user_id,
        business_id=business_id,
        user_limit=user_limit,
        business_limit=business_limit,
        window_seconds=window,
        rate_limit_detail="Too many knowledge base requests. Please try again later.",
        unavailable_detail="Knowledge base service temporarily unavailable. Please retry shortly.",
        redis_client=redis_client,
    )


async def enforce_analytics_rate_limit(
    user_id: uuid.UUID,
    business_id: uuid.UUID,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis rate limits on owner analytics endpoints."""
    current_settings = get_settings()
    await _enforce_tenant_action_rate_limit(
        scope="analytics:read",
        user_id=user_id,
        business_id=business_id,
        user_limit=current_settings.ANALYTICS_RATE_LIMIT_USER,
        business_limit=current_settings.ANALYTICS_RATE_LIMIT_BUSINESS,
        window_seconds=current_settings.GENERAL_RATE_LIMIT_WINDOW_SECONDS,
        rate_limit_detail="Too many analytics requests. Please try again later.",
        unavailable_detail="Analytics service temporarily unavailable. Please retry shortly.",
        redis_client=redis_client,
    )


async def enforce_appointment_rate_limit(
    user_id: uuid.UUID,
    business_id: uuid.UUID,
    *,
    is_mutation: bool,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis rate limits on appointment availability reads and mutations."""
    current_settings = get_settings()
    if is_mutation:
        scope = "appointments:mutation"
        user_limit = current_settings.APPOINTMENT_MUTATION_RATE_LIMIT_USER
        business_limit = current_settings.APPOINTMENT_MUTATION_RATE_LIMIT_BUSINESS
    else:
        scope = "appointments:read"
        user_limit = current_settings.APPOINTMENT_READ_RATE_LIMIT_USER
        business_limit = current_settings.APPOINTMENT_READ_RATE_LIMIT_BUSINESS

    await _enforce_tenant_action_rate_limit(
        scope=scope,
        user_id=user_id,
        business_id=business_id,
        user_limit=user_limit,
        business_limit=business_limit,
        window_seconds=current_settings.GENERAL_RATE_LIMIT_WINDOW_SECONDS,
        rate_limit_detail="Too many appointment requests. Please try again later.",
        unavailable_detail="Appointment service temporarily unavailable. Please retry shortly.",
        redis_client=redis_client,
    )


async def enforce_business_create_rate_limit(
    user_id: uuid.UUID,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis rate limits on business creation."""
    current_settings = get_settings()
    await _enforce_tenant_action_rate_limit(
        scope="business:create",
        user_id=user_id,
        business_id=None,
        user_limit=current_settings.BUSINESS_CREATE_RATE_LIMIT_USER,
        business_limit=None,
        window_seconds=current_settings.GENERAL_RATE_LIMIT_WINDOW_SECONDS,
        rate_limit_detail="Too many business creation requests. Please try again later.",
        unavailable_detail="Business service temporarily unavailable. Please retry shortly.",
        redis_client=redis_client,
    )


async def enforce_business_mutation_rate_limit(
    user_id: uuid.UUID,
    business_id: uuid.UUID,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis rate limits on business configuration/rotation mutations."""
    current_settings = get_settings()
    await _enforce_tenant_action_rate_limit(
        scope="business:mutation",
        user_id=user_id,
        business_id=business_id,
        user_limit=current_settings.BUSINESS_MUTATION_RATE_LIMIT_USER,
        business_limit=current_settings.BUSINESS_MUTATION_RATE_LIMIT_BUSINESS,
        window_seconds=current_settings.GENERAL_RATE_LIMIT_WINDOW_SECONDS,
        rate_limit_detail="Too many business settings updates. Please try again later.",
        unavailable_detail="Business service temporarily unavailable. Please retry shortly.",
        redis_client=redis_client,
    )


async def enforce_notification_rate_limit(
    user_id: uuid.UUID,
    business_id: uuid.UUID,
    *,
    is_mutation: bool,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis rate limits on owner notification reads and mutations."""
    current_settings = get_settings()
    if is_mutation:
        scope = "notifications:mutation"
        user_limit = current_settings.NOTIFICATION_MUTATION_RATE_LIMIT_USER
        business_limit = current_settings.NOTIFICATION_MUTATION_RATE_LIMIT_BUSINESS
    else:
        scope = "notifications:read"
        user_limit = current_settings.NOTIFICATION_READ_RATE_LIMIT_USER
        business_limit = current_settings.NOTIFICATION_READ_RATE_LIMIT_BUSINESS

    await _enforce_tenant_action_rate_limit(
        scope=scope,
        user_id=user_id,
        business_id=business_id,
        user_limit=user_limit,
        business_limit=business_limit,
        window_seconds=current_settings.GENERAL_RATE_LIMIT_WINDOW_SECONDS,
        rate_limit_detail="Too many notification requests. Please try again later.",
        unavailable_detail="Notification service temporarily unavailable. Please retry shortly.",
        redis_client=redis_client,
    )


async def enforce_global_search_rate_limit(
    user_id: uuid.UUID,
    business_id: uuid.UUID,
    redis_client: Optional[object] = None,
) -> None:
    """Enforces atomic Redis rate limits on owner global search requests."""
    current_settings = get_settings()
    await _enforce_tenant_action_rate_limit(
        scope="search:global",
        user_id=user_id,
        business_id=business_id,
        user_limit=current_settings.SEARCH_RATE_LIMIT_USER,
        business_limit=current_settings.SEARCH_RATE_LIMIT_BUSINESS,
        window_seconds=current_settings.GENERAL_RATE_LIMIT_WINDOW_SECONDS,
        rate_limit_detail="Too many search requests. Please pause briefly and try again.",
        unavailable_detail="Search service temporarily unavailable. Please retry shortly.",
        redis_client=redis_client,
    )
