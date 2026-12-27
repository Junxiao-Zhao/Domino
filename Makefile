PYTHON ?= python

.PHONY: check

check:
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .
	$(PYTHON) -m mypy src
	$(PYTHON) -m pytest -q
	$(PYTHON) -m domino --config-path examples/conf --config-name config
