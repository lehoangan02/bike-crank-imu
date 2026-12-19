#!/bin/zsh
# Double-click: builds Crank Tester.app the first time (or after the code changes),
# opens it, and closes this Terminal window. Later, open dist/Crank Tester.app directly
# or run "make install" to put it in Applications.
cd "${0:A:h}"
APP="dist/Crank Tester.app"
if [ ! -d "$APP" ] || [ -n "$(find src packaging -newer "$APP" -name '*.py' 2>/dev/null | head -1)" ]; then
  echo "Building Crank Tester.app (first time takes a couple of minutes)…"
  make app || { echo; echo "Build failed. Read the error above, then close this window."; exit 1; }
fi
open "$APP"
# Close this window; the app runs on its own.
osascript -e 'tell application "Terminal" to close (every window whose name contains "Crank Tester.command")' >/dev/null 2>&1 &
exit 0
