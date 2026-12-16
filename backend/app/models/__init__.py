"""AgentDesk Database Models Package.

Application domain models for multi-tenant business isolation.
"""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """SQLAlchemy Declarative Base."""
    pass


from app.models.user import User  # noqa: E402
from app.models.business import Business  # noqa: E402
from app.models.business_member import BusinessMember, MemberRole  # noqa: E402
from app.models.session import (  # noqa: E402
    SESSION_SCOPE_FULL,
    SESSION_SCOPE_VERIFICATION,
    VALID_SESSION_SCOPES,
    UserSession,
)
from app.models.password_reset_token import PasswordResetToken  # noqa: E402
from app.models.knowledge_file import KnowledgeFile, KnowledgeFileStatus  # noqa: E402
from app.models.knowledge import (  # noqa: E402
    KnowledgeBaseEntry,
    KnowledgeSourceType,
    KnowledgeLanguage,
    EMBEDDING_VECTOR_DIMENSION,
)
from app.models.conversation import (  # noqa: E402
    Conversation,
    ConversationChannel,
    ConversationStatus,
)
from app.models.message import (  # noqa: E402
    Message,
    MessageDeliveryStatus,
    MessageRole,
    VALID_MESSAGE_DELIVERY_STATUSES,
)
from app.models.agent_config import (  # noqa: E402
    AgentConfig,
    DEFAULT_LANGUAGE_PRIORITY,
    DEFAULT_TONE,
)
from app.models.lead import (  # noqa: E402
    Lead,
    LeadScore,
    LeadStatus,
    VALID_LEAD_SCORES,
    VALID_LEAD_STATUSES,
)
from app.models.lead_notification_outbox import (  # noqa: E402
    LeadNotificationOutbox,
    OutboxEventType,
    OutboxStatus,
    VALID_OUTBOX_EVENT_TYPES,
    VALID_OUTBOX_STATUSES,
)
from app.models.appointment import (  # noqa: E402
    ACTIVE_APPOINTMENT_STATUSES,
    Appointment,
    AppointmentStatus,
    NON_BLOCKING_APPOINTMENT_STATUSES,
    PERMITTED_APPOINTMENT_STATUS_TRANSITIONS,
    VALID_APPOINTMENT_STATUSES,
)
from app.models.whatsapp_integration import WhatsAppIntegration  # noqa: E402
from app.models.webhook_event import (  # noqa: E402
    WebhookEvent,
    WebhookEventStatus,
    VALID_WEBHOOK_EVENT_STATUSES,
)
from app.models.analytics_snapshot import AnalyticsSnapshot  # noqa: E402
from app.models.notification import (  # noqa: E402
    Notification,
    NotificationChannel,
    NotificationDeliveryOutbox,
    NotificationDeliveryStatus,
    NotificationEventType,
    NotificationSeverity,
    VALID_NOTIFICATION_CHANNELS,
    VALID_NOTIFICATION_DELIVERY_STATUSES,
    VALID_NOTIFICATION_EVENT_TYPES,
    VALID_NOTIFICATION_SEVERITIES,
    default_notification_event_preferences,
)

__all__ = [
    "Base",
    "User",
    "Business",
    "BusinessMember",
    "MemberRole",
    "UserSession",
    "SESSION_SCOPE_FULL",
    "SESSION_SCOPE_VERIFICATION",
    "VALID_SESSION_SCOPES",
    "PasswordResetToken",
    "KnowledgeFile",
    "KnowledgeFileStatus",
    "KnowledgeBaseEntry",
    "KnowledgeSourceType",
    "KnowledgeLanguage",
    "EMBEDDING_VECTOR_DIMENSION",
    "Conversation",
    "ConversationChannel",
    "ConversationStatus",
    "Message",
    "MessageDeliveryStatus",
    "MessageRole",
    "VALID_MESSAGE_DELIVERY_STATUSES",
    "AgentConfig",
    "DEFAULT_LANGUAGE_PRIORITY",
    "DEFAULT_TONE",
    "Lead",
    "LeadScore",
    "LeadStatus",
    "VALID_LEAD_SCORES",
    "VALID_LEAD_STATUSES",
    "LeadNotificationOutbox",
    "OutboxEventType",
    "OutboxStatus",
    "VALID_OUTBOX_EVENT_TYPES",
    "VALID_OUTBOX_STATUSES",
    "Appointment",
    "AppointmentStatus",
    "VALID_APPOINTMENT_STATUSES",
    "ACTIVE_APPOINTMENT_STATUSES",
    "NON_BLOCKING_APPOINTMENT_STATUSES",
    "PERMITTED_APPOINTMENT_STATUS_TRANSITIONS",
    "WhatsAppIntegration",
    "WebhookEvent",
    "WebhookEventStatus",
    "VALID_WEBHOOK_EVENT_STATUSES",
    "AnalyticsSnapshot",
    "Notification",
    "NotificationChannel",
    "NotificationDeliveryOutbox",
    "NotificationDeliveryStatus",
    "NotificationEventType",
    "NotificationSeverity",
    "VALID_NOTIFICATION_CHANNELS",
    "VALID_NOTIFICATION_DELIVERY_STATUSES",
    "VALID_NOTIFICATION_EVENT_TYPES",
    "VALID_NOTIFICATION_SEVERITIES",
    "default_notification_event_preferences",
]
