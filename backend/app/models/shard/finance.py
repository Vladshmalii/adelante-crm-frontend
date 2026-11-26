"""Финансовый домен салона (страница finances).

Оплата визита (POST /records/{id}/payment) создаёт Receipt с разбивкой по
методам оплаты и FinanceOperation(income) на каждую часть. Балансы касс не
хранятся — считаются по операциям своей кассы.

Системные способы оплаты «Особовий рахунок» (account) и «Кешбек» (bonus) —
по одному в салоне, без кассы: деньги по ним лежат на счетах клиента в
Master DB, операции по ним пишутся с cash_register_id = NULL и в балансы
касс не входят (backend/docs/loyalty-accounts.md, раздел 4.3).

Системный «Сертифікат» (certificate) — погашение подарочного сертификата: остаток
на счёте сертификата в Master DB, без кассы; выручка признана при продаже, поэтому
приходной операции у этой части чека нет (backend/docs/certificates.md, раздел 5).
"""

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Index, Numeric, String, Uuid, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import ShardBase, str_enum
from app.models.shard.inventory import ProductSaleMode, ProductUnit
from app.models.shard.record import DiscountSource


class PaymentMethodType(enum.StrEnum):
    CASH = "cash"
    CARD = "card"
    ONLINE = "online"
    CERTIFICATE = "certificate"  # системный «Сертифікат» — погашение подарочного сертификата
    BONUS = "bonus"  # системный «Кешбек» — оплата с кешбек-рахунку карты
    ACCOUNT = "account"  # системный «Особовий рахунок» — депозит или долг клиента
    TIPS = "tips"
    OTHER = "other"


# Системные способы оплаты: по одному в салоне, без кассы, не редактируются
SYSTEM_METHOD_TYPES = (
    PaymentMethodType.ACCOUNT,
    PaymentMethodType.BONUS,
    PaymentMethodType.CERTIFICATE,
)


class CommissionType(enum.StrEnum):
    NONE = "none"
    PERCENTAGE = "percentage"
    FIXED = "fixed"


class CommissionPayer(enum.StrEnum):
    CLIENT = "client"
    SALON = "salon"
    SPLIT = "split"


class OperationType(enum.StrEnum):
    INCOME = "income"
    EXPENSE = "expense"
    TRANSFER = "transfer"


class OperationStatus(enum.StrEnum):
    COMPLETED = "completed"
    PENDING = "pending"
    CANCELLED = "cancelled"


class DocumentType(enum.StrEnum):
    RECEIPT = "receipt"
    INVOICE = "invoice"
    EXPENSE = "expense"
    INCOME = "income"
    ACT = "act"


class DocumentContentType(enum.StrEnum):
    SERVICES = "services"
    PRODUCTS = "products"
    MIXED = "mixed"


class DocumentStatus(enum.StrEnum):
    DRAFT = "draft"
    ISSUED = "issued"
    PAID = "paid"
    CANCELLED = "cancelled"


class ReceiptStatus(enum.StrEnum):
    PAID = "paid"
    PARTIAL = "partial"
    CANCELLED = "cancelled"


class ReceiptSource(enum.StrEnum):
    WEB = "web"
    MOBILE = "mobile"
    POS = "pos"


class CashRegister(ShardBase):
    __tablename__ = "cash_registers"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128))
    location: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ExpenseCategory(ShardBase):
    """Категория расходов (справочник для выпадающего списка «Витрата»).

    В операции хранится снапшот названия (`FinanceOperation.category`), не FK:
    дашборд группирует расходы по строке. Переименование категории переписывает
    снапшот в операциях-расходах, удаление — нет (история остаётся как была).
    Название уникально без учёта регистра.
    """

    __tablename__ = "expense_categories"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


Index("uq_expense_categories_lower_name", func.lower(ExpenseCategory.name), unique=True)


class PaymentMethod(ShardBase):
    __tablename__ = "payment_methods"
    __table_args__ = (
        Index(
            "uq_payment_methods_system_type",
            "type",
            unique=True,
            postgresql_where=text("type IN ('account', 'bonus', 'certificate')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128))
    type: Mapped[PaymentMethodType] = mapped_column(str_enum(PaymentMethodType, 16))
    cash_register_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("cash_registers.id"))

    commission_type: Mapped[CommissionType] = mapped_column(
        str_enum(CommissionType, 16), default=CommissionType.NONE
    )
    commission_value: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal(0))
    commission_payer: Mapped[CommissionPayer] = mapped_column(
        str_enum(CommissionPayer, 16), default=CommissionPayer.SALON
    )

    available_online: Mapped[bool] = mapped_column(default=False)
    allow_partial_payment: Mapped[bool] = mapped_column(default=True)
    allow_tips: Mapped[bool] = mapped_column(default=False)
    sort_order: Mapped[int] = mapped_column(default=0)
    is_active: Mapped[bool] = mapped_column(default=True)

    @property
    def is_system(self) -> bool:
        return self.type in SYSTEM_METHOD_TYPES


class FinanceDocument(ShardBase):
    __tablename__ = "finance_documents"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    type: Mapped[DocumentType] = mapped_column(str_enum(DocumentType, 16))
    number: Mapped[str] = mapped_column(String(64), unique=True)
    date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    content_type: Mapped[DocumentContentType] = mapped_column(
        str_enum(DocumentContentType, 16),
        default=DocumentContentType.SERVICES,
    )
    counterparty: Mapped[str | None] = mapped_column(String(255))
    comment: Mapped[str | None] = mapped_column(String(2000))
    status: Mapped[DocumentStatus] = mapped_column(
        str_enum(DocumentStatus, 16), default=DocumentStatus.DRAFT
    )
    author_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    author_name: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Receipt(ShardBase):
    __tablename__ = "receipts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    number: Mapped[str] = mapped_column(String(64), unique=True)
    date: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    # NULL — чек целиком оплачен способами без кассы (со счёта, кешбэком)
    cash_register_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("cash_registers.id"))
    # Ссылки на Master DB (client) и на запись этого шарда
    client_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    client_name: Mapped[str | None] = mapped_column(String(255))
    record_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("records.id"))
    document_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("finance_documents.id"))
    # Снапшот: карта лояльности клиента, действовавшая в салоне при оплате (Master DB)
    loyalty_card_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)

    # Снапшот скидки: subtotal — «Продано» (до бонусных услуг и скидки; null у старых
    # чеков — равно amount), amount — итог к оплате
    subtotal: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    discount_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), default=Decimal(0), server_default="0"
    )
    discount_source: Mapped[DiscountSource] = mapped_column(
        str_enum(DiscountSource, 16), default=DiscountSource.NONE, server_default="none"
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    # Товары в amount — сумма paid_amount строк receipt_product_lines; отчёты по
    # мастерам и услугам считают выручку без них (product-sales.md, раздел 5)
    products_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), default=Decimal(0), server_default="0"
    )
    status: Mapped[ReceiptStatus] = mapped_column(
        str_enum(ReceiptStatus, 16), default=ReceiptStatus.PAID
    )
    source: Mapped[ReceiptSource] = mapped_column(
        str_enum(ReceiptSource, 16), default=ReceiptSource.WEB
    )
    author_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    author_name: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    payments: Mapped[list["ReceiptPayment"]] = relationship(
        back_populates="receipt", cascade="all, delete-orphan", lazy="selectin"
    )


