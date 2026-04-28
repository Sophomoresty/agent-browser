PREFIX ?= /home/sophomores/.local
BIN := $(PREFIX)/bin/agent-browser-cli
SRC := $(CURDIR)/agent_browser_cli.py

.PHONY: install-local check help

help:
	@printf '%s\n' 'make install-local  # register agent-browser-cli in ~/.local/bin'
	@printf '%s\n' 'make check          # syntax check the CLI wrapper'

check:
	/home/sophomores/.local/opt/agent-browser-mcp-venv/bin/python -m py_compile $(SRC)

install-local: check
	mkdir -p $(PREFIX)/bin
	ln -sfn $(SRC) $(BIN)
	chmod +x $(SRC)
	@printf 'installed %s -> %s\n' '$(BIN)' '$(SRC)'
