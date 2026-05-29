PREFIX ?= $(HOME)/.local
BIN := $(PREFIX)/bin/agent-browser-cli
PYTHON ?= python3

.PHONY: install-local check self-test audit health lint type test test-unit format build build-accel clean

# === Quality gates ===
lint:
	ruff check agent_browser/ tests/
	ruff format --check agent_browser/ tests/

type:
	pyright agent_browser/

test-unit:
	pytest tests/ -x -q --timeout=30

test:
	pytest tests/ -q --timeout=30

# Run all quality checks (CI equivalent)
ci: lint type test-unit

format:
	ruff format agent_browser/ tests/
	ruff check --fix agent_browser/ tests/

# === Legacy targets ===
check:
	$(PYTHON) -m py_compile agent_browser/*.py agent_browser/commands/*.py agent_browser/adapters/*.py

self-test: check
	agent-browser-cli self-test --compact

audit: check
	agent-browser-cli audit --compact

health: check
	agent-browser-cli bridge-health --compact

# === Build ===
install-local: check
	mkdir -p $(PREFIX)/bin
	python -m pip install -e .
	@command -v agent-browser-cli

build:
	python -m build

build-accel:
	cd ~/code/clis/ab-accel && cargo build --release && cp target/release/ab-accel ~/.local/bin/

clean:
	rm -rf dist/ build/ *.egg-info
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
