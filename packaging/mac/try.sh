#!/bin/bash
# Tries the built app: its command line, and its background service the way macOS keeps it going.
set -euo pipefail
app=$PWD/dist/Server\ Link.app/Contents/MacOS
"$app/server-link" create "Mac test"
"$app/server-link" status
"$app/server-link" --help | head -3
open "dist/Server Link.app"           # (opening it starts the service)
state="$HOME/Library/Application Support/MC OS/state/server-link/service.json"
for _ in $(seq 60); do [[ -e $state ]] && break; sleep 1; done
cat "$state"
job=gui/$(id -u)/io.github.mcoperatingsystem.server-link.background
launchctl print "$job" | grep -E "state =|pid =|program ="
old=$(launchctl print "$job" | awk '/pid =/ {print $3}')
kill -9 "$old"                        # (a crash: macOS starts it again)
for _ in $(seq 40); do
  new=$(launchctl print "$job" | awk '/pid =/ {print $3}')
  [[ -n $new && $new != "$old" ]] && break
  sleep 1
done
[[ -n $new && $new != "$old" ]] || { echo "the service didn't come back"; cat "$HOME/Library/Logs/Server Link.log"; exit 1; }
echo "The service came back by itself: $old, now $new"
launchctl bootout "$job"
pkill -f "$app" || true
