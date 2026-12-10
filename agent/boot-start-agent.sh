#!/data/data/com.termux/files/usr/bin/sh
# Termux:Boot — riavvia l'agente dopo il riavvio del telefono.
# Installazione (una volta, in Termux):
#   mkdir -p ~/.termux/boot
#   cp ~/storage/shared/Download/boot-start-agent.sh ~/.termux/boot/start-agent.sh
#   chmod +x ~/.termux/boot/start-agent.sh
# (serve anche l'app "Termux:Boot" da F-Droid, aperta almeno una volta)

termux-wake-lock
sleep 15                      # lascia salire rete + Tailscale dopo il boot
cd "$HOME"
# Termux:Boot does not read ~/.profile by itself: load the private values here.
[ -f "$HOME/.profile" ] && . "$HOME/.profile"
: "${POCKET_WIFI_COLLECTOR:?Imposta POCKET_WIFI_COLLECTOR in ~/.profile}"
: "${POCKET_WIFI_TOKEN:?Imposta POCKET_WIFI_TOKEN in ~/.profile}"
# Run the copy in $HOME (private to Termux), not the files in Download: any app
# with storage access can rewrite those, and this runs at every boot.
# avvia.sh / run_agent.sh refresh the $HOME copy when YOU run them by hand.
exec python "$HOME/phone_agent.py" --collector "$POCKET_WIFI_COLLECTOR" \
  --interval "${POCKET_WIFI_INTERVAL:-15}" >> "$HOME/agent.log" 2>&1
