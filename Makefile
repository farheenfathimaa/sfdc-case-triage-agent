PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)

.PHONY: install test run check-salesforce seed docker-up docker-down clean

install:
	$(PYTHON) -m pip install -r requirements-dev.txt

test:
	MOCK_LLM=true OTEL_ENABLED=false $(PYTHON) -m pytest -q

run:
	$(PYTHON) -m uvicorn sfdc_triage.app:app --host 0.0.0.0 --port 8000 --reload

check-salesforce:
	$(PYTHON) scripts/check_salesforce.py

seed:
	$(PYTHON) scripts/seed_cases.py

docker-up:
	docker compose up --build

docker-down:
	docker compose down -v

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf .pytest_cache .coverage htmlcov data/approvals.sqlite3
