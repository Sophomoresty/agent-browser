PYTHON ?= python3
UV ?= uv
DIST_DIR ?= dist

.PHONY: ci install-local check self-test audit health lint type test test-unit format build clean

# === Quality gates ===
lint:
	$(UV) run --extra dev ruff check agent_browser/ tests/
	$(UV) run --extra dev ruff format --check agent_browser/ tests/

type:
	$(UV) run --extra dev pyright agent_browser/

test-unit:
	$(UV) run --extra dev pytest tests/ -x -q --timeout=30

test:
	$(UV) run --extra dev pytest tests/ -q --timeout=30

# Run all quality checks (CI equivalent)
ci: lint type test-unit

format:
	$(UV) run --extra dev ruff format agent_browser/ tests/
	$(UV) run --extra dev ruff check --fix agent_browser/ tests/

check:
	$(PYTHON) -m compileall -q agent_browser

self-test:
	br self-test

audit:
	$(PYTHON) -B "$(HOME)/.codex/skills/local-cli-contract/scripts/audit_clis.py" "$(CURDIR)"

health:
	br bridge-health

install-local:
	$(UV) tool install --editable '.[screenshot]' --reinstall-package agent-browser-cli
	@command -v br
	@command -v agent-browser
	@command -v agent-browser-cli

# Build the wheel from a fresh sdist so stale build/lib modules cannot leak in.
build:
	$(UV) build --out-dir "$(DIST_DIR)"

clean:
	rm -rf dist/ build/ *.egg-info
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
