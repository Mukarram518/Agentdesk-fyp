"""AgentDesk Web Chat Service.

Coordinates the end-to-end multi-agent chat turn:
1. Distributed lock acquisition per (business_id, request_id) preventing concurrent duplicate turns.
2. Tenant-scoped conversation retrieval or creation.
3. Database-enforced request idempotency and first-turn recovery.
4. Two-transaction database safety (commits user message before non-transactional AI inference).
5. AI Orchestrator turn execution with safe customer-facing fallbacks.
6. Lease-loss verification before assistant response persistence.
7. Idempotent assistant reply recording linked via reply_to_id.
8. Sanitized customer response generation matching ChatMessageResponse.
"""

import asyncio
from datetime import datetime, timedelta, timezone
import hmac
import logging
from typing import Any, List, Optional
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.distributed_lock import (
    DistributedLock,
    LeaseLostError,
    LockAcquisitionError,
    LockConnectionError,
)
from app.core.exceptions import (
    AgentDeskException,
    ChatDisabledError,
    ServiceUnavailableError,
)
from app.core.widget_auth import (
    generate_widget_token,
    normalize_origin,
    validate_preview_origin,
    validate_public_origin_policy,
    verify_widget_token_for_refresh,
)
from app.models.business import Business
from app.models.conversation import (
    Conversation,
    ConversationChannel,
    ConversationStatus,
)
from app.models.message import MessageRole
from app.orchestrator.schemas import (
    AgentConfig,
    AgentTurnInput,
    AgentTurnOutput,
    ChannelType,
)
from app.orchestrator.service import AIOrchestrator
from app.providers.llm.schemas import ChatMessage, MessageRole as LLMMessageRole
from app.repositories.business_repository import (
    BusinessRepository,
    business_repository,
)
from app.repositories.conversation_repository import (
    ConversationRepository,
    conversation_repository,
)
from app.repositories.message_repository import (
    MessageRepository,
    message_repository,
)
from app.schemas.chat import (
    ChatMessageItem,
    ChatMessageRequest,
    ChatMessageResponse,
    PublicWidgetEmbedConfigResponse,
    PublicWidgetSessionResponse,
)
from app.services.agent_config_service import (
    AgentConfigService,
    agent_config_service as default_agent_config_service,
)

logger = logging.getLogger(__name__)


# =====================================================================
# Domain Exceptions
# =====================================================================

class ChatServiceError(AgentDeskException):
    """Base exception for chat service failures."""

    def __init__(self, message: str, status_code: int = 500):
        super().__init__(message=message, status_code=status_code)


class ChatLockTimeoutError(ChatServiceError):
    """Raised when chat turn coordination lock cannot be acquired within the timeout."""

    def __init__(self, message: str = "Chat coordination timeout. Please retry shortly."):
        super().__init__(message=message, status_code=503)


class ChatLeaseLostError(ChatServiceError):
    """Raised when the worker's lock lease was lost or expired during inference."""

    def __init__(self, message: str = "Distributed lock lease expired during processing. Persistence aborted."):
        super().__init__(message=message, status_code=503)


class ConversationNotFoundError(ChatServiceError):
    """Raised when a specified conversation does not exist or does not belong to the authorized business."""

    def __init__(self, message: str = "Conversation not found or access denied."):
        super().__init__(message=message, status_code=404)


class WidgetBusinessNotFoundError(ChatServiceError):
    """Raised when a public widget identifier does not match an active business."""

    def __init__(self, message: str = "Widget not found or inactive."):
        super().__init__(message=message, status_code=404)


class WidgetOriginNotAllowedError(ChatServiceError):
    """Raised when a public widget session request comes from an unauthorized origin."""

    def __init__(self, message: str = "Origin is not authorized for this business."):
        super().__init__(message=message, status_code=403)


class ChatTurnLimitExceededError(ChatServiceError):
    """Raised when a conversation exceeds the maximum permitted number of customer turns."""

    def __init__(
        self,
        message: str = "Maximum conversation turn limit reached. Please start a new conversation.",
    ):
        super().__init__(message=message, status_code=429)


# =====================================================================
# ChatService Implementation
# =====================================================================

