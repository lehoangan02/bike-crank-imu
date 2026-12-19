# Crank Tester build rules (macOS).
#   make app      build dist/Crank Tester.app (double-click it: no Terminal window)
#   make install  build, then copy it to /Applications
#   make run      open the built app
#   make test     run the library tests
#   make clean    remove build output
PY ?= .venv/bin/python
APP = dist/Crank Tester.app

.PHONY: app install run test clean venv

venv:
	@test -x $(PY) || python3 -m venv .venv
	@$(PY) -m pip install -q -e ".[build,test]"

app: venv
	@$(PY) packaging/make_icon.py packaging/CrankTester.icns
	$(PY) -m PyInstaller --noconfirm --clean --log-level WARN \
	    --distpath dist --workpath build packaging/CrankTester.spec
	@codesign --force --deep --sign - "$(APP)" 2>/dev/null || true
	@echo "Built $(APP)"

install: app
	rm -rf "/Applications/Crank Tester.app"
	cp -R "$(APP)" /Applications/
	@echo "Installed /Applications/Crank Tester.app"

run:
	open "$(APP)"

test: venv
	$(PY) -m pytest -q tests

clean:
	rm -rf build dist packaging/CrankTester.icns
