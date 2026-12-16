"""AgentDesk Repositories Package."""

from app.repositories.user_repository import user_repository, UserRepository
from app.repositories.session_repository import session_repository, SessionRepository
from app.repositories.business_repository import business_repository, BusinessRepository
from app.repositories.business_member_repository import (
    business_member_repository,
    BusinessMemberRepository,
)
from app.repositories.knowledge_file_repository import (
    knowledge_file_repository,
    KnowledgeFileRepository,
)
from app.repositories.knowledge_repository import (
    knowledge_repository,
    KnowledgeRepository,
)
from app.repositories.conversation_repository import (
    conversation_repository,
    ConversationRepository,
)
from app.repositories.message_repository import (
    message_repository,
    MessageRepository,
)
from app.repositories.agent_config import (
    agent_config_repository,
    AgentConfigRepository,
)
from app.repositories.whatsapp_integration_repository import (
    whatsapp_integration_repository,
    WhatsAppIntegrationRepository,
)
from app.repositories.webhook_event_repository import (
    webhook_event_repository,
    WebhookEventRepository,
)
from app.repositories.analytics_repository import (
    analytics_repository,
    AnalyticsRepository,
)
from app.repositories.notification_repository import (
    notification_delivery_outbox_repository,
    NotificationDeliveryOutboxRepository,
    notification_repository,
    NotificationRepository,
)

__all__ = [
    "user_repository",
    "UserRepository",
    "session_repository",
    "SessionRepository",
    "business_repository",
    "BusinessRepository",
    "business_member_repository",
    "BusinessMemberRepository",
    "knowledge_file_repository",
    "KnowledgeFileRepository",
    "knowledge_repository",
    "KnowledgeRepository",
    "conversation_repository",
    "ConversationRepository",
    "message_repository",
    "MessageRepository",
    "agent_config_repository",
    "AgentConfigRepository",
    "whatsapp_integration_repository",
    "WhatsAppIntegrationRepository",
    "webhook_event_repository",
    "WebhookEventRepository",
    "analytics_repository",
    "AnalyticsRepository",
    "notification_repository",
    "NotificationRepository",
    "notification_delivery_outbox_repository",
    "NotificationDeliveryOutboxRepository",
]

