# Aion 2 Network Monitor (Aion 2 Ağ İzleyici)

**English** · [Türkçe](README.tr.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Python 3](https://img.shields.io/badge/python-3-blue.svg)
![Platform: Linux](https://img.shields.io/badge/platform-Linux-lightgrey.svg)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen.svg)

A local, privacy-friendly network quality monitor for **Aion 2** players on Linux. It shows your connection to the game server, your home router and the wider internet side by side, so that when the game freezes or disconnects you can tell whether the problem is in the game, in your home network or on the internet.

> **Language note:** The application's user interface, messages, logs, scripts and most of the in-repository documentation are in **Turkish**. This README is the English overview; the full Turkish guide is in [README.tr.md](README.tr.md).

> **Disclaimer:** This is an unofficial, fan-made tool. It is not affiliated with, endorsed by or connected to NCSOFT or Aion 2. It never sends anything to the game servers and does not modify the game.

---

## Table of contents

- [Features](#features)
- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Installation](#installation)
- [Usage](#usage)
- [Reading the dashboard](#reading-the-dashboard)
- [Optional: AI evaluation](#optional-ai-evaluation)
- [Optional: packet header capture](#optional-packet-header-capture)
- [Where data is stored](#where-data-is-stored)
- [What the app does not touch](#what-the-app-does-not-touch)
- [Known limitations](#known-limitations)
- [Uninstalling](#uninstalling)
- [Development](#development)
- [License](#license)

## Features

- **Live dashboard in your browser** at `http://127.0.0.1:8765` (bound to localhost only, not reachable from other machines).
- **Per-connection strips** with current latency, jitter and packet loss plus a rolling chart for:
  - the game's connections (detected automatically when the game is running),
  - your home router,
  - internet references (Cloudflare `1.1.1.1`, Google DNS `8.8.8.8`),
  - Discord,
  - any extra targets you add yourself.
- **Configurable yellow/red thresholds**; colored strips and red markers on the chart when a threshold is crossed.
- **Event log** of threshold breaches and Cloudflare WARP state changes, filterable by date, with **CSV export** of events and raw measurements.
- **Passive game monitoring** — the game's connections are never probed; the app only reads statistics the operating system already keeps.
- **Route tracing** towards two neutral servers to spot where along the path problems appear.
- **Optional hourly AI evaluation** of the measurements using free LLM APIs (OpenRouter, Groq, Google Gemini), with all addresses and personal identifiers masked before anything leaves your computer.
- **Optional packet header capture** around bad moments, kept in RAM and size-capped.
- **Optional autostart** at login via a systemd user service.
- **No third-party Python packages** — only the Python standard library. The chart library (uPlot) is bundled locally, so the page works offline.

## How it works

| Layer | Method |
|---|---|
| Game connections | Reads TCP statistics of the game's existing sockets with `ss` (passive, no packets sent) |
| Home router | ICMP ping to the default gateway (read from `/proc`) |
| Internet references | DNS queries to `1.1.1.1` and `8.8.8.8` |
| Discord | Connection check to `gateway.discord.gg` |
| WARP | `warp-cli status` (read only) |
| Route tracing | Small ICMP probes to two neutral servers (never to game servers) |

Measurements are stored in a local SQLite database and served to the browser by a small built-in web server.

When the computer sleeps, nothing is measured. On wake-up, open alerts are closed at the last measurement before the sleep, the sleep is logged as a `host_sleep` diagnosis, and the router and internet checks pause for the first 30 seconds while the network interface comes back. A game connection that survives the sleep is not judged until it receives data again. A sleep is never counted as a network fault.

## Requirements

- **Linux** (developed and tested on a KDE desktop; uses `ss`, `/proc` and optionally systemd).
- **Python 3** (tested with 3.14). No `pip install` needed.
- Optional: `systemd` (for autostart), `warp-cli` (for WARP status), `tcpdump` (for packet header capture), `node` (only for running the JavaScript tests).

## Installation

```bash
git clone https://github.com/hazarute/Aion2_Ag_Izleyici.git
cd Aion2_Ag_Izleyici
bash scripts/install.sh
```

The installer creates two desktop and application-menu shortcuts: **Ağ İzleyici** (open) and **Ağ İzleyiciyi Kapat** (close). It writes only to your own user folders, asks for no administrator password and can be run again safely. If KDE asks whether the shortcut is trusted on first click, choose **Run** / **Trust**.

## Usage

- **Open:** double-click **Ağ İzleyici** on the desktop. Your default browser opens the dashboard and measuring starts automatically. Clicking again while it is running only re-opens the page.
- **Close:** the **Uygulamayı kapat** ("Close application") button on the page, or the **Ağ İzleyiciyi Kapat** shortcut. Closing the browser tab does *not* stop the app; it keeps measuring in the background.
- **Pause:** the **Durdur** ("Stop") button pauses measuring without closing the app; it turns into **Başlat** ("Start") to resume.

Command line:

```bash
bin/ag-izleyici start     # start
bin/ag-izleyici stop      # stop
bin/ag-izleyici status    # running or not
bin/ag-izleyici rapor     # print the latest AI evaluation reports
```

### Autostart at login (off by default)

Toggle it in **Ayarlar** (Settings) → **Açılış** (Startup) on the page, or from the terminal:

```bash
bash scripts/enable-autostart.sh
bash scripts/disable-autostart.sh
bin/ag-izleyici autostart status
```

It installs a systemd *user* service (`~/.config/systemd/user/aion2-ag-izleyici.service`), needs no root and affects no other users. If you move the project folder, disable and re-enable autostart once.

## Reading the dashboard

The top bar holds the start/stop button, measuring interval (default 2 s), visible time window (default 15 min), WARP status, **Ayarlar** (Settings) and **Uygulamayı kapat** (Close). A legend above the strips explains the chart lines:

| On the chart | Meaning |
|---|---|
| Solid blue line | **Latency** — round-trip time in ms |
| Dashed purple line | **Jitter** — how much latency varies between measurements |
| Red vertical line | Latency, jitter or loss crossed the **red** threshold at that moment |
| Gap in the line | No response for that measurement |
| Long straight line | No measurements recorded in between; the two ends are joined |

Strip background colors: plain = fine, **yellow** = warning threshold crossed, **reddish** = bad threshold crossed, **grey** = idle (a game connection with no traffic at the moment, so the values are not meaningful). Game strips fade and show "bağlantı yok" (no connection) about 30 s after a connection ends and disappear after about 2 min.

Default thresholds (editable in Settings): latency 100 / 200 ms, packet loss 1 % / 10 %, jitter 30 / 50 ms (yellow / red).

## Optional: AI evaluation

Off by default. When enabled, about 2 minutes after each hour ends the app builds a numeric summary of that hour (typical and worst values per layer, problem moments, route trace summary) and asks a free LLM service where the problems most likely came from (home network, ISP, WARP, path to the game server, the computer itself, or unclear) and how confident it is. The result is stored for you to read only; the app never acts on it. The hour's overall status (good / warning / bad) is decided by a fixed rule in the app, not by the model. A red moment on the computer, network card or route trace raises the status (to warning) only if the main game connection was degraded at the same time. Time the computer spent asleep is not a problem moment and does not worsen the status; the summary lists it separately. Main connection renewals (e.g. a character switch) are not sent as problem moments, only their count. Latency spikes on the secondary game connections are counted on one line instead of listed one by one when the main connection was healthy at the same time; spikes while the main connection was not measured (e.g. while the game was starting) are counted separately on the same line. When a main connection outage ended with the game reconnecting, the report says so. Before a report is stored, the app corrects overclaims and causes that do not fit the layer or the time: a yellow moment on the computer, network card or route trace cannot have high or medium confidence; a route trace (which goes to reference sites) is never blamed on the path to the game server or on the computer, and a computer or network card moment is never blamed on anything but the computer: such causes become "unclear" and a high or medium confidence drops to low; and a game connection, router, internet or diagnosis moment blamed on the computer becomes "unclear" with low confidence when no computer or network card moment happened at the same time (within 10 seconds; this check is skipped when the stored summary's list of moments was cut). Each corrected moment shows the reason on an "Uygulama düzeltmesi" (app correction) line in the report. If an answer contradicts the measurements (a number not in the summary, describing the game connection while the game was closed, claiming freezes while the game connection had no problem, calling targets that degraded together "single-target"), it is rejected and the next service is tried; if no service gives a clean answer, the first one is kept and an "İçerik uyarısı" (content warning) line shows the contradiction. Numbers in the report text that do not appear in the summary are listed as "Doğrulanamayan sayılar" (unverified numbers). Moments the service gave no cause for are shown as "unclear". A short dropout while the computer goes to sleep (the network card is switched off) is not a problem moment. For hours when the game was closed, the service is told the game connection was not measured. Jitter and loss moments on router and internet targets last as long as the underlying spike, not as long as the rolling value stays high. Prompts and reports are in English.

**Privacy:** raw records are never sent. All IP addresses are replaced with labels such as `router_a`, and the hostname, username and folder paths are removed. The summary is scanned again right before sending; if anything identifying remains, the report is not sent. API keys live only in the config file below.

Create `~/.config/aion2-ag-izleyici/ai.json` (or under `$XDG_CONFIG_HOME`) and restrict it with `chmod 600`:

```json
{
  "providers": [
    {"name": "openrouter", "base_url": "https://openrouter.ai/api/v1",
     "model": "openrouter/free", "api_key": "", "timeout_s": 60},
    {"name": "groq", "base_url": "https://api.groq.com/openai/v1",
     "model": "openai/gpt-oss-120b", "api_key": "", "timeout_s": 60,
     "max_input_tokens": 5000},
    {"name": "gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
     "model": "gemini-3.8-flash", "api_key": "", "timeout_s": 60}
  ]
}
```

Providers are tried in order; one with an empty `api_key` is skipped, and the next is used if one fails or runs out of quota. Changes are picked up within about a minute without restarting. Free-tier quotas and model names change over time — if a provider reports "model not found", update the `model` field from its current docs.

Read reports with `bin/ag-izleyici rapor` (`--son 10` for the last 10, `--notlar` for grouped development notes).

## Optional: packet header capture

Installed separately and only if you want it:

```bash
sudo bash scripts/paket-kaydi-kur.sh      # install (close the game first; requires tcpdump)
sudo bash scripts/paket-kaydi-kaldir.sh   # remove
```

A small background service records only the **first 96 bytes** of each packet (the headers; when they are shorter, a few dozen bytes of payload can be included) for the game's main connection (port 13328) and non-standard UDP traffic. The ring buffer (20 × 10 MB) lives in RAM under `/run/aion2-paket-kaydi`, so it does not wear out your SSD and is cleared on reboot. When the app detects a red moment it saves a copy of the surrounding capture (at most 300 MB in total, deleted after 7 days). Total usage never exceeds 1 GB. The service only listens; it sends nothing and changes no network settings. The service runs only while the app is measuring: it starts with the app, stops when you quit or pause it (also if the app crashes) and never starts on its own at boot. The installer lets your account start and stop that one service without a password. If you installed it earlier, run the install script once more. Only the app instance on the default port (8765) manages it.

## Where data is stored

| What | Path |
|---|---|
| Database (measurements, events, reports) | `~/.local/share/aion2-ag-izleyici/izleyici.db` |
| Logs and PID file | `~/.local/state/aion2-ag-izleyici/` (`izleyici.log`, `izleyici-baslatma.log`) |
| Saved packet snapshots | `~/.local/state/aion2-ag-izleyici/pcap/saved` |
| AI config | `~/.config/aion2-ag-izleyici/ai.json` |

Retention defaults: measurements 7 days, events and AI reports 90 days (changeable in Settings). The database schema is documented in [docs/veritabani.md](docs/veritabani.md) (Turkish), including a disk-usage estimate.

## What the app does not touch

- It **never changes** network settings: WARP, routes, DNS and firewall are only read, never modified.
- It **never sends anything to game servers** and refuses to add game addresses as manual targets while the game is running.
- The only actively probed targets are your router, `1.1.1.1`, `8.8.8.8`, `gateway.discord.gg`, targets you add, and two neutral route-trace hosts (`mirror.fra10.de.leaseweb.net`, `www.ulakbim.gov.tr`).
- The AI evaluation connects to the internet only if you enable it.

## Known limitations

- Game connection values are the kernel's **smoothed averages**; very short spikes may not be visible.
- Thresholds are shared by all connections.
- Only the game's **TCP** connections are measured. No game UDP traffic was seen during testing, but any UDP traffic (e.g. in dungeons or voice chat) would not be covered.
- Discord and name-based targets depend on your system DNS; a DNS problem shows up as "yanıt yok" (no response) on those strips.
- The router strip needs ICMP ping permission on your system.
- Linux only.

## Uninstalling

1. If autostart is on, turn it off first (Settings → Startup, or `bash scripts/disable-autostart.sh`).
2. Close the app, then run:

   ```bash
   bash scripts/uninstall.sh
   ```

   This removes only the shortcuts. The database is kept; delete `~/.local/share/aion2-ag-izleyici/` manually if you want. Delete the project folder to remove the app completely.

## Development

```
aion2_ag_izleyici/   Python package (monitor, web server, database, AI client, …)
aion2_ag_izleyici/static/   Browser UI (HTML, CSS, JavaScript, bundled uPlot)
bin/ag-izleyici      Command-line launcher
scripts/             Install, autostart and packet-capture scripts
tests/               Python unittest suite (+ Node-based checks for the UI)
docs/                Design notes and plans (Turkish)
```

Run the tests:

```bash
python -m unittest discover -s tests
```

The UI checks in `tests/js/` run automatically when `node` is installed.

## License

Released under the [MIT License](LICENSE).

The bundled [uPlot](https://github.com/leeoniya/uPlot) chart library is © Leon Sorokin, also under the MIT License (see `aion2_ag_izleyici/static/vendor/LICENSE-uPlot.txt`).
