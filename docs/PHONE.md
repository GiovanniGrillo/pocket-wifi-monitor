# Phone setup (Termux)

[Back to the README](../README.md)

How to run `phone_agent.py` on an Android phone with a SIM. Menu names below
are from MIUI/HyperOS (Xiaomi); other Android skins use similar ones.

## Requirements

- Termux and Termux:API, both from F-Droid (same source, so they can talk to
  each other).
- Tailscale, signed in to the same tailnet as the PC.
- Termux:Boot (F-Droid, opened once) for the auto-start after a reboot.
- Python and the `termux-api` package in Termux (`avvia.sh` installs them).
- The Phone and Location permissions granted to the Termux:API app.
- The phone on a charger for any long collection.

## Setup

Start the collector on the PC first (see the [README](../README.md#quick-start))
and note its token and its Tailscale address (`tailscale ip -4` on the PC).

Copy these files from `agent/` to the phone's `Download` folder: `avvia.sh`,
`phone_agent.py`, `bands.py`, `run_agent.sh`, `boot-start-agent.sh`. Then in
Termux:

```bash
termux-setup-storage                          # once, tap "Allow"
bash ~/storage/shared/Download/avvia.sh
```

`avvia.sh` does everything, in this order:

1. installs Python and `termux-api` if they are missing;
2. the first time only, asks for the PC's Tailscale address and the token
   (typed hidden) and saves them in `~/.profile`, readable only by Termux;
3. copies the agent into Termux's private home and installs the auto-start
   script for Termux:Boot;
4. checks that the phone can read the cell and that the PC answers;
5. starts the agent.

To update the agent, copy the new files to `Download` and run the same command:
it asks nothing the second time. The values stay on the phone: never put the
real IP or token in a script or a repo.

## Check that it works

Termux prints one line per sample with band, RSRP, HTTP code and uplink state.
On the PC, open `http://127.0.0.1:8099`. Samples are written to
`collector/data/`, which stays local and is ignored by git.

If the signal fields are empty:

1. Check the Termux:API app is installed, not only the Termux package.
2. Check the Phone and Location permissions again.
3. Turn off battery optimization for both Termux and Termux:API.
4. Run `termux-telephony-cellinfo` by hand and see what it returns.
5. Some MIUI/Android versions simply return less. The agent keeps measuring
   HTTP connectivity either way.

## Signal gaps with the screen off

With the screen off and the phone in deep sleep (doze), MIUI/Android may return
nothing from `termux-telephony-cellinfo`. The modem stays connected and the HTTP
uplink keeps working, but the system does not report RSRP or the band at that
moment. In the "Signal over time" chart these samples appear as empty circles at
the bottom. They are not lost: the sample was delivered, only the signal number
is missing, and it cannot be recovered later because the system never produced
it.

To reduce the gaps, especially at night:

1. Give **Termux:API** location access **"Allow all the time"**, not "only while
   using the app". The cell API needs background location.
2. Set battery usage to **No restrictions** for **Termux:API** as well, not only
   for Termux.
3. On some MIUI/HyperOS versions, enable **Autostart** for Termux:API.
4. The wake-lock keeps the CPU awake but does not unlock location in doze on its
   own. The "Allow all the time" permission from step 1 is what matters.

This is not guaranteed: in deep sleep Android can still throttle the API, but it
usually recovers most of the night hours.

## Start after a reboot

`avvia.sh` installs `~/.termux/boot/start-agent.sh` for you. It needs the
**Termux:Boot** app from F-Droid, opened once. After a reboot the script waits
a few seconds for mobile data and Tailscale, loads the values from
`~/.profile` and starts the copy of the agent in Termux's home, not the files
in `Download`, which other apps with storage access could change. The phone
needs mobile data and Tailscale running.

## Storage on the phone

Every sample is written to `~/data/outbox.jsonl` before it is sent, so a PC that
is off for a day loses nothing. Once everything is delivered and the file
passes 4 MB, it is compressed into `~/data/archive/` (about ten times smaller)
and started afresh; archives older than 90 days are deleted.

## After a remote stop

A sensor stopped from the dashboard exits on the phone and cannot be restarted
remotely. Press *Resume sensor* on the dashboard to clear the stop, then run
`bash ~/storage/shared/Download/avvia.sh` (or `run_agent.sh`) again in Termux.
