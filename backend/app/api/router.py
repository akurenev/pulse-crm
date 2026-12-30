from fastapi import APIRouter

from app.api import android, auth, crm, deal_exports, events, push, security_controls
from app.integrations import (
    admin_api,
    amocrm_api,
    attachments_api,
    consents_api,
    dadata_api,
    dadata_bulk,
    max_media,
    max_transport_invites,
    mcp_api,
    operations_api,
    quick_replies_api,
    subscription_import_api,
    support_analytics,
    support_api,
    topic_api,
)
from app.integrations import api as integrations_api
from app.mail import api as mail_api

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(auth.users_router)
api_router.include_router(android.router)
api_router.include_router(deal_exports.router)
api_router.include_router(crm.router)
api_router.include_router(events.router)
api_router.include_router(push.router)
api_router.include_router(security_controls.router)
api_router.include_router(integrations_api.router)
api_router.include_router(attachments_api.router)
api_router.include_router(consents_api.router)
api_router.include_router(admin_api.router)
api_router.include_router(amocrm_api.router)
api_router.include_router(dadata_api.router)
api_router.include_router(dadata_bulk.router)
api_router.include_router(mcp_api.router)
api_router.include_router(operations_api.router)
api_router.include_router(quick_replies_api.router)
api_router.include_router(subscription_import_api.router)
api_router.include_router(mail_api.router)
api_router.include_router(max_media.router)
api_router.include_router(max_transport_invites.router)
api_router.include_router(topic_api.router)
api_router.include_router(support_api.router)
api_router.include_router(support_analytics.router)
