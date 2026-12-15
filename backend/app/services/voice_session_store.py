"""Redis-backed ephemeral voice session and concurrency store (Phase 12 Stage 2)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import json
import time
from typing import Any, Optional
import uuid

from redis.exceptions import RedisError

from app.core.exceptions import ServiceUnavailableError
from app.core.logging import logger
from app.core.redis import get_redis_client

VOICE_SESSION_KEY_PREFIX = "ws:voice:sess:"
VOICE_TOKEN_JTI_KEY_PREFIX = "ws:voice:jti:"
VOICE_ACTIVE_ZSET_PREFIX = "ws:voice:active_slots:"
VOICE_ACTIVE_SET_PREFIX = VOICE_ACTIVE_ZSET_PREFIX

# Atomic Lua script pruning expired sessions before checking concurrency cap in a Redis ZSET.
# KEYS[1] = active ZSET key
# ARGV[1] = session_id, ARGV[2] = max_concurrent, ARGV[3] = now_ts, ARGV[4] = expires_at, ARGV[5] = key_ttl
ACQUIRE_VOICE_SLOT_LUA = """
local zset_key = KEYS[1]
local session_id = ARGV[1]
local max_concurrent = tonumber(ARGV[2])
local now_ts = tonumber(ARGV[3])
local expires_at = tonumber(ARGV[4])
local key_ttl = tonumber(ARGV[5])

redis.call("ZREMRANGEBYSCORE", zset_key, "-inf", now_ts)

if redis.call("ZSCORE", zset_key, session_id) then
    redis.call("ZADD", zset_key, expires_at, session_id)
    redis.call("EXPIRE", zset_key, key_ttl)
    return {1, redis.call("ZCARD", zset_key)}
end

local current = redis.call("ZCARD", zset_key)
if current >= max_concurrent then
    return {0, current}
end

