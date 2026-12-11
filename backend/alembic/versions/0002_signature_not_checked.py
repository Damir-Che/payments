"""Третье состояние для signature_valid: проверка не проводилась.

Колонка была NOT NULL со значением по умолчанию false, и при выключенной проверке подписи
в неё писалось true. То есть журнал утверждал факт проверки, которой не было.

Само по себе это враньё в журнале, но хуже другое: на эту же колонку опирается запрет
переобрабатывать уведомления с непрошедшей подписью. Пока проверка выключена, все события
помечаются как подписанные, и после её включения весь накопленный за это время объём
остаётся переигрываемым из админки.

NULL теперь означает «не проверяли». Существующие строки переводятся в NULL: они были
записаны старым кодом, и утверждать про них, что подпись сходилась, оснований нет.

Оговорка про живую таблицу. ALTER COLUMN берёт ACCESS EXCLUSIVE, и следом в той же
транзакции идёт UPDATE по всему журналу — а журнал здесь самая горячая на запись таблица.
На работающем сервисе приём уведомлений встал бы на всё время апдейта, statement_timeout
превратил бы это в поток 500-х, а 500 для банка означает «повтори». Здесь это безопасно
только потому, что миграция накатывается на пустую или крошечную таблицу. На настоящем
объёме backfill выносят отдельной ревизией и гонят батчами вне общей транзакции.

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "webhook_events",
        "signature_valid",
        existing_type=sa.Boolean(),
        nullable=True,
        server_default=None,
    )
    # Старые строки не несут достоверного значения: true в них означало не «проверили
    # и сошлось», а «проверку не проводили». Приводим к честному NULL.
    op.execute("UPDATE webhook_events SET signature_valid = NULL WHERE signature_valid IS TRUE")


def downgrade() -> None:
    op.execute("UPDATE webhook_events SET signature_valid = false WHERE signature_valid IS NULL")
    op.alter_column(
        "webhook_events",
        "signature_valid",
        existing_type=sa.Boolean(),
        nullable=False,
        server_default=sa.text("false"),
    )
