#!/data/data/com.termux/files/usr/bin/bash
# Pocket-WiFi: installs or updates the phone sensor in Termux.
#
# Do not run this file from the repo: the collector serves it with its own
# address and token filled in. On the PC press "Add phone" in the dashboard and
# paste the command it shows into Termux:
#     curl -fsSL http://<PC>:8099/p/<code>/install.sh | bash
# Safe to run again: it only refreshes the code and the settings.
set -u

COLLECTOR=@@COLLECTOR@@
TOKEN=@@TOKEN@@
DIR="$HOME/.pocket-wifi"

say() { printf '\n>> %s\n' "$*"; }
fail() { printf '\n!! %s\n' "$*" >&2; exit 1; }

main() {
say "Pocket-WiFi -> $COLLECTOR"

# 1. packages
if ! command -v python >/dev/null || ! command -v termux-telephony-cellinfo >/dev/null; then
  say "Installing python and termux-api (one minute)..."
  pkg update -y </dev/null >/dev/null 2>&1 || true
  pkg install -y python termux-api </dev/null || fail "pkg install failed: is mobile data on?"
fi

# 2. settings, readable only by Termux
mkdir -p "$DIR/data" && chmod 700 "$DIR"
umask 077
printf 'export POCKET_WIFI_COLLECTOR=%q\nexport POCKET_WIFI_TOKEN=%q\n' "$COLLECTOR" "$TOKEN" > "$DIR/config"

# 3. code, straight from the PC (start.sh refreshes it at every start)
for f in phone_agent.py bands.py start.sh; do
  curl -fsS -m 30 -H "X-Token: $TOKEN" "$COLLECTOR/agent/$f" -o "$DIR/$f.new" \
    || fail "cannot download $f from the PC: is the collector running and Tailscale on?"
  mv "$DIR/$f.new" "$DIR/$f"
done
chmod 700 "$DIR/start.sh"

# 4. older installs (files copied by hand): stop the old agent, keep its outbox, retire its boot script
pkill -f "python.*phone_agent\.py" 2>/dev/null
if [ -f "$HOME/data/outbox.jsonl" ] && [ ! -e "$DIR/data/outbox.jsonl" ]; then
  mv "$HOME/data/outbox.jsonl" "$DIR/data/" && mv "$HOME/data/outbox.cursor" "$DIR/data/" 2>/dev/null
  [ -d "$HOME/data/archive" ] && mv "$HOME/data/archive" "$DIR/data/" 2>/dev/null
  say "Moved the previous outbox to $DIR/data"
fi
rm -f "$HOME/.termux/boot/start-agent.sh"

# 5. start again after a reboot (needs the Termux:Boot app, opened once)
mkdir -p "$HOME/.termux/boot"
printf '#!/data/data/com.termux/files/usr/bin/sh\nexec bash "$HOME/.pocket-wifi/start.sh" --boot\n' \
  > "$HOME/.termux/boot/pocket-wifi.sh"
chmod 700 "$HOME/.termux/boot/pocket-wifi.sh"

# 6. can the phone read the cell?
if termux-telephony-cellinfo </dev/null 2>/dev/null | grep -q '"type"'; then
  say "Cell reading: OK"
else
  say "No cell data yet. Open the Termux:API app settings and allow Phone and"
  echo "   Location ('Allow all the time'). Connectivity is measured anyway."
fi

say "Done. From now on, to start the sensor again:  bash ~/.pocket-wifi/start.sh"
exec bash "$DIR/start.sh" </dev/null
}
main
