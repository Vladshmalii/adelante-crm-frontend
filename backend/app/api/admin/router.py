"""Admin API — агрегатор доменных роутеров. Base URL: /api/admin/v1."""

from fastapi import APIRouter

from app.api.admin.accounts import router as accounts_router
from app.api.admin.audit import router as audit_router
from app.api.admin.auth import router as auth_router
from app.api.admin.calendar import router as calendar_router
from app.api.admin.certificates import router as certificates_router
from app.api.admin.checkout import router as checkout_router
from app.api.admin.clients import router as clients_router
from app.api.admin.finance_journal import router as finance_journal_router
from app.api.admin.finances import router as finances_router
from app.api.admin.finances import sales_router as finances_sales_router
from app.api.admin.imports import router as imports_router
from app.api.admin.inventory import router as inventory_router
from app.api.admin.inventory_journal import router as inventory_journal_router
from app.api.admin.loyalty import router as loyalty_router
from app.api.admin.network import router as network_router
from app.api.admin.records import router as records_router
from app.api.admin.reports import router as reports_router
from app.api.admin.reviews import router as reviews_router
from app.api.admin.services import router as services_router
from app.api.admin.services_altegio import router as services_altegio_router
from app.api.admin.settings import router as settings_router
from app.api.admin.shifts import router as shifts_router
from app.api.admin.staff import router as staff_router
from app.api.admin.subscriptions import router as subscriptions_router
from app.api.admin.telegram import router as telegram_router

router = APIRouter(prefix="/api/admin/v1")

router.include_router(auth_router)
# До records: /records/daily-summary не должен попасть в /records/{record_id}
router.include_router(calendar_router)
router.include_router(records_router)
router.include_router(staff_router)
router.include_router(network_router)
router.include_router(clients_router)
router.include_router(accounts_router)
router.include_router(loyalty_router)
router.include_router(certificates_router)
router.include_router(subscriptions_router)
router.include_router(services_router)
router.include_router(services_altegio_router)
router.include_router(reviews_router)
router.include_router(audit_router)
router.include_router(checkout_router)
router.include_router(finances_router)
router.include_router(finance_journal_router)
router.include_router(finances_sales_router)
router.include_router(inventory_router)
router.include_router(inventory_journal_router)
router.include_router(imports_router)
router.include_router(reports_router)
router.include_router(settings_router)
router.include_router(shifts_router)
router.include_router(telegram_router)
