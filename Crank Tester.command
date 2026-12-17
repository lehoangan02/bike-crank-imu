#!/bin/zsh
# Double-click to open Crank Tester. Running from Terminal lets macOS grant Bluetooth access.
cd "$(dirname "$0")"
PY=python3
[ -x "/Volumes/Baracuda/Anaconda/anaconda3/bin/python3" ] && PY="/Volumes/Baracuda/Anaconda/anaconda3/bin/python3"
"$PY" -W ignore crank_tester.py
