# Pocket-WiFi Monitor

English · [Italiano](README.it.md)

Is the mobile signal at that house, cabin or office good enough? Leave an old
Android phone with the SIM there for a few days: it measures signal and real
connectivity around the clock and sends everything to your PC at home, where a
small dashboard gives you a plain verdict before you commit to a SIM, a
contract or a 4G/5G router.

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/dependencies-none-success)
![License](https://img.shields.io/badge/license-MIT-blue)

![Overview dashboard](docs/dashboard-overview.jpg)

## How it works

```text
 1. The phone measures        2. It sends over Tailscale      3. You read the verdict
 ┌──────────────────────┐     ┌──────────────────────┐      ┌──────────────────────┐
 │ Android + SIM        │ ──▶ │ PC at home           │ ──▶  │ http://127.0.0.1:8099│
 │ signal, band, 204    │     │ stores the samples   │      │ "Looks good" for     │
 │ check, every ~15 s   │     │ (no cloud, no DB)    │      │ "Family / streaming" │
 └──────────────────────┘     └──────────────────────┘      └──────────────────────┘
```

If the PC is off, the phone keeps everything in an outbox and catches up later:
nothing is lost.

## Quick start

You need [Tailscale](https://tailscale.com) on both devices (free, same
account) and Python 3.10+ on the PC.

**1. On the PC**: start the collector.

```bash
cd collector && ./start.sh          # then open http://127.0.0.1:8099
```

The first run creates the token by itself: nothing to configure.

**2. Add the phone**: press **Add phone** in the dashboard. On the phone,
install Tailscale (same account as the PC) and, from F-Droid, **Termux**,
**Termux:API** and **Termux:Boot** (open it once). Then scan the QR code: the
page that opens has a one-line command and a *Copy* button. Paste it into
Termux and press Enter.

![Add a phone: QR code and one command](docs/add-phone.jpg)

The command installs what is missing, connects the phone to your PC (address
and token come from the PC: nothing to type), sets up the auto-start after a
reboot and starts measuring. The dialog shows when the first data arrives.

**3. Leave the phone on the charger** and check the dashboard. Battery and
permission settings that keep readings coming with the screen off are in
[docs/PHONE.md](docs/PHONE.md).

## What you get

| Page | What it answers |
| --- | --- |
| **Overview** (`/`) | Is it working right now? Live signal, connectivity, battery, last 24 h to all time |
| **Analysis** (`/stats`) | Is this spot good enough for my use? Verdict per profile, weak hours, day by day |
| **Data** (`/explore`) | What exactly was measured? Every sample, filters, CSV export |

<table>
  <tr>
    <td><img src="docs/analysis.jpg" alt="Analysis page"></td>
    <td><img src="docs/data.jpg" alt="Data explorer"></td>
  </tr>
  <tr>
    <td align="center">Analysis: verdict, signal meter, day by day</td>
    <td align="center">Data: every sample, filterable, CSV export</td>
  </tr>
  <tr>
    <td><img src="docs/dashboard-dark.jpg" alt="Dark theme"></td>
    <td align="center"><img src="docs/dashboard-mobile.jpg" alt="On a phone" width="260"></td>
  </tr>
  <tr>
    <td align="center">Dark theme</td>
    <td align="center">Works on a phone too (over Tailscale)</td>
  </tr>
</table>

<sub>Screenshots use synthetic data: no real carrier, cell or place is shown.</sub>

Also included:

- Signal (RSRP, RSRQ, band, cell), real connectivity (HTTP 204) and latency,
  battery and temperature.
- A plain verdict for a usage profile (family streaming, 4K, remote work):
  good, borderline or not enough.
- Remote stop and an on-demand stress test with a data budget, plus a thermal
  cut-off for a phone left unattended.
- Weeks of history stay light: runs of near-identical samples are merged
  automatically, without changing the statistics.
- Python standard library and vanilla JS only. No database, no cloud account,
  no third-party requests from the pages.

## If something is off

| What you see | What to do |
| --- | --- |
| Dashboard says *offline* | Is the agent running in Termux? Is Tailscale on, on both devices? |
| Phone prints `uplink NO` | The collector is stopped, or Tailscale is off on one of the two devices |
| *Link expired* on the phone | Press **Add phone** again: a link lasts 30 minutes |
| The agent stopped on the phone | In Termux: `bash ~/.pocket-wifi/start.sh` |
| Signal fields empty, connectivity fine | Termux:API permissions: [docs/PHONE.md](docs/PHONE.md#check-that-it-works) |
| Gaps in the chart at night | Android in deep sleep stops reporting the cell: [docs/PHONE.md](docs/PHONE.md#signal-gaps-with-the-screen-off) |
| `403` opening the dashboard from another device | Use the PC's Tailscale address, not the home LAN one (or start with `--allow-lan`) |

## Project layout

```text
agent/       on the phone: sampling, outbox, installer and start script
collector/   on the PC: receiver, storage, the pages, pairing (QR code), fonts
tools/       optional PC-side tools (ADB signal reader, tethering stress test)
tests/       unit tests on synthetic data
docs/        guides and screenshots
```

## Documentation

- [Phone setup](docs/PHONE.md): permissions, screen-off readings, auto-start
- [Usage](docs/USAGE.md): collector options, data storage, security, API, remote control
- [Reading the numbers](docs/METRICS.md): the three pages and the signal scale
- [Development](docs/DEVELOPMENT.md): tests and the sample format

## Privacy and security

Real samples contain the carrier and cell identifiers, which can locate the
phone, so `collector/data/` is git-ignored and never leaves your PC. The
collector answers only this PC and your Tailscale devices, every API needs the
token (created on the first run, kept in `collector/data/config.json`), and
other websites open in your browser cannot reach it. It speaks plain HTTP: keep
it on Tailscale, never on a public interface. Details in
[docs/USAGE.md](docs/USAGE.md#security).

## License

[MIT](LICENSE). Fonts: Plus Jakarta Sans and IBM Plex Mono, SIL Open Font
License (see `collector/fonts/`).
