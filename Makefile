# Fault-Tolerant AI Job Processor — developer tasks
PY      ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
COMPOSE ?= docker compose
API_URL ?= http://localhost:18000
WORKERS ?= 2
N       ?=

.PHONY: help up down clean logs ps build test-unit test-integration test seed data reset experiments load

help:
	@echo "up | down | clean | logs | ps | test-unit | test-integration | seed | data | reset | experiments | load"

build:
	$(COMPOSE) build

up:            ## build and start the whole stack (WORKERS=2 by default)
	$(COMPOSE) up -d --build --wait --scale worker=$(WORKERS)

down:
	$(COMPOSE) down

clean:         ## stop and delete volumes (ONLY project ftjobs)
	$(COMPOSE) down -v

logs:
	$(COMPOSE) logs -f --tail=200

ps:
	$(COMPOSE) ps

test-unit:
	$(PY) -m pytest tests/unit -q

test-integration:
	API_URL=$(API_URL) $(PY) -m pytest tests/integration -m integration -q

test: test-unit test-integration

data:          ## regenerate data/documents.jsonl
	$(PY) scripts/generate_documents.py

seed: data     ## submit documents to the running API (N=100 to limit)
	$(PY) scripts/seed.py $(if $(N),--n $(N),)

reset:         ## truncate tables + delete the job streams (no FLUSHALL)
	$(PY) scripts/reset.py

experiments:   ## run all experiments, writes results/*.json and results/SUMMARY.md
	$(PY) scripts/experiments/run_all.py

load:          ## headless locust run (60s, 50 users)
	$(PY) -m locust -f locustfile.py --headless -u 50 -r 10 -t 60s --host $(API_URL) --csv results/locust
