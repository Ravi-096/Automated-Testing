PYTHON := $(shell if [ -x .venv/bin/python ]; then echo .venv/bin/python; else echo python3; fi)
WEBTEST := $(shell if [ -x .venv/bin/webtest ]; then echo .venv/bin/webtest; else echo webtest; fi)

.PHONY: test lint coverage demo clean

test:
	$(PYTHON) -m pytest
	$(PYTHON) -m ruff check webtest tests

lint:
	$(PYTHON) -m ruff check webtest tests

coverage:
	$(PYTHON) -m pytest --cov=webtest --cov-report=term-missing

demo:
	docker compose -f docker-compose.target.yml up -d
	@echo "Waiting for OWASP Juice Shop on http://localhost:3000 ..."
	@for i in $$(seq 1 30); do \
		if curl -sf http://localhost:3000 >/dev/null; then \
			echo "Juice Shop ready."; \
			break; \
		fi; \
		sleep 2; \
	done
	- $(WEBTEST) all --config config.yaml --output-dir .webtest/report
	docker compose -f docker-compose.target.yml down -v

clean:
	rm -rf .webtest artifacts .pytest_cache .ruff_cache .coverage htmlcov

