IMAGE ?= voiceguard:1.0.0
CALLS ?= 20000
SEED  ?= 2026

.PHONY: run build test local local-test stream audit clean

## One command: build the image (runs the test suite) and run the full pipeline.
run: build
	mkdir -p reports
	docker run --rm -v "$(CURDIR)/reports:/app/reports" $(IMAGE) run --calls $(CALLS) --seed $(SEED) --out /app/reports

build:
	docker build -t $(IMAGE) .

test: build
	docker run --rm --entrypoint python $(IMAGE) -m pytest -q tests

## Same pipeline without Docker (Python >= 3.10, nothing to install for the engine).
local:
	PYTHONPATH=src python3 -m voiceguard run --calls $(CALLS) --seed $(SEED) --out reports

local-test:
	python3 -m pip install --require-hashes -r requirements.lock
	PYTHONPATH=src python3 -m pytest -q tests

## Replay one adversarial call turn by turn and print the live actions.
stream:
	PYTHONPATH=src python3 -m voiceguard stream --input data/sample_calls.jsonl

## Audit your own JSONL file:  make audit INPUT=path/to/calls.jsonl
audit:
	PYTHONPATH=src python3 -m voiceguard audit --input $(INPUT) --output reports/custom_verdicts.jsonl

clean:
	rm -rf reports .pytest_cache .hypothesis
