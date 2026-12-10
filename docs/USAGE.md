# Usage

[Back to the README](../README.md)

## Running the collector

`collector/start.sh` starts the collector on port 8099. If Tailscale is off it
switches it on for the session (asking for `sudo`) and off again when you stop
the collector with Ctrl+C. To run it by hand:

```bash
python3 collector/collector.py
```

The first run creates a random token and keeps it in
`collector/data/config.json` (readable only by you); the phone gets it from
the installer, so you never type it. To use a token of your own, export
`POCKET_WIFI_TOKEN` before starting: it takes precedence. `--token` works too
but puts the secret on the command line, where any local user can read it with
`ps`.

| Option | Default | What it does |
| --- | --- | --- |
| `--port` | `8099` | port to listen on |
| `--bind` | `0.0.0.0` | address to listen on |
| `--token` | saved one | shared secret instead of the one in `data/config.json` (prefer `POCKET_WIFI_TOKEN`) |
| `--stale` | `120` | seconds without a sample before the phone shows as stopped |
| `--no-compact` | off | keep every raw sample instead of merging similar ones |
| `--allow-lan` | off | also answer devices on the home LAN, not only localhost and Tailscale |
| `--allow-host NAME` | none | extra host name accepted in the `Host` header (e.g. an `/etc/hosts` alias) |
| `--notify-url URL` | off | push notifications (e.g. an ntfy topic): offline, overheating, SIM lost |
| `--offline-min` | `60` | minutes without data before the offline notification |
| `--auto-stress HOURS` | off | local hours for automatic stress tests, e.g. `13,21` |
| `--auto-stress-mb` | `50` | data budget of each automatic stress test |

## Data storage

Samples are kept in `collector/data/remote_YYYYMMDD.jsonl`, one file per day
(the Data page exports CSV when you want a spreadsheet), and loaded once at
startup; the pages read them from memory. A phone that
re-sends its outbox is harmless: samples are de-duplicated on
`(source, timestamp)`.

Every 30 minutes, runs of consecutive samples that say the same thing (same
cell, band, quality and connectivity, RSRP/RSRQ within 2 dB, no gap over
5 minutes) are merged into one record that remembers how many samples it
holds, when the run ended and its RSRP range. A run never crosses an hour, so
the hour-of-day and day-by-day statistics stay exact; the last 6 hours stay
sample by sample. In practice this cuts the stored records by 10 to 20 times.

The first time, the original files are moved to
`collector/data/raw_backup_<date>/`: delete that folder once you trust the
result. Start with `--no-compact` to keep every raw sample.

## Security

The collector speaks plain HTTP and relies on Tailscale's WireGuard encryption
in transit, so never expose it on a public interface without a TLS reverse
proxy. It always has a token: the one created on the first run, if you did not
give one.

Built-in protections:

- only this PC (`127.0.0.1`/`::1`) and Tailscale addresses (`100.64.0.0/10`,
  `fd7a:115c:a1e0::/48`) are served; pass `--allow-lan` to accept the home LAN
  too (the token then travels in clear over Wi-Fi);
- the `Host` header must be an IP, `localhost`, this machine's name or a
  `*.ts.net` MagicDNS name (blocks DNS rebinding; add aliases with `--allow-host`);
- POSTs must be `application/json` and, when a browser sends an `Origin`, come
  from the collector's own pages: other websites open on this PC cannot start a
  stress test, stop the sensor or inject samples through the localhost exemption;
- every stored value is checked (numbers must be numbers, text is capped) and
  the pages escape what they show;
- a pairing link (`/p/<code>`) is made only from this PC's dashboard, lasts
  30 minutes, and stops working as soon as a newer one is made; it is the only
  thing that hands out the token, and only to Tailscale devices;
- pages are served with a Content-Security-Policy, `nosniff` and no framing,
  and load nothing from third parties (the fonts are in `collector/fonts/`).

For defence in depth, bind it to the Tailscale address only:

```bash
python3 collector/collector.py --bind "$(tailscale ip -4 | head -1)"
```

## API

All endpoints need the token in the `X-Token` header (requests from the PC
itself are allowed without it, after the checks above), except the pairing link,
where the code stands in for it. Large responses are gzip-compressed when the
client asks for it.

| Endpoint | Method | What it does |
| --- | --- | --- |
| `/ingest` | POST | one sample (object) or a batch (array, oldest first) |
| `/data` | GET | the latest sample and how old it is |
| `/history?days=N` | GET | aggregates, series and verdict inputs for the last N days |
| `/recent?n=&days=&meta=1` | GET | the last samples, compacted for the tables |
| `/control` | GET / POST | remote stop flag and stress-test command |
| `/pair` | POST | a new pairing code, with its link, command and QR code (SVG) |
| `/pair` | GET | how far the phone got: `waiting`, `opened`, `installing`, `connected` or `expired` |
| `/p/<code>` | GET | the page the phone opens from the QR code |
| `/p/<code>/install.sh` | GET | the phone installer, with this collector's address and token |
| `/agent/<file>` | GET | the agent files the phone installs and updates from |

Pages: `/` (Overview), `/stats` (Analysis), `/explore` (Data).

## Remote control

From the dashboard, or with `POST /control`, even from outside the house:

- **Stop / resume the sensor.** The phone reads the flag on its next cycle and
  exits cleanly. A stopped agent cannot be restarted remotely: clear the flag
  with *Resume sensor*, then run `bash ~/.pocket-wifi/start.sh` in Termux.
- **On-demand stress test.** Multi-stream download plus latency under load,
  with a data budget chosen at the time. The result comes back on the
  dashboard.

## Thermal safety

The agent watches the battery temperature in two stages:

- **Warning** (`--max-temp`, default 44 °C): keeps measuring and marks the
  sample as hot.
- **Emergency** (`--shutdown-temp`, default 46 °C, for a few readings in a
  row): raises an alert, releases the wake-lock so the phone can sleep and cool
  down and, only on a rooted device, powers it off.

A non-rooted Android cannot power itself off from an app. There the agent does
what it can (stop, sleep, alert) and the last line of defence is the phone's own
hardware protection.

## Optional tools

Signal over USB/ADB, without Termux:

```bash
python3 tools/adb_signal.py --loop --interval 5 --csv
```

Throughput and bufferbloat over USB tethering. The defaults can use up to about
300 MB; the `--budget-mb` cap is approximate to the size of each downloaded
chunk:

```bash
python3 tools/stresstest.py --budget-mb 100 --phase 20
```
