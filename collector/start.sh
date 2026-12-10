#!/usr/bin/env bash
# Avvia il collector (dashboard + statistiche) sul PC di casa.
# Configurazione:
#   export POCKET_WIFI_TOKEN='un-token-lungo-e-casuale'
#   ./start.sh
cd "$(dirname "$0")"

if [[ -z "${POCKET_WIFI_TOKEN:-}" ]]; then
  echo "ERRORE: imposta POCKET_WIFI_TOKEN prima di avviare il collector." >&2
  echo "Esempio: export POCKET_WIFI_TOKEN='un-token-lungo-e-casuale'" >&2
  exit 1
fi

# Tailscale resta spento di default (risparmio batteria): lo accendiamo solo
# per la durata del collector e lo spegniamo all'uscita (anche con Ctrl+C).
if ! systemctl is-active --quiet tailscaled; then
  sudo systemctl start tailscaled
  trap 'sudo systemctl stop tailscaled' EXIT
  # attende che il nodo sia di nuovo collegato alla tailnet
  for _ in $(seq 20); do tailscale status >/dev/null 2>&1 && break; sleep 0.5; done
fi

# il token arriva dall'ambiente (POCKET_WIFI_TOKEN): sulla riga di comando lo vedrebbe chiunque con ps
export POCKET_WIFI_TOKEN
python3 collector.py "$@"
