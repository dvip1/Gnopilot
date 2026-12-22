PYTHON             ?= /usr/bin/python3
INSTALLED_DIR      := $(HOME)/.local/share/gnopilot
INSTALLED_LAUNCHER := $(INSTALLED_DIR)/launcher.py
LOCAL_LAUNCHER     := $(CURDIR)/launcher.py
UNIT               := gnopilot-launcher
PROC_PATTERN       := (gnopilot|$(notdir $(CURDIR)))/[l]auncher\.py

.DEFAULT_GOAL := help

.PHONY: help install install-all install-extension uninstall rollback recover doctor \
        start start-bg stop kill restart reload dev show status logs \
        test test-gui check release rpm install-system clean

help: ## Show available targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------

start: ## Start the installed Gnopilot in the user desktop session
	@test -e "$(INSTALLED_LAUNCHER)" || { echo "Not installed. Run 'make install' first."; exit 1; }
	@if pgrep -f '$(PROC_PATTERN)' >/dev/null 2>&1; then \
		echo "Gnopilot is already running (use 'make restart' or 'make reload'):"; \
		pgrep -af '$(PROC_PATTERN)'; \
		exit 0; \
	fi
	@systemctl --user reset-failed "$(UNIT).service" >/dev/null 2>&1 || true
	@if command -v systemd-run >/dev/null 2>&1; then \
		systemd-run --user --collect --unit="$(UNIT)" --description="Gnopilot" \
			"$(PYTHON)" "$(INSTALLED_LAUNCHER)"; \
	else \
		setsid -f "$(PYTHON)" "$(INSTALLED_LAUNCHER)" </dev/null >/dev/null 2>&1; \
	fi

start-bg: ## Start the installed Gnopilot hidden in the background
	@test -e "$(INSTALLED_LAUNCHER)" || { echo "Not installed. Run 'make install' first."; exit 1; }
	@if pgrep -f '$(PROC_PATTERN)' >/dev/null 2>&1; then \
		echo "Gnopilot is already running:"; \
		pgrep -af '$(PROC_PATTERN)'; \
		exit 0; \
	fi
	@systemctl --user reset-failed "$(UNIT).service" >/dev/null 2>&1 || true
	@if command -v systemd-run >/dev/null 2>&1; then \
		systemd-run --user --collect --unit="$(UNIT)" --description="Gnopilot" \
			"$(PYTHON)" "$(INSTALLED_LAUNCHER)" --background; \
	else \
		setsid -f "$(PYTHON)" "$(INSTALLED_LAUNCHER)" --background </dev/null >/dev/null 2>&1; \
	fi

kill: ## Stop any running Gnopilot process
	@was_running=0; \
	if systemctl --user is-active --quiet "$(UNIT).service" 2>/dev/null; then \
		was_running=1; \
		systemctl --user stop "$(UNIT).service" >/dev/null 2>&1 || true; \
	fi; \
	if pgrep -f '$(PROC_PATTERN)' >/dev/null 2>&1; then \
		was_running=1; \
		pkill -TERM -f '$(PROC_PATTERN)' || true; \
		for i in 1 2 3 4 5 6 7 8 9 10; do \
			pgrep -f '$(PROC_PATTERN)' >/dev/null 2>&1 || break; \
			sleep 0.2; \
		done; \
		if pgrep -f '$(PROC_PATTERN)' >/dev/null 2>&1; then \
			pkill -KILL -f '$(PROC_PATTERN)' || true; \
		fi; \
	fi; \
	if [ "$$was_running" = "1" ]; then \
		echo "Stopped Gnopilot."; \
	else \
		echo "Gnopilot is not running."; \
	fi

stop: kill ## Alias for kill

restart: ## Kill and restart the currently installed Gnopilot
	@$(MAKE) --no-print-directory kill
	@$(MAKE) --no-print-directory start

reload: ## Install latest code, kill old instance, and spawn new one
	@$(MAKE) --no-print-directory install
	@$(MAKE) --no-print-directory kill
	@$(MAKE) --no-print-directory start

dev: ## Kill running instance and run Gnopilot directly from this repo in foreground
	@$(MAKE) --no-print-directory kill
	"$(PYTHON)" "$(LOCAL_LAUNCHER)"