class ChatService:
    """Service encapsulating end-to-end chat turn coordination and persistence."""

    def __init__(
        self,
        conversation_repo: ConversationRepository = conversation_repository,
        message_repo: MessageRepository = message_repository,
        orchestrator: Optional[AIOrchestrator] = None,
        agent_config_service: Optional[AgentConfigService] = None,
        lock_acquire_timeout: float = 25.0,
        lock_ttl_seconds: int = 60,
        lock_heartbeat_interval: float = 10.0,
        business_repo: BusinessRepository = business_repository,
    ) -> None:
        """Initializes the ChatService with repository, orchestrator, config, and lock parameters."""
        self.conversation_repo = conversation_repo
        self.message_repo = message_repo
        self.business_repo = business_repo
        self._orchestrator = orchestrator
        self.agent_config_service = agent_config_service or default_agent_config_service
        self.lock_acquire_timeout = lock_acquire_timeout
        self.lock_ttl_seconds = lock_ttl_seconds
        self.lock_heartbeat_interval = lock_heartbeat_interval

    async def _issue_public_widget_token(
        self,
        db: AsyncSession,
        *,
        public_widget_id: uuid.UUID,
        policy_origin: str,
        previous_token: Optional[str],
        is_hosted_link: bool,
    ) -> PublicWidgetSessionResponse:
        """Shared session issuance flow for public third-party widget and first-party hosted chat links."""
        business = await self.business_repo.get_by_public_widget_id(
            db=db,
            public_widget_id=public_widget_id,
            only_active=True,
        )
        if business is None:
            raise WidgetBusinessNotFoundError()

        if is_hosted_link:
            if not validate_preview_origin(policy_origin):
                logger.warning(
                    "Rejected hosted public chat session for untrusted origin on business=%s",
                    business.id,
                )
                raise WidgetOriginNotAllowedError(
                    "Origin is not authorized for hosted public chat."
                )
        elif not business.is_origin_allowed(policy_origin):
            logger.warning(
                f"Rejected public widget session for disallowed origin on business={business.id}"
            )
            raise WidgetOriginNotAllowedError()

        db_config = await self.agent_config_service.get_config(db, business_id=business.id)
        agent_config = db_config if db_config is not None else AgentConfig(business_id=business.id)
        if not agent_config.chat_enabled:
            logger.warning(
                f"Rejected public widget session on disabled chat channel for business={business.id}"
            )
            raise ChatDisabledError("Chat is currently disabled for this business.")

        settings = get_settings()
        validity_minutes = settings.WIDGET_TOKEN_EXPIRE_MINUTES or 15
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(minutes=validity_minutes)

        visitor_session_id: Optional[str] = None
        if isinstance(previous_token, str) and previous_token.strip():
            prev_payload = verify_widget_token_for_refresh(previous_token.strip())
            if (
                prev_payload is not None
                and prev_payload.business_id == business.id
                and prev_payload.origin == policy_origin
                and prev_payload.token_version == business.widget_token_version
                and prev_payload.is_hosted_link == is_hosted_link
            ):
                visitor_session_id = prev_payload.visitor_session_id or prev_payload.jti

        token = generate_widget_token(
            business_id=business.id,
            expire_minutes=validity_minutes,
            issued_at=now,
            is_preview=False,
            is_hosted_link=is_hosted_link,
            origin=policy_origin,
            token_version=business.widget_token_version,
            user_id=None,
            visitor_session_id=visitor_session_id,
        )

        logger.info(
            "Issued %s widget session token for business_id=%s token_version=%s",
            "hosted-link" if is_hosted_link else "public",
            business.id,
            business.widget_token_version,
        )

        return PublicWidgetSessionResponse(
            token=token,
            expires_at=expires_at,
        )

    async def create_public_widget_session(
        self,
        db: AsyncSession,
        public_widget_id: uuid.UUID,
        origin: str,
        *,
        previous_token: Optional[str] = None,
    ) -> PublicWidgetSessionResponse:
        """Exchanges a non-secret public_widget_id and verified Origin for a public widget JWT.

        Security guarantees:
        - Resolves active business strictly from BusinessRepository.get_by_public_widget_id().
        - Validates normalized origin against business.allowed_origins (deny-by-default).
        - Rejects businesses with agent_config.chat_enabled=False.
        - Binds the JWT to is_preview=False, normalized origin, and business.widget_token_version.
        - Never includes a user_id claim or returns signing secrets.
        """
        normalized_origin = normalize_origin(origin)
        if not normalized_origin:
            raise WidgetOriginNotAllowedError("Missing or invalid request origin header.")

        policy_origin = validate_public_origin_policy(normalized_origin)
        if not policy_origin:
            logger.warning(
                "Rejected public widget session for origin violating environment origin policy."
            )
            raise WidgetOriginNotAllowedError(
                "Origin is not authorized for this business or widget token."
            )

        return await self._issue_public_widget_token(
            db,
            public_widget_id=public_widget_id,
            policy_origin=policy_origin,
            previous_token=previous_token,
            is_hosted_link=False,
        )

    async def create_hosted_chat_session(
        self,
        db: AsyncSession,
        public_widget_id: uuid.UUID,
        origin: str,
        *,
        previous_token: Optional[str] = None,
    ) -> PublicWidgetSessionResponse:
        """Issues a short-lived public chat JWT exclusively for AgentDesk's hosted /chat/{id} route.

        Validates origin against trusted AgentDesk frontend origins (never arbitrary external origins)
        without loosening business.allowed_origins requirements for third-party embeds.
        """
        normalized_origin = normalize_origin(origin)
        if not normalized_origin or not validate_preview_origin(normalized_origin):
            logger.warning("Rejected hosted public chat session for untrusted origin.")
            raise WidgetOriginNotAllowedError(
                "Origin is not authorized for hosted public chat."
            )

        return await self._issue_public_widget_token(
            db,
            public_widget_id=public_widget_id,
            policy_origin=normalized_origin,
            previous_token=previous_token,
            is_hosted_link=True,
        )

    async def get_public_embed_config(
        self,
        db: AsyncSession,
        public_widget_id: uuid.UUID,
    ) -> PublicWidgetEmbedConfigResponse:
        """Resolves sanitized public widget configuration for iframe initialization and CSP.

        Security guarantees:
        - Resolves business strictly from BusinessRepository.get_by_public_widget_id(only_active=True).
        - Raises WidgetBusinessNotFoundError (404) for unknown or inactive businesses.
        - Retrieves AgentConfig via AgentConfigService and applies standard AgentConfig defaults.
        - Returns chat_enabled=False when chat is disabled so the CSP proxy can deny framing.
        - Normalizes, validates, and deduplicates allowed_origins without wildcards or unsafe entries.
        - Never exposes business_id, public_widget_id, widget_token_version, secrets, or owner data.
        """
        business = await self.business_repo.get_by_public_widget_id(
            db=db,
            public_widget_id=public_widget_id,
            only_active=True,
        )
        if business is None:
            raise WidgetBusinessNotFoundError()

        db_config = await self.agent_config_service.get_config(db, business_id=business.id)
        agent_config = (
            AgentConfig.from_orm_model(db_config)
            if db_config is not None
            else AgentConfig(business_id=business.id)
        )

        normalized_origins: List[str] = []
        seen_origins = set()
        for raw_origin in business.allowed_website_origins:
            normalized = validate_public_origin_policy(raw_origin)
            if normalized and normalized not in seen_origins:
                seen_origins.add(normalized)
                normalized_origins.append(normalized)

        return PublicWidgetEmbedConfigResponse(
            business_name=business.name,
            chat_enabled=bool(agent_config.chat_enabled),
            greeting=agent_config.greeting,
            language_priority=list(agent_config.language_priority or ["en", "ur"]),
            allowed_origins=normalized_origins,
        )

    @property
    def orchestrator(self) -> AIOrchestrator:
        """Lazy-instantiates the AIOrchestrator if not injected."""
        if self._orchestrator is None:
            self._orchestrator = AIOrchestrator()
        return self._orchestrator

    @staticmethod
    def _verify_web_conversation_access(
        conversation: Optional[Conversation],
        *,
        owner_key: Optional[str],
    ) -> Conversation:
        """Verifies channel='web', status='active', and visitor/preview session ownership."""
        if (
            conversation is None
            or conversation.channel != ConversationChannel.WEB.value
            or conversation.status != ConversationStatus.ACTIVE.value
        ):
            raise ConversationNotFoundError("Conversation not found or access denied.")

        if owner_key is not None:
            stored_owner = conversation.external_contact_id
            if not stored_owner or not hmac.compare_digest(stored_owner, owner_key):
                raise ConversationNotFoundError("Conversation not found or access denied.")

        return conversation

    async def _recover_completed_reply_after_lock_timeout(
        self,
        *,
        db: AsyncSession,
        business_id: uuid.UUID,
        request_id: uuid.UUID,
        owner_key: Optional[str] = None,
    ) -> Optional[ChatMessageResponse]:
        """Checks whether the concurrent lock holder already committed a reply before timeout."""
        if db.in_transaction():
            await db.rollback()
        existing_user_msg = await self.message_repo.get_by_business_request_id(
            db=db,
            business_id=business_id,
            request_id=request_id,
        )
        if existing_user_msg is None:
            return None
        conv = await self.conversation_repo.get_by_id(
            db=db,
            business_id=business_id,
            conversation_id=existing_user_msg.conversation_id,
        )
        self._verify_web_conversation_access(conv, owner_key=owner_key)
        existing_reply = await self.message_repo.get_reply_by_user_message_id(
            db=db,
            user_message_id=existing_user_msg.id,
            business_id=business_id,
        )
        if existing_reply is None:
            return None
        return ChatMessageResponse(
            conversation_id=existing_user_msg.conversation_id,
            message=ChatMessageItem(
                id=existing_reply.id,
                role="assistant",
                content=existing_reply.content,
                created_at=existing_reply.created_at,
            ),
        )

    async def handle_chat_turn(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        request: ChatMessageRequest,
        business: Optional[Business] = None,
        user_id: Optional[uuid.UUID] = None,
        arq_pool: Optional[Any] = None,
        owner_key: Optional[str] = None,
    ) -> ChatMessageResponse:
        """Processes a chat turn with distributed locking, idempotency, and transactional safety.

        Execution Flow:
        1. Tenant Validation: business_id is passed from verified token, never trusted from client.
        2. Distributed Lock: Acquires lock on lock:chat:{business_id}:{request_id}.
        3. Idempotency Check: Checks for existing user message for (business_id, request_id).
           - If found: returns existing completed reply or recovers conversation identity.
        4. Thread Resolution: Creates new conversation (turn 1) or verifies ownership (follow-up).
        5. Transaction 1: Commits user message before inference so client input is never lost.
        6. AI Orchestration: Invokes AIOrchestrator.handle_turn() with zero open DB write transactions.
        7. Lock Lease Check: Verifies lock ownership before persistence via lock.assert_held().
        8. Transaction 2: Persists and commits assistant reply with reply_to_id.
        9. Response Assembly: Returns sanitized ChatMessageResponse matching public contract.
        """
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise ValueError("A valid business_id is required.")
        if user_id is not None and not isinstance(user_id, uuid.UUID):
            raise ValueError("A valid UUID user_id is required when supplied.")

        # 0. Dynamic AgentConfig Loading & Channel Enforcement
        db_config = await self.agent_config_service.get_config(db, business_id=business_id)
        if db_config is not None:
            agent_config = db_config
        else:
            agent_config = AgentConfig(business_id=business_id)

        if not agent_config.chat_enabled:
            logger.warning(f"Rejected chat turn on disabled channel for business={business_id}")
            raise ChatDisabledError("Chat is currently disabled for this business.")

        # Close read-only config lookup transaction before waiting on Redis distributed lock
        if db.in_transaction():
            await db.commit()

        request_id = request.request_id

        # 1. Distributed Lock Acquisition
        lock = DistributedLock.for_chat_turn(
            business_id=business_id,
            request_id=request_id,
            ttl_seconds=self.lock_ttl_seconds,
            heartbeat_interval=self.lock_heartbeat_interval,
            acquire_timeout=self.lock_acquire_timeout,
        )

        try:
            await lock.acquire(raise_on_failure=True)
        except LockConnectionError as exc:
            logger.error(f"Redis connection failure acquiring lock for {request_id}: {exc}")
            raise ServiceUnavailableError("Redis", "Chat coordination service temporarily unavailable.") from exc
        except LockAcquisitionError as exc:
            recovered = await self._recover_completed_reply_after_lock_timeout(
                db=db,
                business_id=business_id,
                request_id=request_id,
                owner_key=owner_key,
            )
            if recovered is not None:
                logger.info(
                    f"Recovered completed reply after lock wait timeout for business={business_id} request_id={request_id}"
                )
                return recovered
            logger.warning(f"Lock acquisition timed out for chat request_id={request_id}: {exc}")
            raise ChatLockTimeoutError("Chat coordination timeout. Please retry shortly.") from exc

        try:
            # 2. Idempotency & Retry Check
            existing_user_msg = await self.message_repo.get_by_business_request_id(
                db=db,
                business_id=business_id,
                request_id=request_id,
            )

            if existing_user_msg is not None:
                # This request_id was already received by the business; verify conversation access
                existing_conv = await self.conversation_repo.get_by_id(
                    db=db,
                    business_id=business_id,
                    conversation_id=existing_user_msg.conversation_id,
                )
                self._verify_web_conversation_access(existing_conv, owner_key=owner_key)
                conversation_id = existing_user_msg.conversation_id
                logger.info(
                    f"Duplicate chat request detected for business={business_id} "
                    f"request_id={request_id} conv_id={conversation_id}"
                )

                # Check if assistant reply was already committed
                existing_reply = await self.message_repo.get_reply_by_user_message_id(
                    db=db,
                    user_message_id=existing_user_msg.id,
                    business_id=business_id,
                )
                if existing_reply is not None:
                    # Request was already fully completed; return the existing reply
                    return ChatMessageResponse(
                        conversation_id=conversation_id,
                        message=ChatMessageItem(
                            id=existing_reply.id,
                            role="assistant",
                            content=existing_reply.content,
                            created_at=existing_reply.created_at,
                        ),
                    )

                # Assistant reply was not committed (e.g. inference failed or worker crashed).
                # Resume execution with the existing user message without creating a duplicate.
                user_msg = existing_user_msg
            else:
                # 3. Conversation Thread Resolution
                if request.conversation_id is None:
                    # First turn of a new conversation
                    conversation = await self.conversation_repo.create_conversation(
                        db=db,
                        business_id=business_id,
                        channel=ChannelType.WEB.value,
                        status=ConversationStatus.ACTIVE.value,
                        external_contact_id=owner_key,
                    )
                    conversation_id = conversation.id
                else:
                    # Subsequent turn: verify conversation exists, is active web channel, and matches session owner
                    conversation = await self.conversation_repo.get_by_id(
                        db=db,
                        business_id=business_id,
                        conversation_id=request.conversation_id,
                    )
                    conversation = self._verify_web_conversation_access(
                        conversation,
                        owner_key=owner_key,
                    )
                    existing_turns = await self.message_repo.count_user_messages(
                        db=db,
                        business_id=business_id,
                        conversation_id=conversation.id,
                    )
                    if existing_turns >= get_settings().CHAT_MAX_TURNS_PER_CONVERSATION:
                        raise ChatTurnLimitExceededError()
                    conversation_id = conversation.id

                # 4. DB Transaction 1: Record and commit user message
                try:
                    user_msg, _ = await self.message_repo.create_message_idempotent(
                        db=db,
                        conversation_id=conversation_id,
                        business_id=business_id,
                        role=MessageRole.USER.value,
                        content=request.message,
                        request_id=request_id,
                    )
                    # Commit Transaction 1: user input is durably persisted
                    await db.commit()
                except Exception:
                    await db.rollback()
                    raise

            # 5. Non-Transactional AI Orchestration
            # Retrieve prior conversation history (excluding the current turn)
            recent_db_messages = await self.conversation_repo.get_recent_messages(
                db=db,
                business_id=business_id,
                conversation_id=conversation_id,
                limit=20,
            )
            history = [
                ChatMessage(
                    role=LLMMessageRole.USER if m.role == MessageRole.USER.value else LLMMessageRole.ASSISTANT,
                    content=m.content,
                )
                for m in recent_db_messages
                if m.id != user_msg.id
            ]

            turn_input = AgentTurnInput(
                business_id=business_id,
                channel=ChannelType.WEB,
                message=user_msg.content,
                conversation_id=conversation_id,
                user_id=user_id,
                history=history,
            )

            # Ensure zero open database transactions during external AI inference
            if db.in_transaction():
                await db.commit()

            # Call AI Orchestrator (zero open DB write transactions during external LLM call)
            turn_output: AgentTurnOutput = await self.orchestrator.handle_turn(
                db=db,
                turn_input=turn_input,
                agent_config=agent_config,
                business=business,
                arq_pool=arq_pool,
            )

            # 6. Verify Distributed Lock Lease Before Persistence
            try:
                await lock.assert_held_async()
            except (LeaseLostError, LockConnectionError) as exc:
                logger.error(
                    f"Lock lease verification failed before persistence for request_id={request_id}: {exc}. "
                    "Aborting assistant message persistence."
                )
                raise ChatLeaseLostError() from exc

            # 7. DB Transaction 2: Persist and commit assistant reply
            try:
                assistant_msg, _ = await self.message_repo.create_assistant_reply_idempotent(
                    db=db,
                    conversation_id=conversation_id,
                    business_id=business_id,
                    content=turn_output.response,
                    reply_to_id=user_msg.id,
                )

                # Update conversation language if resolved by orchestrator
                if turn_output.language:
                    await self.conversation_repo.update_language(
                        db=db,
                        business_id=business_id,
                        conversation_id=conversation_id,
                        language=turn_output.language.value,
                    )

                # Commit Transaction 2: assistant response is durably persisted
                await db.commit()
            except Exception:
                await db.rollback()
                raise

            # 8. Assemble Documented Response Structure
            return ChatMessageResponse(
                conversation_id=conversation_id,
                message=ChatMessageItem(
                    id=assistant_msg.id,
                    role="assistant",
                    content=assistant_msg.content,
                    created_at=assistant_msg.created_at,
                ),
            )
        finally:
            # 9. Clean Lock Release (shielded against caller cancellation)
            try:
                await asyncio.shield(lock.release())
            except Exception as exc:
                logger.warning(f"Error releasing lock for request_id={request_id}: {exc}")


chat_service = ChatService()
