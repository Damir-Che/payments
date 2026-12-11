"""Начальная схема: пользователи, платежи, подписки, журнал уведомлений, посещения встреч.

Миграция написана руками, а не сгенерирована автоматически, чтобы явно проговорить
назначение каждого ограничения. Ключевые места:

* ``payments.payment_id`` UNIQUE — единственная настоящая защита от дубля платежа при
  одновременных повторах уведомления. Проверка «сначала SELECT, потом INSERT» на уровне
  приложения от гонки не спасает, поэтому гарантия вынесена в базу.
* ``subscriptions.user_id`` UNIQUE — нужен не только логически, но и технически:
  без него нельзя сделать ``INSERT ... ON CONFLICT (user_id) DO UPDATE`` и продлить
  подписку одним атомарным запросом.

Про CONCURRENTLY: на живой таблице индексы в проде создавались бы отдельной миграцией
с ``CREATE INDEX CONCURRENTLY`` вне транзакции, иначе построение блокирует запись.
Здесь таблицы создаются пустыми в той же миграции, поэтому обычный CREATE INDEX корректен.

Revision ID: 0001
Revises:
Create Date: 2026-08-05

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email", name="users_email_key"),
    )

    op.create_table(
        "payments",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("payment_id", sa.Text(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("payment_id", name="payments_payment_id_key"),
    )
    op.create_index("ix_payments_user_id_created_at", "payments", ["user_id", sa.text("created_at DESC")])

    op.create_table(
        "subscriptions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('active', 'expired')", name="ck_subscriptions_status"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", name="subscriptions_user_id_key"),
    )
    op.create_index(
        "ix_subscriptions_active_expires_at",
        "subscriptions",
        ["expires_at"],
        postgresql_where=sa.text("status = 'active'"),
    )

    op.create_table(
        "webhook_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("event_key", sa.Text(), nullable=True),
        sa.Column("raw_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "headers",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("request_ip", postgresql.INET(), nullable=True),
        sa.Column("signature_valid", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column(
            "data_errors",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column("linked_payment_id", sa.BigInteger(), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('received', 'processed', 'duplicate', 'ignored', 'failed', 'unauthorized')",
            name="ck_webhook_events_status",
        ),
        sa.ForeignKeyConstraint(["linked_payment_id"], ["payments.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_webhook_events_created_at", "webhook_events", [sa.text("created_at DESC")])
    op.create_index(
        "ix_webhook_events_status_created_at",
        "webhook_events",
        ["status", sa.text("created_at DESC")],
    )
    op.create_index("ix_webhook_events_event_key", "webhook_events", ["event_key"])

    op.create_table(
        "meetings_attendance",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    # Индекс под query.sql: поиск «были ли посещения у пользователя за последние 30 дней».
    op.create_index(
        "ix_meetings_attendance_user_id_date",
        "meetings_attendance",
        ["user_id", sa.text("date DESC")],
    )


def downgrade() -> None:
    op.drop_table("meetings_attendance")
    op.drop_table("webhook_events")
    op.drop_table("subscriptions")
    op.drop_table("payments")
    op.drop_table("users")
