# Development

[Back to the README](../README.md)

## Tests

```bash
python3 -m unittest discover -s tests
```

The tests use synthetic data only:

- `test_bands.py`: band decoding and signal classification;
- `test_http_check.py`: the connectivity probe (204 vs captive portals);
- `test_collector.py`: aggregation, malformed and duplicate records,
  compaction, the HTTP checks (cross-site requests, DNS rebinding), pairing,
  the token file, gzip and the QR encoder (compared with `qrencode` when it is
  installed);
- `test_outbox.py`: the phone's outbox delivery and rotation.

## Sample format

Each sample is a JSON object. The collector needs only `timestamp` (ISO 8601
with offset) and `source`; it stores any other field as is, and the dashboard
uses the ones it knows:

```json
{
  "timestamp": "2026-01-01T12:00:00+00:00",
  "source": "phone",
  "sig_rsrp": -97,
  "sig_rsrq": -11,
  "sig_band": "B20 (800)",
  "http_ok": true,
  "http_ms": 84,
  "batt_pct": 88
}
```

Samples are de-duplicated on `(source, timestamp)`, so an agent can safely
re-send its outbox.

A merged (compacted) record is an ordinary sample with four extra fields, which
only the collector sets (they are stripped from anything a client sends):

```json
{"timestamp": "2026-01-01T08:00:12+00:00", "t_end": "2026-01-01T08:59:40+00:00",
 "n": 118, "sig_rsrp": -97, "rsrp_min": -99, "rsrp_max": -95}
```

Every aggregate weighs a record by `n`, so merged and raw data give the same
statistics.

## Adding a sensor

Keep the JSON contract above and keep the transport separate from collection,
so the outbox keeps working offline. Never put real data in fixtures: use
synthetic carriers, cell IDs and timestamps.

## Private data

`collector/data/` is git-ignored and ships only a `.gitkeep`. Do not commit
tokens, Tailscale IPs, carriers or real logs in scripts, issues or commits.
