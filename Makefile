PYTHON_BOOTSTRAP ?= python3
PYTHON ?= .venv/bin/python
FUZZ_PROFILE ?= ci

.PHONY: setup check coverage fuzz

setup:
	$(PYTHON_BOOTSTRAP) -m venv .venv
	$(PYTHON) -m pip install -r requirements-dev.txt
	npm ci --ignore-scripts

check: coverage fuzz

coverage:
	$(PYTHON) -B tests/check_coverage.py

fuzz:
	FUZZ_PROFILE="$(FUZZ_PROFILE)" $(PYTHON) -B -m unittest discover -s tests/fuzz
