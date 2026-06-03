# ⏰ Python CLI Alarm Clock

A feature-rich, dependency-light alarm clock that lives entirely in your terminal.

## Features

| Feature | Details |
|---|---|
| **Multiple alarms** | Unlimited named alarms stored in `~/.alarm_clock_data.json` |
| **One-shot & recurring** | Fire once, or repeat on any combination of weekdays |
| **Smart snooze** | Snooze from the prompt when the alarm fires, or manually from CLI |
| **Enable / disable** | Toggle alarms on/off without deleting them |
| **Live clock display** | Daemon shows a live HH:MM:SS ticker in the terminal |
| **System notifications** | macOS, Linux (notify-send), Windows (PowerShell toast) |
| **Rich TUI** | Coloured tables, panels, and prompts via `rich` (degrades gracefully without it) |

---

## Quick Start

```bash
# Install the optional (but recommended) dependency
pip install rich

# Add your first alarm
python alarm_clock.py add

# List alarms
python alarm_clock.py list

# Start the daemon (keeps running, fires alarms)
python alarm_clock.py run
```

## All Commands

```
python alarm_clock.py add      # Add a new alarm interactively
python alarm_clock.py list     # Show all alarms
python alarm_clock.py delete   # Delete an alarm by ID
python alarm_clock.py toggle   # Enable / disable an alarm
python alarm_clock.py snooze   # Manually snooze an alarm
python alarm_clock.py clear    # Delete all alarms
python alarm_clock.py run      # Start the alarm daemon (blocking)
```

## Repeat Syntax

When asked for repeat days, you can type:

| Input | Meaning |
|---|---|
| `none` | One-shot (fires once, then disables itself) |
| `daily` | Every day |
| `weekdays` | Monday – Friday |
| `weekends` | Saturday – Sunday |
| `Mon,Wed,Fri` | Any comma-separated day abbreviations |

## Alarm Lifecycle

```
Add ──► Active ──► Rings ──► [Snooze] ──► Rings again
                          └──► [Dismiss] ──► Disabled (one-shot) / Active (recurring)
```

## Data File

Alarms are stored as plain JSON at `~/.alarm_clock_data.json` — you can edit it by hand if needed.

## Dependencies

- **Python 3.10+** (uses `list[int]` type hints)
- [`rich`](https://github.com/Textualize/rich) — optional; falls back to ANSI colours if missing
- No other third-party packages required
