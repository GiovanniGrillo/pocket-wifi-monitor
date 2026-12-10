#!/data/data/com.termux/files/usr/bin/bash
# Starts the Pocket-WiFi sensor (installed by install.sh in ~/.pocket-wifi).
#   bash ~/.pocket-wifi/start.sh          in the foreground, one line per sample
#   bash ~/.pocket-wifi/start.sh --boot   used by Termux:Boot: waits, logs to a file
# Before starting it fetches the latest agent from the PC, so updating the repo
# on the PC updates the phone too. If the PC is unreachable it runs the copy it has.
DIR="$HOME/.pocket-wifi"
. "$DIR/config" || { echo "No settings: run the install command from the dashboard again."; exit 1; }
cd "$DIR" || exit 1
BOOT=0; [ "${1:-}" = "--boot" ] && BOOT=1

[ "$BOOT" = 1 ] && sleep 15        # let mobile data and Tailscale come up
termux-wake-lock 2>/dev/null || true       # keep sampling with the screen off

for f in phone_agent.py bands.py start.sh; do
  if curl -fsS -m 20 -H "X-Token: $POCKET_WIFI_TOKEN" "$POCKET_WIFI_COLLECTOR/agent/$f" -o "$f.new" 2>/dev/null \
     && [ -s "$f.new" ] \
     && { [ "$f" = start.sh ] || python -c 'import ast,sys; ast.parse(open(sys.argv[1]).read())' "$f.new"; }; then
    mv "$f.new" "$f"
  else
    rm -f "$f.new"
  fi
done

# only one agent at a time (a manual start replaces the one started at boot)
pkill -f "python.*phone_agent\.py" 2>/dev/null

export POCKET_WIFI_TOKEN PYTHONUNBUFFERED=1   # log lines reach agent.log right away
set -- python phone_agent.py --collector "$POCKET_WIFI_COLLECTOR" --interval "${POCKET_WIFI_INTERVAL:-15}"
if [ "$BOOT" = 1 ]; then
  exec "$@" >> "$DIR/agent.log" 2>&1
fi
exec "$@"
