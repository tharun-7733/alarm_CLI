#!/usr/bin/env python3
"""
alarm_clock.py — A feature-rich Python CLI alarm clock.

Usage:
  python alarm_clock.py add       Add a new alarm interactively
  python alarm_clock.py list      Show all alarms
  python alarm_clock.py delete    Delete an alarm
  python alarm_clock.py run       Start the alarm daemon (blocking)
  python alarm_clock.py snooze    Snooze the last triggered alarm
  python alarm_clock.py clear     Clear all alarms
"""

import argparse
import json
import os
import platform
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# Graceful rich import with ASCII fallback
# ---------------------------------------------------------------------------
try:
    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
    from rich.prompt import Prompt, Confirm
    from rich import print as rprint
    from rich.text import Text
    from rich.live import Live
    from rich.align import Align
    RICH = True
except ImportError:
    RICH = False

console = Console() if RICH else None

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
ALARM_FILE = Path.home() / ".alarm_clock_data.json"
SNOOZE_MINUTES = 5
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
WEEKDAY_FULL = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

BANNER = r"""
  ╔═══════════════════════════════════════╗
  ║   🔔  A L A R M   C L O C K  🔔      ║
  ╚═══════════════════════════════════════╝
"""

RING_ART = r"""
       .---.
      /     \
     | () () |
      \  ^  /
       |||||
       |||||
  *** ALARM! ALARM! ALARM! ***
"""

# ---------------------------------------------------------------------------
# Colour helpers (work with and without rich)
# ---------------------------------------------------------------------------
ANSI = {
    "reset":  "\033[0m",
    "bold":   "\033[1m",
    "red":    "\033[91m",
    "green":  "\033[92m",
    "yellow": "\033[93m",
    "cyan":   "\033[96m",
    "magenta":"\033[95m",
    "white":  "\033[97m",
    "dim":    "\033[2m",
}

def c(text: str, *styles: str) -> str:
    """Wrap text with ANSI colour codes (used when rich is unavailable)."""
    if RICH:
        return text  # rich handles its own formatting
    codes = "".join(ANSI.get(s, "") for s in styles)
    return f"{codes}{text}{ANSI['reset']}"


def cprint(text: str, style: str = "white", end: str = "\n") -> None:
    if RICH:
        console.print(text, style=style, end=end)
    else:
        style_map = {
            "bold green": ("green", "bold"),
            "bold red": ("red", "bold"),
            "bold cyan": ("cyan", "bold"),
            "bold yellow": ("yellow", "bold"),
            "bold magenta": ("magenta", "bold"),
            "dim": ("dim",),
            "green": ("green",),
            "red": ("red",),
            "cyan": ("cyan",),
            "yellow": ("yellow",),
        }
        styles = style_map.get(style, ())
        print(c(text, *styles), end=end)


# ---------------------------------------------------------------------------
# Alarm data model
# ---------------------------------------------------------------------------
class Alarm:
    def __init__(
        self,
        alarm_id: str,
        label: str,
        hour: int,
        minute: int,
        repeat_days: list[int],   # 0=Mon … 6=Sun, empty = one-shot
        enabled: bool = True,
        snoozed_until: Optional[str] = None,  # ISO datetime string
    ):
        self.id = alarm_id
        self.label = label
        self.hour = hour
        self.minute = minute
        self.repeat_days = repeat_days       # list of int 0-6
        self.enabled = enabled
        self.snoozed_until = snoozed_until   # None or ISO-8601 string

    # ------------------------------------------------------------------ #
    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "hour": self.hour,
            "minute": self.minute,
            "repeat_days": self.repeat_days,
            "enabled": self.enabled,
            "snoozed_until": self.snoozed_until,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Alarm":
        return cls(
            alarm_id=d["id"],
            label=d["label"],
            hour=d["hour"],
            minute=d["minute"],
            repeat_days=d.get("repeat_days", []),
            enabled=d.get("enabled", True),
            snoozed_until=d.get("snoozed_until"),
        )

    # ------------------------------------------------------------------ #
    def time_str(self) -> str:
        return f"{self.hour:02d}:{self.minute:02d}"

    def repeat_str(self) -> str:
        if not self.repeat_days:
            return "One-time"
        if sorted(self.repeat_days) == list(range(7)):
            return "Every day"
        if sorted(self.repeat_days) == [0, 1, 2, 3, 4]:
            return "Weekdays"
        if sorted(self.repeat_days) == [5, 6]:
            return "Weekends"
        return ", ".join(WEEKDAYS[d] for d in sorted(self.repeat_days))

    def status_str(self) -> str:
        if not self.enabled:
            return "Disabled"
        if self.snoozed_until:
            dt = datetime.fromisoformat(self.snoozed_until)
            if dt > datetime.now():
                return f"Snoozed until {dt.strftime('%H:%M')}"
        return "Active"

    # ------------------------------------------------------------------ #
    def should_ring(self, now: datetime) -> bool:
        """Return True if this alarm should fire at the given moment."""
        if not self.enabled:
            return False

        # Handle snooze
        if self.snoozed_until:
            snooze_dt = datetime.fromisoformat(self.snoozed_until)
            if now < snooze_dt:
                return False
            if now.hour == snooze_dt.hour and now.minute == snooze_dt.minute:
                return True
            # Snooze time passed without firing — clear it
            return False

        if now.hour != self.hour or now.minute != self.minute:
            return False

        if not self.repeat_days:
            return True  # one-shot: fire whenever clock matches

        return now.weekday() in self.repeat_days


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------
def load_alarms() -> list[Alarm]:
    if not ALARM_FILE.exists():
        return []
    try:
        data = json.loads(ALARM_FILE.read_text())
        return [Alarm.from_dict(d) for d in data]
    except (json.JSONDecodeError, KeyError):
        cprint("[!] Alarm file corrupted — starting fresh.", "bold red")
        return []