show: ## Show the running Gnopilot window without toggling it off
	"$(PYTHON)" "$(INSTALLED_LAUNCHER)" --show

status: ## Show running process and active installed release
	@echo "Installed release:"
	@ls -l "$(INSTALLED_DIR)/current" 2>/dev/null || echo "  (not installed)"
	@echo "Running process:"
	@pgrep -af '$(PROC_PATTERN)' || echo "  (not running)"

logs: ## Show recent systemd user logs for Gnopilot
	@journalctl --user -u "$(UNIT).service" -n 50 --no-pager

# ---------------------------------------------------------------------------
# Install & Maintenance
# ---------------------------------------------------------------------------

install: ## Stage and install the current repo into ~/.local/share/gnopilot
	./setup

install-all: ## Install with autostart, GNOME extension, interactive skill, and voice
	./setup --autostart --extension --interactive --voice

install-extension: ## Install/update the GNOME Shell extension
	./setup --extension

rollback: ## Roll back to the previous installed release
	./setup --rollback

recover: ## Undo an interrupted ./setup run
	./setup --recover

uninstall: ## Stop Gnopilot and remove installed files
	@$(MAKE) --no-print-directory kill
	./setup --uninstall

doctor: ## Run offline diagnostics
	./setup --doctor

# ---------------------------------------------------------------------------
# Tests & Quality
# ---------------------------------------------------------------------------

test: ## Run headless unit tests
	"$(PYTHON)" tests/test_launcher.py
	"$(PYTHON)" -m unittest tests.test_backend tests.test_native_agents tests.test_history tests.test_bridge tests.test_installer tests.test_spaces tests.test_settings tests.test_review_fixes tests.test_workspace tests.test_desktops
	"$(PYTHON)" tests/test_interactions.py

test-gui: ## Run GTK GUI regression tests on the current desktop
	"$(PYTHON)" tests/test_launcher.py --gui

check: ## Run full isolated Wayland test suite (trials/check)
	./trials/check

release: ## Build and verify a release archive
	"$(PYTHON)" trials/release.py --verify

# ---------------------------------------------------------------------------
# System packages
# ---------------------------------------------------------------------------

PREFIX  ?= /usr
DESTDIR ?=
APP_ID  := io.github.Gnopilot
SHARE    = $(DESTDIR)$(PREFIX)/share
RPM_DIR ?= $(CURDIR)/dist
RPM_RELEASE ?= 2
RPM_TOP := $(CURDIR)/.test/rpmbuild

install-system: ## For packagers: install for all users into DESTDIR and PREFIX
	@test -n "$(DESTDIR)" || { echo "Set DESTDIR. To install for yourself, use 'make install'."; exit 1; }
	find gnopilot icons -type f \( -name '*.py' -o -name '*.svg' -o -path 'gnopilot/assets/*' \) \
		-exec install -Dm644 '{}' '$(SHARE)/gnopilot/{}' ';'
	install -Dm755 launcher.py "$(SHARE)/gnopilot/launcher.py"
	install -d "$(DESTDIR)$(PREFIX)/bin"
	ln -sfn ../share/gnopilot/launcher.py "$(DESTDIR)$(PREFIX)/bin/gnopilot"
	install -Dm644 packaging/$(APP_ID).desktop -t "$(SHARE)/applications"
	install -Dm644 packaging/$(APP_ID).metainfo.xml -t "$(SHARE)/metainfo"
	install -Dm644 icons/hicolor/scalable/apps/$(APP_ID).svg -t "$(SHARE)/icons/hicolor/scalable/apps"
	install -Dm644 extension/extension.js extension/metadata.json extension/pip-symbolic.svg \
		-t "$(SHARE)/gnome-shell/extensions/gnopilot@local"

rpm: ## Build an RPM from the working tree into dist/ (needs rpm-build)
	"$(PYTHON)" trials/release.py --out "$(RPM_TOP)/SOURCES"
	rpmbuild -bb --define "_topdir $(RPM_TOP)" --define "_rpmdir $(RPM_DIR)" \
		--define "gnopilot_release $(RPM_RELEASE)" packaging/gnopilot.spec

clean: ## Remove Python bytecode caches
	find . -type d -name '__pycache__' -prune -exec rm -rf {} +
	find . -type f -name '*.py[co]' -delete
