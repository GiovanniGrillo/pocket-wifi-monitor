# Phone setup (Termux)

[Back to the README](../README.md)

How to turn an Android phone with a SIM into the sensor. Menu names below
are from MIUI/HyperOS (Xiaomi); other Android skins use similar ones.

## Requirements

- Termux and Termux:API, both from F-Droid (same source, so they can talk to
  each other).
- Tailscale, signed in to the same tailnet as the PC.
- Termux:Boot (F-Droid, opened once) for the auto-start after a reboot.
- Nothing to install by hand in Termux: the installer adds Python and
  `termux-api`.
- The Phone and Location permissions granted to the Termux:API app.
- The phone on a charger for any long collection.

## Setup

1. Start the collector on the PC (see the [README](../README.md#quick-start))
   and press **Add phone** in the dashboard. It shows a QR code and a command.
2. Scan the QR code with the phone. The page that opens has the same command
   and a *Copy* button (it also lets that phone open the dashboard later).
3. Open Termux, long-press, *Paste*, Enter.

The command downloads the installer from your PC with the PC's address and
token already in it, so there is nothing to type. The installer:

1. installs Python and `termux-api` if they are missing;
2. saves the PC's address and the token in `~/.pocket-wifi/config`, readable
   only by Termux;
3. downloads the agent from the PC into `~/.pocket-wifi`;
4. installs the auto-start script for Termux:Boot;
5. checks that the phone can read the cell, then starts the agent.

The link in the QR code lasts 30 minutes and only the newest one works: press
**Add phone** again for a new one. Running the command again is safe; it only
refreshes the code and the settings. A phone set up with the old method
(files copied to `Download`) is moved over: its old agent is stopped and its
unsent samples are kept.

### Updates

`~/.pocket-wifi/start.sh` downloads the agent from the PC every time it starts,
so updating the repo on the PC updates the phone at its next start. A file that
does not download completely or is not valid Python is ignored, and the phone
keeps running the copy it has.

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

The installer puts `~/.termux/boot/pocket-wifi.sh` in place. It needs the
**Termux:Boot** app from F-Droid, opened once. After a reboot it waits a few
seconds for mobile data and Tailscale, then starts the agent with
`~/.pocket-wifi/start.sh --boot`, logging to `~/.pocket-wifi/agent.log`. The
phone needs mobile data and Tailscale running.

To start the agent by hand (one line per sample on screen):

```bash
bash ~/.pocket-wifi/start.sh
```

Starting it again replaces the running copy, so two agents never run at once.

## Storage on the phone

Every sample is written to `~/.pocket-wifi/data/outbox.jsonl` before it is sent, so a PC that
is off for a day loses nothing. Once everything is delivered and the file
passes 4 MB, it is compressed into `~/.pocket-wifi/data/archive/` (about ten times smaller)
and started afresh; archives older than 90 days are deleted.

## After a remote stop

A sensor stopped from the dashboard exits on the phone and cannot be restarted
remotely. Press *Resume sensor* on the dashboard to clear the stop, then run
`bash ~/.pocket-wifi/start.sh` in Termux.
