PREFIX ?= $(HOME)/.local
BIN := $(PREFIX)/bin/agent-browser-cli
PYTHON ?= python3
UV ?= uv

.PHONY: install-local check self-test audit health lint type test test-unit format build build-accel clean

# === Quality gates ===
lint:
	ruff check agent_browser/ tests/
	ruff format --check agent_browser/ tests/

type:
	pyright agent_browser/

test-unit:
	$(UV) run --extra dev pytest tests/ -x -q --timeout=30

test:
	$(UV) run --extra dev pytest tests/ -q --timeout=30

# Run all quality checks (CI equivalent)
ci: lint type test-unit

format:
	ruff format agent_browser/ tests/
	ruff check --fix agent_browser/ tests/

# === Legacy targets ===
check:
	$(PYTHON) -m compileall -q agent_browser

self-test: check
	agent-browser-cli self-test --compact

audit: check
	agent-browser-cli audit --compact

health: check
	agent-browser-cli bridge-health --compact

# Darwin PATH is the uv-tool editable console script. This target overwrites
# ~/.local/bin/agent-browser-cli with a python3 -m wrapper; do not use it here.
install-local: check
	mkdir -p $(PREFIX)/bin
	rm -f $(BIN)
	printf '%s\n' '#!/usr/bin/env bash' 'set -euo pipefail' 'cd "$${AGENT_BROWSER_SOURCE_DIR:-$$HOME/code/clis/agent-browser-cli}"' 'exec python3 -m agent_browser "$$@"' > $(BIN)
	chmod +x $(BIN)
	@command -v agent-browser-cli

build:
	python -m build

build-accel:
	cd ~/code/clis/ab-accel && cargo build --release && cp target/release/ab-accel ~/.local/bin/

clean:
	rm -rf dist/ build/ *.egg-info
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
