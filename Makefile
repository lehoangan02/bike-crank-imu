# CrankLink build rules.
#   make app          build the desktop app (macOS: dist/CrankLink.app, Linux: dist/CrankLink/)
#   make dist         build a release archive for this platform (dist/CrankLink-<os>-<arch>.tar.gz)
#   make install      macOS: build, then copy CrankLink.app to /Applications
#   make install-linux  Linux: build, then install to ~/.local/share/cranklink + a launcher
#   make run          run the built app
#   make test         run the library tests
#   make clean        remove build output
PY ?= .venv/bin/python
OS := $(shell uname -s)
ARCH := $(shell uname -m)
APP = dist/CrankLink.app
LINUX_BIN = dist/CrankLink/CrankLink
DIST_LINUX = dist/CrankLink-linux-$(ARCH).tar.gz

.PHONY: app dist install install-linux run test clean venv

venv:
	@test -x $(PY) || python3 -m venv .venv
	@$(PY) -m pip install -q -e ".[build,test]"

app: venv
ifeq ($(OS),Darwin)
	@$(PY) packaging/make_icon.py packaging/CrankLink.icns
	$(PY) -m PyInstaller --noconfirm --clean --log-level WARN \
	    --distpath dist --workpath build packaging/CrankLink.spec
	@codesign --force --deep --sign - "$(APP)" 2>/dev/null || true
	@echo "Built $(APP)"
else
	$(PY) -m PyInstaller --noconfirm --clean --log-level WARN \
	    --distpath dist --workpath build packaging/CrankLink.spec
	@echo "Built $(LINUX_BIN)"
endif

dist: app
ifeq ($(OS),Darwin)
	@echo "macOS release: zip $(APP) (not implemented here)"
else
	cd dist && tar -czf CrankLink-linux-$(ARCH).tar.gz CrankLink
	@echo "Built $(DIST_LINUX)"
endif

install: app
ifeq ($(OS),Darwin)
	rm -rf "/Applications/CrankLink.app"
	cp -R "$(APP)" /Applications/
	@echo "Installed /Applications/CrankLink.app"
else
	$(MAKE) install-linux
endif

install-linux: app
	mkdir -p "$(HOME)/.local/share" "$(HOME)/.local/bin"
	rm -rf "$(HOME)/.local/share/cranklink"
	cp -R dist/CrankLink "$(HOME)/.local/share/cranklink"
	ln -sf "$(HOME)/.local/share/cranklink/CrankLink" "$(HOME)/.local/bin/cranklink"
	@echo "Installed $(HOME)/.local/share/cranklink/CrankLink"
	@echo "Launcher: $(HOME)/.local/bin/cranklink (ensure ~/.local/bin is on PATH)"

run:
ifeq ($(OS),Darwin)
	open "$(APP)"
else
	./$(LINUX_BIN)
endif

test: venv
	$(PY) -m pytest -q tests

clean:
	rm -rf build dist packaging/CrankLink.icns
