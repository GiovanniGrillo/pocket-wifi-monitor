#!/data/data/com.termux/files/usr/bin/bash
# Fa tutto da solo: valori privati, codice aggiornato, avvio al boot, sensore.
# In Termux:
#   bash ~/storage/shared/Download/avvia.sh
# La prima volta chiede IP del PC e token e li salva in ~/.profile (solo sul
# telefono, mai nella repo). Le volte dopo non chiede piu' niente.

DL="$HOME/storage/shared/Download"
[ -d "$DL" ] || DL=/sdcard/Download
[ -d "$DL" ] || { termux-setup-storage; sleep 3; DL="$HOME/storage/shared/Download"; }

[ -f "$HOME/.profile" ] && . "$HOME/.profile"

if [ -z "${POCKET_WIFI_COLLECTOR:-}" ] || [ -z "${POCKET_WIFI_TOKEN:-}" ]; then
  echo ">> Prima configurazione"
  read -rp "   IP Tailscale del PC (es. 100.x.y.z): " ip
  read -rsp "   Token (lo stesso usato sul PC, non viene mostrato): " tok; echo
  POCKET_WIFI_COLLECTOR="http://$ip:8099"
  POCKET_WIFI_TOKEN="$tok"
  sed -i '/POCKET_WIFI_COLLECTOR\|POCKET_WIFI_TOKEN/d' "$HOME/.profile" 2>/dev/null
  umask 077   # .profile contiene il token: leggibile solo da Termux
  {
    # %q: un apice nel token non puo' rompere (o iniettare comandi in) .profile
    printf 'export POCKET_WIFI_COLLECTOR=%q\n' "$POCKET_WIFI_COLLECTOR"
    printf 'export POCKET_WIFI_TOKEN=%q\n' "$POCKET_WIFI_TOKEN"
  } >> "$HOME/.profile"
  chmod 600 "$HOME/.profile"
fi
export POCKET_WIFI_COLLECTOR POCKET_WIFI_TOKEN

command -v python >/dev/null && command -v termux-telephony-cellinfo >/dev/null \
  || { echo ">> Installo python e termux-api..."; pkg update -y && pkg install -y python termux-api; }

# avvio automatico dopo il riavvio del telefono (serve l'app Termux:Boot)
mkdir -p "$HOME/.termux/boot"
cp -f "$DL/boot-start-agent.sh" "$HOME/.termux/boot/start-agent.sh" && chmod +x "$HOME/.termux/boot/start-agent.sh"

# il telefono legge la cella? (permessi Telefono/Posizione di Termux:API)
if termux-telephony-cellinfo 2>/dev/null | grep -q '"type"'; then
  echo ">> Lettura cella OK"
else
  echo ">> ATTENZIONE: nessun dato di cella. Controlla l'app Termux:API (F-Droid) e i permessi"
  echo "   Telefono e Posizione ('Consenti sempre'). L'agente misura comunque la connessione."
fi

# il PC risponde?
if curl -s -m 5 -o /dev/null "$POCKET_WIFI_COLLECTOR/"; then
  echo ">> PC raggiungibile"
else
  echo ">> ATTENZIONE: $POCKET_WIFI_COLLECTOR non risponde (collector acceso? Tailscale attivo sul telefono?)"
fi

cp -f "$DL/phone_agent.py" "$DL/bands.py" "$HOME/"   # copia privata usata anche al boot
exec bash "$DL/run_agent.sh"
