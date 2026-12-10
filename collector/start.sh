#!/usr/bin/env bash
# Avvia il collector (dashboard + statistiche) sul PC di casa:  ./start.sh
# Il token si crea da solo al primo avvio (data/config.json); se esporti
# POCKET_WIFI_TOKEN viene usato quello. Le opzioni passano a collector.py.
cd "$(dirname "$0")"

# Tailscale resta spento di default (risparmio batteria): lo accendiamo solo
# per la durata del collector e lo spegniamo all'uscita (anche con Ctrl+C).
if command -v systemctl >/dev/null && ! systemctl is-active --quiet tailscaled; then
  sudo systemctl start tailscaled
  trap 'sudo systemctl stop tailscaled' EXIT
  # attende che il nodo sia di nuovo collegato alla tailnet
  for _ in $(seq 20); do tailscale status >/dev/null 2>&1 && break; sleep 0.5; done
fi

python3 collector.py "$@"
