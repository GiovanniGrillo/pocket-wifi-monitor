# Pocket-WiFi Monitor

[English](README.md) · Italiano

Il segnale mobile in quella casa, baita o ufficio basta davvero? Lasciaci per
qualche giorno un vecchio telefono Android con la SIM: misura segnale e
connessione reale giorno e notte e manda tutto al PC di casa, dove una piccola
dashboard ti dà un verdetto chiaro prima di scegliere una SIM, un contratto o
un router 4G/5G.

![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/dependencies-none-success)
![License](https://img.shields.io/badge/license-MIT-blue)

![Panoramica](docs/dashboard-overview.jpg)

## Come funziona

```text
 1. Il telefono misura        2. Invia via Tailscale          3. Leggi il verdetto
 ┌──────────────────────┐     ┌──────────────────────┐      ┌──────────────────────┐
 │ Android + SIM        │ ──▶ │ PC di casa           │ ──▶  │ http://127.0.0.1:8099│
 │ segnale, banda, 204  │     │ salva i campioni     │      │ "Va bene" per        │
 │ ogni ~15 s           │     │ (niente cloud né DB) │      │ "Famiglia/streaming" │
 └──────────────────────┘     └──────────────────────┘      └──────────────────────┘
```

Se il PC è spento, il telefono tiene tutto in una coda (outbox) e recupera
dopo: non si perde niente.

## Avvio rapido

Servono [Tailscale](https://tailscale.com) su entrambi i dispositivi (gratis,
stesso account) e Python 3.9+ sul PC.

**1. Sul PC**: crea un token una volta e avvia il collector.

```bash
export POCKET_WIFI_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
echo "$POCKET_WIFI_TOKEN"           # segnatelo: serve uguale sul telefono
tailscale ip -4                     # segnatelo: è l'indirizzo per il telefono
cd collector && ./start.sh          # poi apri http://127.0.0.1:8099
```

Per tenere lo stesso token dopo un riavvio, metti la riga `export` in
`~/.bashrc` con il valore stampato.

**2. Sul telefono**: installa **Termux** e **Termux:API** da F-Droid, più
Tailscale. Copia questi cinque file da `agent/` nella cartella `Download` del
telefono: `avvia.sh`, `phone_agent.py`, `bands.py`, `run_agent.sh`,
`boot-start-agent.sh`. Poi in Termux:

```bash
termux-setup-storage                          # una volta, tocca "Consenti"
bash ~/storage/shared/Download/avvia.sh
```

La prima volta installa quello che manca, chiede l'indirizzo Tailscale del PC e
il token, controlla che il telefono legga la cella e raggiunga il PC, imposta
l'avvio automatico dopo un riavvio e inizia a misurare. Le volte dopo non
chiede niente: usa lo stesso comando anche dopo aver copiato file aggiornati.

**3. Lascia il telefono in carica** e guarda la dashboard. Le impostazioni di
batteria e permessi che tengono vive le letture a schermo spento sono in
[docs/PHONE.md](docs/PHONE.md).

## Cosa ottieni

| Pagina | A cosa risponde |
| --- | --- |
| **Panoramica** (`/`) | Funziona adesso? Segnale live, connessione, batteria, da 24 h a tutto lo storico |
| **Analisi** (`/stats`) | Questo posto basta per il mio uso? Verdetto per profilo, ore deboli, giorno per giorno |
| **Dati** (`/explore`) | Cosa è stato misurato, esattamente? Ogni campione, filtri, export CSV |

<table>
  <tr>
    <td><img src="docs/analysis.jpg" alt="Pagina Analisi"></td>
    <td><img src="docs/data.jpg" alt="Esplora dati"></td>
  </tr>
  <tr>
    <td align="center">Analisi: verdetto, misuratore, giorno per giorno</td>
    <td align="center">Dati: ogni campione, filtri, export CSV</td>
  </tr>
  <tr>
    <td><img src="docs/dashboard-dark.jpg" alt="Tema scuro"></td>
    <td align="center"><img src="docs/dashboard-mobile.jpg" alt="Dal telefono" width="260"></td>
  </tr>
  <tr>
    <td align="center">Tema scuro</td>
    <td align="center">Si usa anche dal telefono (via Tailscale)</td>
  </tr>
</table>

<sub>Gli screenshot usano dati sintetici: nessun operatore, cella o luogo reale.</sub>

Inoltre:

- Segnale (RSRP, RSRQ, banda, cella), connessione reale (HTTP 204) e latenza,
  batteria e temperatura.
- Un verdetto chiaro per un profilo d'uso (streaming in famiglia, 4K, lavoro da
  remoto): va bene, al limite o non basta.
- Stop da remoto e stress test su richiesta con un budget di dati, più uno
  spegnimento termico per un telefono lasciato da solo.
- Settimane di storico restano leggere: le serie di campioni quasi identici
  vengono fuse in automatico, senza cambiare le statistiche.
- Solo libreria standard di Python e JS semplice. Niente database, niente
  account cloud, nessuna richiesta a siti terzi dalle pagine.

## Se qualcosa non va

| Cosa vedi | Cosa fare |
| --- | --- |
| La dashboard dice *offline* | L'agente gira in Termux? Tailscale è acceso su entrambi? |
| Il telefono stampa `uplink NO` | IP o token sbagliati, o collector fermo. `avvia.sh` controlla il PC per te |
| Campi del segnale vuoti, connessione ok | Permessi di Termux:API: [docs/PHONE.md](docs/PHONE.md#check-that-it-works) |
| Buchi nel grafico di notte | Android in sonno profondo smette di riportare la cella: [docs/PHONE.md](docs/PHONE.md#signal-gaps-with-the-screen-off) |
| `403` aprendo la dashboard da un altro dispositivo | Usa l'indirizzo Tailscale del PC, non quello della LAN di casa (o avvia con `--allow-lan`) |

## Struttura

```text
agent/       sul telefono: misure, outbox, script di installazione (avvia.sh)
collector/   sul PC: ricevitore, archivio, le tre pagine, font
tools/       strumenti facoltativi lato PC (segnale via ADB, stress test in tethering)
tests/       test su dati sintetici
docs/        guide e screenshot
```

## Documentazione (in inglese)

- [Telefono](docs/PHONE.md): permessi, letture a schermo spento, avvio automatico
- [Uso](docs/USAGE.md): opzioni del collector, archivio dati, sicurezza, API, controllo remoto
- [Leggere i numeri](docs/METRICS.md): le tre pagine e la scala del segnale
- [Sviluppo](docs/DEVELOPMENT.md): test e formato dei campioni

## Privacy e sicurezza

I campioni veri contengono operatore e identificativi di cella, che possono
localizzare il telefono: per questo `collector/data/` è escluso da git e non
lascia mai il tuo PC. Il collector risponde solo a questo PC e ai tuoi
dispositivi Tailscale, ogni API richiede il token, e gli altri siti aperti nel
browser non possono raggiungerlo. Parla HTTP semplice: tienilo su Tailscale,
mai su un'interfaccia pubblica. Dettagli in
[docs/USAGE.md](docs/USAGE.md#security).

## Licenza

[MIT](LICENSE). Font: Plus Jakarta Sans e IBM Plex Mono, SIL Open Font License
(vedi `collector/fonts/`).
