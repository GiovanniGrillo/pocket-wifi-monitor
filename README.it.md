# Pocket-WiFi Monitor

[English](README.md) · Italiano

Il segnale mobile in quella casa, baita o ufficio basta davvero? Lasciaci per
qualche giorno un vecchio telefono Android con la SIM: misura segnale e
connessione reale giorno e notte e manda tutto al PC di casa, dove una piccola
dashboard ti dà un verdetto chiaro prima di scegliere una SIM, un contratto o
un router 4G/5G.

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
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
stesso account) e Python 3.10+ sul PC.

**1. Sul PC**: avvia il collector.

```bash
cd collector && ./start.sh          # poi apri http://127.0.0.1:8099
```

Il primo avvio crea da solo il token: non c'è niente da configurare.

**2. Aggiungi il telefono**: premi **Aggiungi telefono** nella dashboard. Sul
telefono installa Tailscale (stesso account del PC) e, da F-Droid, **Termux**,
**Termux:API** e **Termux:Boot** (aprilo una volta). Poi inquadra il QR code:
la pagina che si apre ha un comando di una riga e il pulsante *Copia*.
Incollalo in Termux e premi Invio.

![Aggiungi un telefono: QR code e un comando](docs/add-phone.jpg)

Il comando installa quello che manca, collega il telefono al PC (indirizzo e
token arrivano dal PC: non devi scrivere niente), imposta l'avvio automatico
dopo un riavvio e inizia a misurare. La finestra ti avvisa quando arrivano i
primi dati.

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
| Il telefono stampa `uplink NO` | Il collector è fermo, o Tailscale è spento su uno dei due dispositivi |
| *Link scaduto* sul telefono | Premi di nuovo **Aggiungi telefono**: un link dura 30 minuti |
| L'agente si è fermato sul telefono | In Termux: `bash ~/.pocket-wifi/start.sh` |
| Campi del segnale vuoti, connessione ok | Permessi di Termux:API: [docs/PHONE.md](docs/PHONE.md#check-that-it-works) |
| Buchi nel grafico di notte | Android in sonno profondo smette di riportare la cella: [docs/PHONE.md](docs/PHONE.md#signal-gaps-with-the-screen-off) |
| `403` aprendo la dashboard da un altro dispositivo | Usa l'indirizzo Tailscale del PC, non quello della LAN di casa (o avvia con `--allow-lan`) |

## Struttura

```text
agent/       sul telefono: misure, outbox, installazione e script di avvio
collector/   sul PC: ricevitore, archivio, le pagine, collegamento (QR code), font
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
dispositivi Tailscale, ogni API richiede il token (creato al primo avvio, in
`collector/data/config.json`), e gli altri siti aperti nel browser non possono
raggiungerlo. Parla HTTP semplice: tienilo su Tailscale, mai su un'interfaccia
pubblica. Dettagli in [docs/USAGE.md](docs/USAGE.md#security).

## Licenza

[MIT](LICENSE). Font: Plus Jakarta Sans e IBM Plex Mono, SIL Open Font License
(vedi `collector/fonts/`).
