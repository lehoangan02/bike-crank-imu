#!/bin/zsh
# Double-click: builds CrankLink.app the first time (or after the code changes),
# opens it, and closes this Terminal window. Later, open dist/CrankLink.app directly
# or run "make install" to put it in Applications.
cd "${0:A:h}"
APP="dist/CrankLink.app"
if [ ! -d "$APP" ] || [ -n "$(find src packaging -newer "$APP" -name '*.py' 2>/dev/null | head -1)" ]; then
  echo "Building CrankLink.app (first time takes a couple of minutes)…"
  make app || { echo; echo "Build failed. Read the error above, then close this window."; exit 1; }
fi
open "$APP"
# Close this window; the app runs on its own.
osascript -e 'tell application "Terminal" to close (every window whose name contains "CrankLink.command")' >/dev/null 2>&1 &
exit 0
