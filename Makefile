.PHONY: test lint migrate api orchestrator

test:
	pytest tests/ -x

lint:
	ruff check controlplane/ tests/

migrate:
	python -m controlplane.cli migrate

api:
	python -m controlplane.cli api

orchestrator:
	python -m controlplane.cli orchestrator
