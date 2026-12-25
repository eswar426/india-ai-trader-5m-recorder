# India AI-Trader v3.0 — Automated 5m Live Upstox Snapshot Recorder

Lightweight 2-block GitHub Actions recorder that captures **every 5 minutes** across NSE/BSE market hours (`09:15`–`15:20 IST`) for **NIFTY 50, BANK NIFTY, SENSEX, and India VIX**, saving gzip-compressed JSONL archives and syncing them automatically to Google Drive (**Live Upstox Snapshots**).

## Schedule (15-Minute Early Buffers Against GitHub Cron Delays)
- **Morning Block:** Triggers at **09:00 IST (`30 3 * * 1-5` UTC)**, sleeps cleanly until `09:15 IST`, records every 5 minutes until `12:15 IST`, and uploads `YYYY-MM-DD_morning_snapshots.jsonl.gz`.
- **Afternoon Block:** Triggers at **12:05 IST (`35 6 * * 1-5` UTC)**, sleeps cleanly until `12:20 IST`, records every 5 minutes until `15:20 IST`, and uploads `YYYY-MM-DD_afternoon_snapshots.jsonl.gz`.
- Automatically skips official NSE/BSE holidays (`data/holidays.py`).

## One-Time Setup (2 Repository Secrets)
Go to **Settings → Secrets and variables → Actions → New repository secret** and add:

1. **`UPSTOX_ACCESS_TOKEN`**: Your read-only Upstox Data-Only API access token.
2. **`RCLONE_CONFIG_B64`**: Base64-encoded `rclone.conf` with a `gdrive` remote connected to your Google Drive:
   ```bash
   # On your local machine (Fedora/Linux):
   rclone config   # Create remote named "gdrive" (type: drive, scope: drive.file)
   base64 -w 0 ~/.config/rclone/rclone.conf
   ```
   Paste the output into `RCLONE_CONFIG_B64`. Even before adding `RCLONE_CONFIG_B64`, every recorded `.jsonl.gz` archive is automatically saved as a 90-day **GitHub Actions Artifact**.

## Manual Test
Open **Actions → Record Live Upstox 5m Snapshots (2-Block) → Run workflow** and pick `dry-run` (offline verification) or `once` (live single tick).
