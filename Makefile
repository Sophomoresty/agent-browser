PREFIX ?= $(HOME)/.local
BIN := $(PREFIX)/bin/agent-browser-cli
PYTHON ?= python3

.PHONY: install-local check self-test audit health

check:
	$(PYTHON) -m py_compile agent_browser/*.py agent_browser/commands/*.py

self-test: check
	agent-browser-cli self-test --compact

audit: check
	agent-browser-cli audit --compact

health: check
	agent-browser-cli bridge-health --compact

install-local: check
	mkdir -p $(PREFIX)/bin
	python -m pip install -e .
	@command -v agent-browser-cli