redis.call("ZADD", zset_key, expires_at, session_id)
redis.call("EXPIRE", zset_key, key_ttl)
return {1, current + 1}
"""


@dataclass
class VoiceSessionState:
    """Ephemeral active voice session metadata stored in Redis (not a permanent transcript store)."""

    session_id: str
    business_id: str
    user_id: str
    conversation_id: str
    language: str
    connection_status: str
    voice_id: Optional[str]
    created_at: str
    expires_at: str
    total_audio_bytes: int = 0
    language_mode: str = "auto"
    preferred_language: Optional[str] = None


class VoiceSessionStore:
    """Manages ephemeral Redis voice sessions, single-use JTI replay protection, and concurrency caps."""

    def _session_key(self, session_id: uuid.UUID) -> str:
        return f"{VOICE_SESSION_KEY_PREFIX}{session_id}"

    def _jti_key(self, jti: str) -> str:
        return f"{VOICE_TOKEN_JTI_KEY_PREFIX}{jti}"

    def _active_set_key(self, business_id: uuid.UUID) -> str:
        return f"{VOICE_ACTIVE_ZSET_PREFIX}{business_id}"

    def _client(self, redis_client: Optional[Any] = None) -> Any:
        client = redis_client if redis_client is not None else get_redis_client()
        if client is None:
            raise ServiceUnavailableError("redis", "Voice session store unavailable.")
        return client

    async def create_session(
        self,
        *,
        session_id: uuid.UUID,
        business_id: uuid.UUID,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID,
        language: str,
        voice_id: Optional[str],
        ttl_seconds: int,
        language_mode: str = "auto",
        preferred_language: Optional[str] = None,
        redis_client: Optional[Any] = None,
    ) -> VoiceSessionState:
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=max(30, int(ttl_seconds)))
        state = VoiceSessionState(
            session_id=str(session_id),
            business_id=str(business_id),
            user_id=str(user_id),
            conversation_id=str(conversation_id),
            language=language,
            connection_status="initialized",
            voice_id=voice_id,
            created_at=now.isoformat(),
            expires_at=expires_at.isoformat(),
            total_audio_bytes=0,
            language_mode=language_mode,
            preferred_language=preferred_language,
        )
        try:
            client = self._client(redis_client)
            await client.set(
                self._session_key(session_id),
                json.dumps(asdict(state)),
                ex=max(30, int(ttl_seconds)),
            )
            return state
        except (RedisError, OSError, TimeoutError) as exc:
            logger.error("Redis failed storing voice session error=%s", type(exc).__name__)
            raise ServiceUnavailableError("redis", "Voice session store temporarily unavailable.") from exc

    async def get_session(
        self,
        session_id: uuid.UUID,
        *,
        redis_client: Optional[Any] = None,
    ) -> Optional[VoiceSessionState]:
        try:
            client = self._client(redis_client)
            raw = await client.get(self._session_key(session_id))
            if not raw:
                return None
            data = json.loads(raw)
            return VoiceSessionState(**data)
        except (RedisError, OSError, TimeoutError, ValueError, TypeError) as exc:
            logger.warning("Failed reading voice session from Redis error=%s", type(exc).__name__)
            return None

    async def update_session_state(
        self,
        session_id: uuid.UUID,
        *,
        connection_status: Optional[str] = None,
        language: Optional[str] = None,
        language_mode: Optional[str] = None,
        preferred_language: Optional[str] = None,
        total_audio_bytes: Optional[int] = None,
        ttl_seconds: int = 600,
        redis_client: Optional[Any] = None,
    ) -> Optional[VoiceSessionState]:
        try:
            client = self._client(redis_client)
            raw = await client.get(self._session_key(session_id))
            if not raw:
                return None
            state = VoiceSessionState(**json.loads(raw))
            if connection_status is not None:
                state.connection_status = connection_status
            if language is not None:
                state.language = language
            if language_mode is not None:
                state.language_mode = language_mode
                if language_mode == "auto":
                    state.preferred_language = None
            if preferred_language is not None:
                state.preferred_language = preferred_language
            if total_audio_bytes is not None:
                state.total_audio_bytes = total_audio_bytes
            await client.set(
                self._session_key(session_id),
                json.dumps(asdict(state)),
                ex=max(30, int(ttl_seconds)),
            )
            return state
        except (RedisError, OSError, TimeoutError, ValueError, TypeError) as exc:
            logger.warning("Failed updating voice session state error=%s", type(exc).__name__)
            return None

    async def consume_token_jti(
        self,
        jti: str,
        *,
        ttl_seconds: int = 180,
        redis_client: Optional[Any] = None,
    ) -> bool:
        """Atomically mark WS token nonce as consumed; returns False if replayed."""
        try:
            client = self._client(redis_client)
            acquired = await client.set(
                self._jti_key(jti),
                "1",
                ex=max(30, int(ttl_seconds)),
                nx=True,
            )
            return bool(acquired)
        except (RedisError, OSError, TimeoutError) as exc:
            logger.error("Redis unavailable consuming voice WS JTI error=%s", type(exc).__name__)
            raise ServiceUnavailableError("redis", "Voice session verification unavailable.") from exc

    async def acquire_concurrent_slot(
        self,
        *,
        business_id: uuid.UUID,
        session_id: uuid.UUID,
        max_concurrent: int,
        ttl_seconds: int,
        redis_client: Optional[Any] = None,
    ) -> bool:
        """Atomically enforce per-business max active voice sessions with per-slot expiry."""
        try:
            client = self._client(redis_client)
            ttl = max(1, int(ttl_seconds))
            now_ts = time.time()
            expires_at = now_ts + ttl
            key_ttl = max(30, ttl + 60)
            res = await client.eval(
                ACQUIRE_VOICE_SLOT_LUA,
                1,
                self._active_set_key(business_id),
                str(session_id),
                int(max_concurrent),
                now_ts,
                expires_at,
                key_ttl,
            )
            if isinstance(res, (list, tuple)) and res:
                return int(res[0]) == 1
            return False
        except (RedisError, OSError, TimeoutError) as exc:
            logger.error("Redis unavailable checking voice concurrency error=%s", type(exc).__name__)
            raise ServiceUnavailableError("redis", "Voice concurrency guard unavailable.") from exc

    async def refresh_concurrent_slot(
        self,
        *,
        business_id: uuid.UUID,
        session_id: uuid.UUID,
        ttl_seconds: int,
        redis_client: Optional[Any] = None,
    ) -> None:
        """Extends the ZSET expiry deadline for an active connected voice session."""
        try:
            client = self._client(redis_client)
            ttl = max(1, int(ttl_seconds))
            now_ts = time.time()
            expires_at = now_ts + ttl
            key = self._active_set_key(business_id)
            await client.zremrangebyscore(key, "-inf", now_ts)
            await client.zadd(key, {str(session_id): expires_at})
            await client.expire(key, max(30, ttl + 60))
        except (RedisError, OSError, TimeoutError) as exc:
            logger.error("Redis unavailable refreshing voice concurrency slot error=%s", type(exc).__name__)
            raise ServiceUnavailableError("redis", "Voice concurrency guard unavailable.") from exc

    async def count_active_sessions(
        self,
        business_id: uuid.UUID,
        *,
        redis_client: Optional[Any] = None,
    ) -> int:
        try:
            client = self._client(redis_client)
            key = self._active_set_key(business_id)
            await client.zremrangebyscore(key, "-inf", time.time())
            return int(await client.zcard(key))
        except (RedisError, OSError, TimeoutError):
            return 0

    async def release_session(
        self,
        *,
        business_id: uuid.UUID,
        session_id: uuid.UUID,
        redis_client: Optional[Any] = None,
    ) -> None:
        try:
            client = self._client(redis_client)
            await client.zrem(self._active_set_key(business_id), str(session_id))
            await client.delete(self._session_key(session_id))
        except Exception as exc:
            logger.warning("Failed releasing voice Redis session error=%s", type(exc).__name__)


voice_session_store = VoiceSessionStore()