def save_alarms(alarms: list[Alarm]) -> None:
    ALARM_FILE.write_text(json.dumps([a.to_dict() for a in alarms], indent=2))


# ---------------------------------------------------------------------------
# System notification + sound
# ---------------------------------------------------------------------------
def notify(label: str) -> None:
    """Best-effort system notification."""
    system = platform.system()
    try:
        if system == "Darwin":
            script = (
                f'display notification "Time to wake up!" '
                f'with title "⏰ {label}" sound name "Glass"'
            )
            subprocess.Popen(["osascript", "-e", script],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif system == "Linux":
            subprocess.Popen(
                ["notify-send", f"⏰ {label}", "Time to wake up!"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        elif system == "Windows":
            # Windows toast via PowerShell (no extra deps)
            ps = (
                "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null;"
                "$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText01);"
                f"$template.GetElementsByTagName('text').Item(0).InnerText = '⏰ {label}';"
                "$toast = [Windows.UI.Notifications.ToastNotification]::new($template);"
                "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Alarm Clock').Show($toast);"
            )
            subprocess.Popen(["powershell", "-Command", ps],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass  # Notifications are a bonus — never crash the daemon


def ring_terminal(label: str) -> None:
    """Play audible + visual alarm in the terminal."""
    os.system("cls" if platform.system() == "Windows" else "clear")

    if RICH:
        art = Text(RING_ART, style="bold red")
        msg = Text(f"\n  ⏰  {label}  ⏰\n  {datetime.now().strftime('%A, %B %d  •  %H:%M')}\n",
                   style="bold yellow", justify="center")
        panel = Panel(Align.center(art + msg), border_style="bold red",
                      title="[blink bold white]ALARM[/blink bold white]")
        console.print(panel)
    else:
        print(c(RING_ART, "red", "bold"))
        print(c(f"\n  ⏰  {label}", "yellow", "bold"))
        print(c(f"  {datetime.now().strftime('%A, %B %d  •  %H:%M')}\n", "cyan"))

    # Audible bell — repeated
    for _ in range(5):
        sys.stdout.write("\a")
        sys.stdout.flush()
        time.sleep(0.4)


# ---------------------------------------------------------------------------
# Live clock display (shown while daemon runs)
# ---------------------------------------------------------------------------
def _live_clock_panel(alarms: list[Alarm]) -> str:
    now = datetime.now()
    clock_str = now.strftime("%H:%M:%S")
    date_str  = now.strftime("%A, %B %d %Y")

    upcoming = [
        a for a in alarms
        if a.enabled and not (
            a.snoozed_until and datetime.fromisoformat(a.snoozed_until) > now
        )
    ]

    if RICH:
        lines = [
            f"[bold cyan]  {clock_str}[/bold cyan]",
            f"[dim]  {date_str}[/dim]",
            "",
            f"[bold green]  {len(upcoming)} alarm(s) active[/bold green]  "
            f"[dim]│ Ctrl-C to quit[/dim]",
        ]
        return "\n".join(lines)
    return f"  {clock_str}  |  {date_str}  |  {len(upcoming)} alarm(s) active"


# ---------------------------------------------------------------------------
# Snooze / disable after firing
# ---------------------------------------------------------------------------
def post_ring_action(alarm: Alarm, alarms: list[Alarm]) -> None:
    """After alarm fires, ask user to snooze or dismiss."""
    print()
    if RICH:
        choice = Prompt.ask(
            "[bold yellow]  Press [S] to snooze, [D] to dismiss[/bold yellow]",
            choices=["s", "d", "S", "D"],
            default="d",
        ).lower()
    else:
        choice = input("  Press [S] to snooze, [D] to dismiss: ").strip().lower()

    if choice == "s":
        until = datetime.now() + timedelta(minutes=SNOOZE_MINUTES)
        alarm.snoozed_until = until.isoformat()
        cprint(f"  💤  Snoozed for {SNOOZE_MINUTES} minutes (until {until.strftime('%H:%M')})", "bold cyan")
    else:
        alarm.snoozed_until = None
        # Disable one-shot alarms after firing
        if not alarm.repeat_days:
            alarm.enabled = False
            cprint("  ✓  One-shot alarm dismissed and disabled.", "bold green")
        else:
            cprint("  ✓  Recurring alarm dismissed — see you next time!", "bold green")

    save_alarms(alarms)
    time.sleep(1)


# ---------------------------------------------------------------------------
# Daemon
# ---------------------------------------------------------------------------
_ring_lock = threading.Lock()
_ringing   = False   # prevents multiple simultaneous ring prompts


def daemon_loop(alarms_ref: list) -> None:
    """Background thread: check alarms every second."""
    global _ringing
    fired_this_minute: set[str] = set()

    while True:
        now = datetime.now()
        minute_key = now.strftime("%Y-%m-%d %H:%M")

        # Reset fired set at the start of each new minute
        fired_this_minute = {k for k in fired_this_minute
                              if k.startswith(minute_key.rsplit(":", 1)[0])}

        for alarm in list(alarms_ref):
            fire_key = f"{alarm.id}:{minute_key}"
            if fire_key in fired_this_minute:
                continue
            if alarm.should_ring(now):
                fired_this_minute.add(fire_key)
                with _ring_lock:
                    _ringing = True
                    notify(alarm.label)
                    ring_terminal(alarm.label)
                    post_ring_action(alarm, alarms_ref)
                    _ringing = False

        time.sleep(1)


# ---------------------------------------------------------------------------
# CLI commands
# ---------------------------------------------------------------------------
def cmd_run(_args) -> None:
    """Start the daemon — blocking, shows live clock."""
    alarms = load_alarms()

    if RICH:
        console.print(Panel(BANNER.strip(), border_style="bold cyan",
                            title="[bold white]Alarm Daemon[/bold white]"))
    else:
        print(BANNER)

    cprint(f"  Loaded {len(alarms)} alarm(s).  Watching …\n", "dim")

    t = threading.Thread(target=daemon_loop, args=(alarms,), daemon=True)
    t.start()

    try:
        if RICH:
            with Live(console=console, refresh_per_second=1) as live:
                while True:
                    if not _ringing:
                        live.update(Panel(_live_clock_panel(alarms),
                                          border_style="cyan",
                                          title="[bold cyan]Clock[/bold cyan]"))
                    time.sleep(1)
        else:
            while True:
                if not _ringing:
                    sys.stdout.write(f"\r  ⏰  {_live_clock_panel(alarms)}  ")
                    sys.stdout.flush()
                time.sleep(1)
    except KeyboardInterrupt:
        print()
        cprint("\n  Alarm daemon stopped. Goodbye! 👋\n", "bold cyan")


def cmd_add(_args) -> None:
    """Interactively add a new alarm."""
    if RICH:
        console.print(Panel("[bold cyan]Add New Alarm[/bold cyan]", border_style="cyan"))
    else:
        print(c("\n── Add New Alarm ──\n", "cyan", "bold"))

    # Label
    if RICH:
        label = Prompt.ask("  Alarm label", default="Wake up!")
    else:
        label = input("  Alarm label [Wake up!]: ").strip() or "Wake up!"

    # Time
    while True:
        if RICH:
            raw = Prompt.ask("  Time (HH:MM, 24-hour)", default="07:00")
        else:
            raw = input("  Time (HH:MM, 24-hour) [07:00]: ").strip() or "07:00"
        try:
            hour, minute = map(int, raw.split(":"))
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                break
        except ValueError:
            pass
        cprint("  [!] Invalid time. Use HH:MM format (e.g. 07:30).", "bold red")

    # Repeat
    if RICH:
        repeat_input = Prompt.ask(
            "  Repeat? [daily / weekdays / weekends / Mon,Wed,Fri / none]",
            default="none",
        )
    else:
        repeat_input = input(
            "  Repeat? [daily / weekdays / weekends / Mon,Wed,Fri / none] (none): "
        ).strip().lower() or "none"

    repeat_days = parse_repeat(repeat_input)

    alarm = Alarm(
        alarm_id=str(uuid.uuid4())[:8],
        label=label,
        hour=hour,
        minute=minute,
        repeat_days=repeat_days,
    )

    alarms = load_alarms()
    alarms.append(alarm)
    save_alarms(alarms)

    cprint(f"\n  ✅  Alarm added: [{alarm.id}] \"{alarm.label}\" at {alarm.time_str()} ({alarm.repeat_str()})\n",
           "bold green")


def parse_repeat(raw: str) -> list[int]:
    raw = raw.strip().lower()
    if raw in ("none", ""):
        return []
    if raw == "daily":
        return list(range(7))
    if raw == "weekdays":
        return [0, 1, 2, 3, 4]
    if raw == "weekends":
        return [5, 6]
    # Try comma-separated day names/abbreviations
    day_map = {}
    for i, (abbr, full) in enumerate(zip(WEEKDAYS, WEEKDAY_FULL)):
        day_map[abbr.lower()] = i
        day_map[full.lower()] = i
        day_map[str(i)] = i
    days = []
    for token in raw.replace(" ", "").split(","):
        if token in day_map:
            days.append(day_map[token])
    return sorted(set(days)) if days else []


def cmd_list(_args) -> None:
    """List all alarms."""
    alarms = load_alarms()

    if not alarms:
        cprint("\n  No alarms configured. Use `add` to create one.\n", "dim")
        return

    if RICH:
        table = Table(title="⏰  Configured Alarms", border_style="cyan",
                      show_header=True, header_style="bold cyan")
        table.add_column("ID",       style="dim",         width=10)
        table.add_column("Label",    style="bold white",  min_width=16)
        table.add_column("Time",     style="bold yellow", width=8)
        table.add_column("Repeat",   style="cyan",        min_width=14)
        table.add_column("Status",   min_width=20)

        for a in alarms:
            status = a.status_str()
            status_style = (
                "bold green" if status == "Active"
                else "dim" if status == "Disabled"
                else "bold yellow"
            )
            table.add_row(
                a.id,
                a.label,
                a.time_str(),
                a.repeat_str(),
                Text(status, style=status_style),
            )
        console.print()
        console.print(table)
        console.print()
    else:
        print(c("\n  ── Configured Alarms ──\n", "cyan", "bold"))
        print(c(f"  {'ID':<10}{'Label':<20}{'Time':<8}{'Repeat':<18}{'Status'}", "cyan"))
        print("  " + "─" * 70)
        for a in alarms:
            print(f"  {a.id:<10}{a.label:<20}{a.time_str():<8}{a.repeat_str():<18}{a.status_str()}")
        print()


def cmd_delete(_args) -> None:
    """Delete one or more alarms."""
    alarms = load_alarms()
    if not alarms:
        cprint("\n  No alarms to delete.\n", "dim")
        return

    cmd_list(None)

    if RICH:
        alarm_id = Prompt.ask("  Enter alarm ID to delete (or 'all')").strip()
    else:
        alarm_id = input("  Enter alarm ID to delete (or 'all'): ").strip()

    if alarm_id.lower() == "all":
        if RICH:
            if not Confirm.ask("  Delete ALL alarms?"):
                return
        else:
            if input("  Delete ALL alarms? [y/N]: ").lower() != "y":
                return
        save_alarms([])
        cprint("  🗑️  All alarms deleted.\n", "bold red")
        return

    before = len(alarms)
    alarms = [a for a in alarms if a.id != alarm_id]
    if len(alarms) == before:
        cprint(f"  [!] No alarm found with ID '{alarm_id}'.", "bold red")
    else:
        save_alarms(alarms)
        cprint(f"  🗑️  Alarm '{alarm_id}' deleted.\n", "bold green")


def cmd_snooze(_args) -> None:
    """Manually snooze an alarm."""
    alarms = load_alarms()
    active = [a for a in alarms if a.enabled]
    if not active:
        cprint("\n  No active alarms to snooze.\n", "dim")
        return

    cmd_list(None)

    if RICH:
        alarm_id = Prompt.ask("  Enter alarm ID to snooze").strip()
    else:
        alarm_id = input("  Enter alarm ID to snooze: ").strip()

    alarm = next((a for a in alarms if a.id == alarm_id), None)
    if not alarm:
        cprint(f"  [!] No alarm found with ID '{alarm_id}'.", "bold red")
        return

    if RICH:
        mins_str = Prompt.ask(f"  Snooze for how many minutes?", default=str(SNOOZE_MINUTES))
    else:
        mins_str = input(f"  Snooze for how many minutes? [{SNOOZE_MINUTES}]: ").strip() or str(SNOOZE_MINUTES)

    try:
        mins = int(mins_str)
    except ValueError:
        mins = SNOOZE_MINUTES

    until = datetime.now() + timedelta(minutes=mins)
    alarm.snoozed_until = until.isoformat()
    save_alarms(alarms)
    cprint(f"  💤  Alarm '{alarm.label}' snoozed until {until.strftime('%H:%M')}.\n", "bold cyan")


def cmd_clear(_args) -> None:
    """Clear / reset all alarms."""
    if RICH:
        if not Confirm.ask("  This will delete ALL alarms. Continue?"):
            return
    else:
        if input("  This will delete ALL alarms. Continue? [y/N]: ").lower() != "y":
            return
    save_alarms([])
    cprint("  🗑️  All alarms cleared.\n", "bold red")


def cmd_toggle(_args) -> None:
    """Enable or disable an alarm without deleting it."""
    alarms = load_alarms()
    if not alarms:
        cprint("\n  No alarms configured.\n", "dim")
        return

    cmd_list(None)

    if RICH:
        alarm_id = Prompt.ask("  Enter alarm ID to toggle").strip()
    else:
        alarm_id = input("  Enter alarm ID to toggle: ").strip()

    alarm = next((a for a in alarms if a.id == alarm_id), None)
    if not alarm:
        cprint(f"  [!] No alarm found with ID '{alarm_id}'.", "bold red")
        return

    alarm.enabled = not alarm.enabled
    save_alarms(alarms)
    state = "enabled" if alarm.enabled else "disabled"
    cprint(f"  ✓  Alarm '{alarm.label}' is now {state}.\n", "bold green")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main() -> None:
    if RICH:
        console.print(Panel(BANNER.strip(), border_style="bold magenta",
                            title="[bold white]Python CLI Alarm Clock[/bold white]"))
    else:
        print(BANNER)

    parser = argparse.ArgumentParser(
        prog="alarm_clock",
        description="A feature-rich CLI alarm clock.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Commands:\n"
            "  add      Add a new alarm interactively\n"
            "  list     Show all configured alarms\n"
            "  delete   Delete an alarm by ID\n"
            "  toggle   Enable / disable an alarm\n"
            "  snooze   Manually snooze an alarm\n"
            "  clear    Delete all alarms\n"
            "  run      Start the alarm daemon (blocking)\n"
        ),
    )
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("add",    help="Add a new alarm")
    sub.add_parser("list",   help="List all alarms")
    sub.add_parser("delete", help="Delete an alarm")
    sub.add_parser("toggle", help="Enable/disable an alarm")
    sub.add_parser("snooze", help="Snooze an alarm")
    sub.add_parser("clear",  help="Clear all alarms")
    sub.add_parser("run",    help="Start the alarm daemon")

    args = parser.parse_args()

    dispatch = {
        "add":    cmd_add,
        "list":   cmd_list,
        "delete": cmd_delete,
        "toggle": cmd_toggle,
        "snooze": cmd_snooze,
        "clear":  cmd_clear,
        "run":    cmd_run,
    }

    if args.command in dispatch:
        dispatch[args.command](args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
