# Baseline test and build harness. Both targets exit non-zero on failure.
PYTHON ?= python3
VENV   ?= .venv
BIN     = $(VENV)/bin

.PHONY: install test build clean

install:
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install -e ".[dev]"

# Runs the engine tests (pytest, from pyproject.toml).
test:
	$(BIN)/pytest -q

# Builds the crucible wheel and sdist into dist/ from a clean checkout.
build:
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install --quiet build
	rm -rf dist
	$(BIN)/python -m build --outdir dist .

clean:
	rm -rf dist
