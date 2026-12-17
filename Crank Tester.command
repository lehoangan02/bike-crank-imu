#!/bin/zsh
# Double-click to open Crank Tester. Running from Terminal lets macOS grant Bluetooth access.
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "First run: setting up Python environment..."
  PY=$(command -v python3.13 || command -v python3)
  "$PY" -m venv .venv && .venv/bin/pip install -q PySide6-Essentials pyserial bleak || { echo "Setup failed."; read; exit 1; }
fi
.venv/bin/python -W ignore crank_tester.py
