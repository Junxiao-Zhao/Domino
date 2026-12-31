PYTHON ?= python

.PHONY: check

check:
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .
	$(PYTHON) -m mypy src
	$(PYTHON) -m pytest -q
	$(PYTHON) -m domino --config-path examples/conf --config-name config --dry-run
	tmp_dir="$$(mktemp -d)" && \
	trap 'rm -rf "$$tmp_dir"' EXIT && \
	$(PYTHON) -m domino --config-path examples/conf --config-name config hydra.run.dir="$$tmp_dir" hydra.output_subdir=null
