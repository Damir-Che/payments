.DEFAULT_GOAL := help
.PHONY: help up down logs restart test lint format migrate seed demo psql clean

help: ## Показать список команд
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

up: ## Поднять всё: базу, API и админку
	docker compose up --build -d
	@echo ""
	@echo "  API и Swagger  http://localhost:8000/docs"
	@echo "  Админка        http://localhost:5173  (admin / admin)"
	@echo ""

down: ## Остановить и убрать контейнеры вместе с данными
	docker compose down -v

logs: ## Смотреть логи API
	docker compose logs -f api

restart: ## Пересобрать и перезапустить API
	docker compose up --build -d api

test: ## Прогнать тесты (нужна поднятая база)
	cd backend && pytest -v

lint: ## Проверить стиль и формат
	cd backend && ruff check . && ruff format --check .

format: ## Отформатировать код
	cd backend && ruff format . && ruff check --fix .

migrate: ## Накатить миграции
	cd backend && alembic upgrade head

seed: ## Завести демонстрационных пользователей
	docker compose exec api python -m app.seed

demo: ## Показать идемпотентность: один и тот же вебхук три раза подряд
	# Через bash, а не ./scripts/...: часть распаковщиков zip не восстанавливает бит
	# исполнения, и запуск напрямую падал бы с «Permission denied» на первой же команде.
	bash ./scripts/demo_webhook.sh

psql: ## Открыть psql в контейнере базы
	docker compose exec postgres psql -U postgres -d subscriptions

clean: ## Убрать временные файлы
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -type d -name .pytest_cache -prune -exec rm -rf {} +
	find . -type d -name .ruff_cache -prune -exec rm -rf {} +
