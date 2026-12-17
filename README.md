# AutoRewarder

Desktop automation tool for Microsoft Rewards with multi-account support, parallel quota auto-detection, daily tasks, visual search, and Android emulator (LDPlayer) Bing mobile check-in.

## Features
- **Multi-Account Management**: Compact account list with batch selection (`All` / `None`), per-account search limits, and live `Running` highlight.
- **Fast Quota Auto-Detection (`Detect`)**: Parallel detection of daily PC & Mobile search caps across all ready profiles.
- **Run Modes**: Full run, `Daily tasks only`, and `Check-in only` (Android emulator mobile check-in).
- **Android Emulator Support**: Automatic Bing launch, foreground recovery, feedback popup dismissal, and Rewards check-in.
- **OS Scheduling**: Built-in Windows Task Scheduler and Linux systemd timer support.

## Running from Source
```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
python AutoRewarder.py
```

## Author
erenoia
