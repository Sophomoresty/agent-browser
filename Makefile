PREFIX ?= /home/sophomores/.local
BIN := $(PREFIX)/bin/agent-browser-cli
SRC := $(CURDIR)/agent_browser_cli.py

.PHONY: install-local check self-test audit help

help:
	@printf '%s\n' 'make install-local  # register agent-browser-cli in ~/.local/bin'
	@printf '%s\n' 'make check          # syntax check the CLI wrapper'
	@printf '%s\n' 'make self-test      # run offline CLI contract tests'
	@printf '%s\n' 'make audit          # run offline readiness audit'

check:
	/home/sophomores/.local/opt/agent-browser-mcp-venv/bin/python -m py_compile $(SRC)

self-test: check
	$(SRC) --json self-test

audit: check
	$(SRC) --json audit --offline

install-local: check
	mkdir -p $(PREFIX)/bin
	ln -sfn $(SRC) $(BIN)
	chmod +x $(SRC)
	@printf 'installed %s -> %s\n' '$(BIN)' '$(SRC)'
