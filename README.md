# furiphone-gnss-rtk

Raw GNSS measurements and an RTK rover for the **FuriPhone FLX1** (MediaTek
MT6635 / MT6877, FuriOS), without the Android container and without an APK.

The phone's GNSS engine already computes pseudoranges, Doppler, carrier phase
and ADR per satellite and frequency; it simply had no user-space client. This
project talks to the vendor HAL over HIDL 2.1 from the host, exposes the
measurements, serves them over the network and drives an RTK solver.

![gnssrtk](docs/gnssrtk.png)

## What you get

- **GTK4/Adw app** with five tabs and a shared status header (state, fix,
  satellite count): receiver on/off and position, logging, per-satellite lock
  and C/N0, RTK (solver + NTRIP), and general configuration.
- **Raw measurements** at 1 Hz as NDJSON: pseudorange, Doppler, C/N0,
  accumulated delta range, carrier phase, carrier frequency, lock state.
- **Logging** per session: `raw.ndjson`, `rover.obs` (RINEX 3.04),
  `track.csv` (position + UTC) and `track.nmea`.
- **Network services**:
  - NMEA 0183 over TCP (default `:10110`)
  - gpsd-compatible JSON over TCP (default `:2947`): `VERSION`, `?WATCH`,
    `?TPV`, `?SKY`, `?DEVICES`
  - RTCM 3 MSM4 rover stream (default `127.0.0.1:9001`) for RTKLIB
- **RTK/PPK**: `rtkrcv` (RTKLIB) is wired to the rover stream and to an NTRIP
  base; the solution is published as NMEA. The same RINEX files can be
  post-processed offline (`rnx2rtkp`).

## Status / limitations

- Measurements, services and logging are verified on hardware: GPS L1 and L5
  are reported (e.g. 1176.45 MHz for L5) with real pseudoranges (~21 000 km).
- Carrier phase (`carrierPhase`, `accumulatedDeltaRangeState`) is only valid
  with a good sky view and full tracking. Indoors it stays at zero, so RTK
  shows *running / no solution* until the phone sees enough satellites and
  the NTRIP mountpoint is configured.
- Offline solving needs a navigation file (BRDC/IGS) and base observations;
  the app records the rover side.

## Architecture

```
MT6635 ── HIDL 2.1 (hwbinder) ──> gnssmeas  (C, libgbinder)
                                     │ NDJSON
                                     ▼
                                  gnssd  (python, root)  ── /run/gnssrtk.sock ──> gnssrtk (GTK4)
                                     │
        ┌────────────────────────────┼───────────────────────────┐
        ▼                            ▼                           ▼
   NMEA :10110                 gpsd :2947                 RTCM :9001 ──> rtkrcv ──> NMEA
        │                            │                           ▲
        └──────────── GeoClue (fix) ─┴──── logs (raw/RINEX/CSV) ──┘   NTRIP base
```

- `src/gnssmeas.c` — HIDL client. Opens `IGnss@2.1`, asks for
  `getExtensionGnssMeasurement_2_1`, registers `setCallback_2_1` with full
  tracking and prints one JSON line per epoch.
- `src/gnssd.py` — daemon: measurement pump, GeoClue poller, TCP services,
  logging, RTCM encoder and solver supervision.
- `src/rtcm.py` — RTCM 3 MSM4 encoder (GPS 1074, Galileo 1094).
- `src/gnssrtk.py` — user interface.
- `tools/` — the diagnostic scripts used to map the HAL (interface oracle,
  GeoClue probe, first measurement dump).

## Requirements

- FuriPhone FLX1 running FuriOS (Linux + Android vendor HAL on the host).
- `libgbinder` and `libglib2.0-dev` (headers), `gcc`.
- `python3-gi`, `python3-dbus`, GTK 4 + libadwaita.
- Optional: `rtklib` (`rtkrcv`, `rnx2rtkp`) — `apt install rtklib`.

## Install

From the release page (recommended):

```sh
sudo dpkg -i furiphone-gnss-rtk_1.0.0_arm64.deb
sudo apt-get -f install     # pulls missing runtime dependencies
```

The package installs the HIDL client, the daemon and the app, enables
`gnssrtk.service` and whitelists `gnssrtk` in GeoClue.

From source:

```sh
sudo ./install.sh
```

The script compiles `gnssmeas`, installs everything under
`/usr/local/lib/gnssrtk`, adds the systemd unit, the desktop entry and the
GeoClue whitelist entry, then enables the daemon.

Manual build of the HIDL client:

```sh
gcc -O2 -o gnssmeas src/gnssmeas.c \
    -I/usr/include/gbinder -I/usr/include/gutil \
    $(pkg-config --cflags --libs glib-2.0) -lgbinder
```

## Usage

```sh
systemctl status gnssrtk     # daemon
gnssrtk                      # GUI
```

- Turn the receiver on in **Inicio**; the header dot turns green and the
  satellite count appears.
- **Log** selects formats and folder, then start/stop a session.
- **Sats** shows per-satellite lock and C/N0.
- **RTK** configures the solver and the NTRIP caster and starts/stops it.
- **Conf** sets the NMEA/gpsd ports and full tracking.

Control socket (for scripts):

```sh
echo '{"cmd":"status"}' | socat - UNIX-CONNECT:/run/gnssrtk.sock
```

Commands: `status`, `gps_start`, `gps_stop`, `log_start`, `log_stop`,
`log_list`, `rtk_start`, `rtk_stop`, `config_get`, `config_set`.

## Notes on the HAL

- `setCallback` 1.0/1.1/2.0 return `SUCCESS` but never enable reporting; only
  `setCallback_2_1` with `enableFullTracking=true` produces data.
- Measurements arrive in binder buffers: the first one is the `GnssData`
  header (vector descriptor + clock), the vector points to the second buffer
  with fixed 224-byte elements (nested 2.1 structure).
- `mnl.prop` is not parsed by this build, and MNL debug logs are streamed to
  the LBS HIDL service instead of a file, so the HAL is the only usable path.

## Credits

RTKLIB by Tomoji Takasu (BSD-2), libgbinder by Jolla/Slava Monich (BSD-3).
