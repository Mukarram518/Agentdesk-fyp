"""AgentDesk API v1 Consolidated Router."""

from fastapi import APIRouter
from app.api.health import router as health_router
from app.api.v1.auth import router as auth_router
from app.api.v1.business import router as business_router
from app.api.v1.knowledge import router as knowledge_router
from app.api.v1.agents import router as agents_router
from app.api.v1.appointments import router as appointments_router
from app.api.v1.conversations import router as conversations_router
from app.api.v1.dashboard import router as dashboard_router
from app.api.v1.analytics import router as analytics_router
from app.api.v1.integrations import router as integrations_router
from app.api.v1.leads import router as leads_router
from app.api.v1.notifications import router as notifications_router
from app.api.v1.search import router as search_router
from app.api.v1.webhooks import router as webhooks_router
from app.api.v1.voice import router as voice_router
from app.api.routes.chat import router as chat_router
from app.api.routes.internal_widget import router as internal_widget_router

api_v1_router = APIRouter()

# Mount health routes under v1 (/api/v1/health)
api_v1_router.include_router(health_router)

# Mount authentication routes under v1 (/api/v1/auth)
api_v1_router.include_router(auth_router, prefix="/auth", tags=["Authentication"])

# Mount business routes under v1 (/api/v1/businesses)
api_v1_router.include_router(business_router, prefix="/businesses", tags=["Businesses"])

# Mount knowledge base routes under v1 (/api/v1/knowledge)
api_v1_router.include_router(knowledge_router, prefix="/knowledge", tags=["Knowledge"])

# Mount agent configuration routes under v1 (/api/v1/agents)
api_v1_router.include_router(agents_router, prefix="/agents", tags=["Agents"])

# Mount Lead Inbox and CSV export routes under v1 (/api/v1/leads)
api_v1_router.include_router(leads_router, prefix="/leads", tags=["Leads"])

# Mount Notification and preference routes under v1 (/api/v1/notifications)
api_v1_router.include_router(notifications_router, prefix="/notifications", tags=["Notifications"])

# Mount Global Search routes under v1 (/api/v1/search)
api_v1_router.include_router(search_router, prefix="/search", tags=["Search"])

# Mount Appointment management routes under v1 (/api/v1/appointments)
api_v1_router.include_router(appointments_router, prefix="/appointments", tags=["Appointments"])

# Mount Conversation History routes under v1 (/api/v1/conversations)
api_v1_router.include_router(conversations_router, prefix="/conversations", tags=["Conversations"])

# Mount Owner Dashboard routes under v1 (/api/v1/dashboard)
api_v1_router.include_router(dashboard_router, prefix="/dashboard", tags=["Dashboard"])

# Mount Owner Analytics routes under v1 (/api/v1/analytics)
api_v1_router.include_router(analytics_router, prefix="/analytics", tags=["Analytics"])

# Mount Integrations routes under v1 (/api/v1/integrations)
api_v1_router.include_router(integrations_router, prefix="/integrations", tags=["Integrations"])

# Mount Webhook routes under v1 (/api/v1/webhooks)
api_v1_router.include_router(webhooks_router, prefix="/webhooks", tags=["Webhooks"])

# Mount web chat routes under v1 (/api/v1/chat)
api_v1_router.include_router(chat_router, prefix="/chat", tags=["Chat"])

# Mount Voice session routes under v1 (/api/v1/voice)
api_v1_router.include_router(voice_router, prefix="/voice", tags=["Voice"])

# Mount internal server-to-server widget config routes under v1 (/api/v1/internal/widget)
api_v1_router.include_router(
    internal_widget_router,
    prefix="/internal/widget",
    include_in_schema=False,
)

