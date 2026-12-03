#!/bin/bash
# Records the percentage shown by WhatsApp's "Preparing" step once a second,
# so you can see exactly where a Move to iOS export stops.
#
# Usage:  ./watch_progress.sh            (then start the transfer on the phone)
# Needs:  adb on PATH, the phone connected with USB debugging allowed.
#
# Read-only: it only asks the phone for its notification list and prints the
# number from WhatsApp's export notification. Nothing else is read or stored.
# The notification title is matched in English ("Exporting").

set -u
export MSYS_NO_PATHCONV=1          # keeps Git Bash on Windows from rewriting paths
ADB="${ADB:-adb}"
MAX_WAIT="${MAX_WAIT:-1800}"       # seconds to wait for the export to begin

command -v "$ADB" >/dev/null 2>&1 || { echo "adb not found. Install Android platform-tools or set ADB=/path/to/adb." >&2; exit 2; }
[ "$("$ADB" get-state 2>/dev/null | tr -d '\r')" = "device" ] || { echo "No phone connected, or USB debugging not allowed on it." >&2; exit 2; }

exporting() {
  "$ADB" shell "dumpsys activity services com.whatsapp" 2>/dev/null \
    | grep -c "migration.export.service" | tr -d '\r\n'
}

percent() {
  "$ADB" shell "dumpsys notification --noredact" 2>/dev/null | tr -d '\r' | awk '
    /NotificationRecord\(/ { wa = ($0 ~ /pkg=com\.whatsapp /); on = 0 }
    wa && /android\.title=String \(Exporting\)/ { on = 1 }
    wa && on && /android\.text=String \([0-9]+%\)/ {
      s = $0; sub(/.*\(/, "", s); sub(/%.*/, "", s); print s; exit
    }'
}

echo "Waiting for WhatsApp to start preparing. Start the transfer on the phone now."
waited=0
until [ "$(exporting)" != "0" ] && [ -n "$(exporting)" ]; do
  sleep 1; waited=$((waited + 1))
  [ "$waited" -ge "$MAX_WAIT" ] && { echo "Gave up after ${MAX_WAIT}s without seeing an export." >&2; exit 3; }
done

start=$(date +%s)
echo "Export started at $(date +%T)."
last=""
while [ "$(exporting)" != "0" ]; do
  p="$(percent)"
  if [ -n "$p" ] && [ "$p" != "$last" ]; then
    echo "$(date +%T)  +$(( $(date +%s) - start ))s  ${p}%"
    last="$p"
  fi
done
echo "Export ended at $(date +%T) after $(( $(date +%s) - start ))s. Last value seen: ${last:-none}%."
echo "If Move to iOS then starts transferring, the export succeeded: the bar does not climb to 100 before finishing."