class ReceiptPayment(ShardBase):
    """Разбивка чека по методам оплаты (mixed: наличные + карта)."""

    __tablename__ = "receipt_payments"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    receipt_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("receipts.id"), index=True)
    payment_method_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("payment_methods.id"))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))

    receipt: Mapped[Receipt] = relationship(back_populates="payments")


class ReceiptCertificateLine(ShardBase):
    """Строка чека — проданный подарочный сертификат (certificates.md, 3.2).

    Одна строка — один сертификат: «2 шт.» — две строки и два кода. Шаблон и
    сертификат живут в Master DB — ссылки без FK; certificate_id заполняется
    выпуском при оплате чека.
    """

    __tablename__ = "receipt_certificate_lines"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    receipt_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("receipts.id"), index=True)
    template_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    name: Mapped[str] = mapped_column(String(255))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    certificate_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ReceiptSubscriptionLine(ShardBase):
    """Строка чека — проданный абонемент (subscriptions.md, 3.2). Одна строка — один абонемент.

    Тип и абонемент живут в Master DB — ссылки без FK; subscription_id заполняется
    выпуском при оплате чека. amount — цена типа, paid_amount — после скидки.
    """

    __tablename__ = "receipt_subscription_lines"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    receipt_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("receipts.id"), index=True)
    type_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    name: Mapped[str] = mapped_column(String(255))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    paid_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    subscription_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ReceiptProductLine(ShardBase):
    """Строка чека — товар со склада в одном режиме (product-sales.md, раздел 2).

    Все значения — снимок на момент продажи. Списание — движение sale (movement_id);
    отмена чека возвращает товар обратным движением с cancels_movement_id.
    """

    __tablename__ = "receipt_product_lines"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    receipt_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("receipts.id"), index=True)
    # Товар не удаляется физически (мягкое удаление) — FK безопасен
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    sku: Mapped[str] = mapped_column(String(64))
    unit: Mapped[ProductUnit] = mapped_column(str_enum(ProductUnit, 8))
    mode: Mapped[ProductSaleMode] = mapped_column(str_enum(ProductSaleMode, 16))
    # Как ввели (2 бутылки или 250 мл) и в единице карточки (2000 или 250)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3))
    base_quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3))
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    # unit_price × quantity до скидки; paid_amount — после скидки
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    paid_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    # cost_price × base_quantity; null — себестоимость не задана
    cost_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    movement_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("stock_movements.id"), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FinanceOperation(ShardBase):
    __tablename__ = "finance_operations"
    __table_args__ = (Index("ix_finance_operations_date", "date"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    type: Mapped[OperationType] = mapped_column(str_enum(OperationType, 16))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    category: Mapped[str | None] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(String(2000))
    date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[OperationStatus] = mapped_column(
        str_enum(OperationStatus, 16),
        default=OperationStatus.COMPLETED,
    )

    payment_method_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("payment_methods.id"))
    cash_register_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("cash_registers.id"))
    # Только для transfer: касса-получатель (cash_register_id — касса-отправитель)
    target_cash_register_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("cash_registers.id")
    )
    client_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    record_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("records.id"))
    receipt_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("receipts.id"))
    document_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("finance_documents.id"))

    # Импорт журнала из Altegio (backend/docs/altegio-finances.md): контрагент текстом
    # и № документа внешней системы; import_batch_id — пакет, по нему импорт откатывается.
    counterparty: Mapped[str | None] = mapped_column(String(255))
    document_number: Mapped[str | None] = mapped_column(String(64))
    import_batch_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("import_batches.id"), index=True
    )

    author_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    author_name: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Мягкое удаление (DELETE /finances/operations/{id}): удалённая операция пропадает
    # из списков, балансов касс, дашборда и выгрузок; её история остаётся в audit_log.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @classmethod
    def alive(cls):
        """Фильтр «не удалена» — обязателен во всех выборках операций."""
        return cls.deleted_at.is_(None)
