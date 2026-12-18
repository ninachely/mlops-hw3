CONFIG ?= baseline
ROOT ?= results
CONCURRENCY ?= 4
REPEATS ?= 2
MODE ?= $(shell if command -v docker >/dev/null; then echo docker; else echo native; fi)
PROFILE ?= cpu
DC = CONFIG=$(CONFIG) docker compose
PY = .venv/bin/python
.PHONY: init infra up seed health test eval load dev down clean cli rebuild switch demo gate score judge

init:
	python3 scripts/init_env.py
	mkdir -p runs .local/models
	python3 scripts/models.py tokenizer.json e5.onnx

ifeq ($(MODE),native)
RUN = $(PY)
infra: init
	uv sync --frozen --extra native
	$(PY) scripts/postgres.py up
	$(PY) -m nimbus.seed
	AGENT_CONFIG=$(CONFIG) $(PY) scripts/native.py restart desk api
up: infra
	sh scripts/mac_llama.sh
	$(PY) scripts/models.py qwen.gguf
	$(PY) scripts/native.py up llm
switch:
	AGENT_CONFIG=$(CONFIG) $(PY) scripts/native.py restart api
down:
	$(PY) scripts/native.py down
	$(PY) scripts/postgres.py down
clean: down
	$(PY) -c 'from pathlib import Path; import shutil; p=Path(".local/pg"); p.is_dir() and shutil.rmtree(p)'
else ifeq ($(MODE),docker)
RUN = $(DC) exec -T api python
infra: init
	$(DC) build seed
	$(DC) up -d --no-build --wait api
up: infra
ifeq ($(PROFILE),cpu)
	python3 scripts/models.py qwen.gguf
	$(DC) --profile cpu up -d --build --wait llm
endif
switch:
	$(DC) up -d --no-deps --force-recreate --wait api
down:
	$(DC) --profile cpu down
clean:
	$(DC) --profile cpu down -v
else
$(error MODE must be native or docker)
endif

seed:
	$(RUN) -m nimbus.seed
rebuild:
	$(RUN) -m nimbus.seed --memory
health:
	$(RUN) -m scripts.health
test:
	$(RUN) tools/validate_data.py
	$(RUN) -m pytest -q
dev:
	$(RUN) -m scripts.bench eval --dev --config $(CONFIG) --repeats 1
eval:
	$(RUN) -m scripts.bench eval --config $(CONFIG) --repeats $(REPEATS)
load:
	$(RUN) -m scripts.bench load --config $(CONFIG) --concurrency $(CONCURRENCY)
cli:
	$(RUN) -m nimbus.client $(ARGS)
demo:
	$(RUN) -m pytest -q -s tests/test_index.py::test_reindex
	$(RUN) -m scripts.demo
score:
	$(RUN) -m scripts.score $(ROOT)
judge:
	$(RUN) -m scripts.second_opinion --root $(ROOT)
gate: test
	$(RUN) -m scripts.gate $(ROOT)

.PHONY: verify-seed
verify-seed:
	$(RUN) -m scripts.persistence

.PHONY: challenge
challenge:
	$(RUN) -m scripts.challenge

.PHONY: regrade
regrade:
	git archive --format=tar 3d2aab07d23168e41b7474a46e13543007617790 results/eval | $(RUN) -m scripts.regrade $(ROOT)

.PHONY: negative
negative:
	$(RUN) -m scripts.negative $(ROOT)

.PHONY: strict strict-check
strict:
	$(RUN) -m scripts.strict probe
	$(RUN) -m scripts.strict holdout

strict-check:
	$(RUN) -m scripts.strict probe --out $(ROOT)/strict-before --check
	$(RUN) -m scripts.strict probe --out $(ROOT)/strict --check --require-pass
	$(RUN) -m scripts.strict holdout --out $(ROOT)/strict --check --require-pass

.PHONY: evidence
evidence:
	$(RUN) -m scripts.evidence $(ROOT)
