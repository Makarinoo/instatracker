"""Daily automatic scan through the Windows Task Scheduler (docs/SPEC.md §8).

The task belongs to the current user, needs no admin rights and only runs while
the user is logged on: every day at ``schedule_time`` (+ a random delay) it
starts ``.venv\\Scripts\\pythonw.exe -m instatracker.scheduled_run`` (no window).

Everything goes through the PowerShell ScheduledTasks cmdlets (``schtasks``
output is localized). The script is a constant run by notify.run_powershell:
the task parameters travel as JSON data, the status comes back as JSON, and
dates are formatted with .ToString('o') so the French locale can't break parsing.
Demo mode never touches the real Task Scheduler.
"""
from __future__ import annotations

import logging
import os
import re
import sys
import threading
from datetime import datetime
from pathlib import Path

from . import config, notify, util
from .errors import InstaTrackerError, UserError

log = logging.getLogger(__name__)

TASK_NAME = "InstaTracker - scan automatique"
TASK_PATH = "\\"                                   # root folder of the Task Scheduler library
TASK_ARGUMENTS = "-m instatracker.scheduled_run"
TASK_DESCRIPTION = ("Scan automatique quotidien d'InstaTracker (lecture seule : rien n'est modifié sur "
                    "Instagram). Pour l'arrêter : InstaTracker > Paramètres > Scan automatique.")
EXECUTION_TIME_LIMIT_MINUTES = 120
MAX_RANDOM_MINUTES = 720
SCHEDULER_TIMEOUT = 60.0                            # PowerShell + ScheduledTasks module load can be slow
NEVER_RAN = 267011                                  # SCHED_S_TASK_HAS_NOT_RUN (0x41303)

# One Task Scheduler operation at a time: quick on/off toggles in the UI must apply in order.
_lock = threading.Lock()

STATE_LABELS = {
    "Ready": "Prête",
    "Running": "En cours",
    "Queued": "En attente",
    "Disabled": "Désactivée",
    "Unknown": "Inconnue",
}

LAST_RESULT_LABELS = {
    0: "Terminé sans erreur",
    1: r"Terminé avec une erreur (détails dans data\logs\scheduled.log)",
    267009: "En cours d'exécution",                                       # 0x41301
    267010: "La tâche est désactivée",                                    # 0x41302
    267014: "Arrêté manuellement",                                        # 0x41306
    0x8004131F: "Ignoré : une exécution était déjà en cours",
    0x80070002: "Programme introuvable : le dossier d'InstaTracker a peut-être été déplacé",
    0x80070003: "Dossier introuvable : le dossier d'InstaTracker a peut-être été déplacé",
    0x800710E0: "Refusé par Windows (ta session Windows n'était peut-être pas ouverte)",
    0xC000013A: "Interrompu (fermeture de session ou arrêt du PC)",
}

SCHEDULER_SCRIPT = notify.PS_PRELUDE + r"""
function Format-Date($Value) {
    if ($null -eq $Value) { return $null }
    $date = [datetime]$Value
    if ($date.Year -lt 2000) { return $null }
    return $date.ToUniversalTime().ToString('o', [System.Globalization.CultureInfo]::InvariantCulture)
}

function Get-TaskStatus([string]$Name, [string]$Path) {
    $task = @(Get-ScheduledTask -TaskName $Name -TaskPath $Path -ErrorAction SilentlyContinue)[0]
    if ($null -eq $task) { return @{ ok = $true; exists = $false } }
    $info = Get-ScheduledTaskInfo -InputObject $task
    $action = @($task.Actions)[0]
    $trigger = @($task.Triggers)[0]
    return @{
        ok = $true
        exists = $true
        state = [string]$task.State
        next_run = (Format-Date $info.NextRunTime)
        last_run = (Format-Date $info.LastRunTime)
        last_result = $info.LastTaskResult
        execute = [string]$action.Execute
        arguments = [string]$action.Arguments
        working_directory = [string]$action.WorkingDirectory
        start_boundary = [string]$trigger.StartBoundary
        random_delay = [string]$trigger.RandomDelay
    }
}

function Register-InstaTrackerTask($Data, [string]$Name, [string]$Path) {
    $now = Get-Date
    $at = $now.Date.AddHours([int]$Data.hour).AddMinutes([int]$Data.minute)
    # Next occurrence only: a start time in the past could count as a missed run.
    if ($at -le $now.AddMinutes(1)) { $at = $at.AddDays(1) }
    $triggerArgs = @{ Daily = $true; At = $at }
    if ([int]$Data.random_minutes -gt 0) {
        $triggerArgs['RandomDelay'] = New-TimeSpan -Minutes ([int]$Data.random_minutes)
    }
    $trigger = New-ScheduledTaskTrigger @triggerArgs
    # Local wall-clock time without UTC offset: the scan keeps its hour across DST changes.
    $trigger.StartBoundary = $at.ToString("yyyy-MM-dd'T'HH:mm:ss", [System.Globalization.CultureInfo]::InvariantCulture)
    $action = New-ScheduledTaskAction -Execute ([string]$Data.execute) -Argument ([string]$Data.arguments) -WorkingDirectory ([string]$Data.working_directory)
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes ([int]$Data.time_limit_minutes)) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    $userId = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited
    $null = Register-ScheduledTask -TaskName $Name -TaskPath $Path -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Description ([string]$Data.description) -Force
}

try {
    $data = Read-Data
    $name = [string]$data.name
    $path = [string]$data.path
    $op = [string]$data.op
    if ($op -eq 'register') {
        Register-InstaTrackerTask $data $name $path
    }
    elseif ($op -eq 'remove') {
        $existing = @(Get-ScheduledTask -TaskName $name -TaskPath $path -ErrorAction SilentlyContinue)
        if ($existing.Count -gt 0) {
            Unregister-ScheduledTask -TaskName $name -TaskPath $path -Confirm:$false
        }
    }
    elseif ($op -ne 'status') {
        throw ('Unknown operation: ' + $op)
    }
    Write-Result (Get-TaskStatus $name $path)
    exit 0
}
catch {
    Write-Result @{ ok = $false; error = [string]$_.Exception.Message; error_id = [string]$_.FullyQualifiedErrorId }
    exit 1
}
"""


class SchedulerError(InstaTrackerError):
    """The Windows Task Scheduler refused an operation (message is French, shown to the user)."""

    kind = "scheduler"
    http_status = 500
    default_message = "Impossible de configurer le scan automatique dans le Planificateur de tâches Windows."


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def is_supported() -> bool:
    """Windows with Windows PowerShell 5.1 (always present on Windows 10/11)."""
    return notify.is_windows() and notify.powershell_exe() is not None


def pythonw_path() -> Path:
    """Interpreter started by the task: the project's venv pythonw.exe (no console window)."""
    candidates = (
        config.ROOT_DIR / ".venv" / "Scripts" / "pythonw.exe",
        Path(sys.executable).with_name("pythonw.exe"),
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    log.warning("pythonw.exe not found: the automatic scan will use %s (a console window may appear)",
                sys.executable)
    return Path(sys.executable)


def task_action() -> dict:
    """Program, arguments and working directory of the task.

    The program path is quoted (it may contain spaces); the working directory
    must NOT be ("Start in" does not support quotes).
    """
    return {
        "execute": f'"{pythonw_path()}"',
        "arguments": TASK_ARGUMENTS,
        "working_directory": str(config.ROOT_DIR),
    }


def parse_time(value: object) -> tuple[int, int]:
    """'19:00' -> (19, 0). Raises UserError for anything else."""
    match = re.fullmatch(r"\s*(\d{1,2})\s*[:hH]\s*(\d{2})\s*", str(value or ""))
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
        if hour <= 23 and minute <= 59:
            return hour, minute
    raise UserError("Heure du scan automatique invalide : utilise le format HH:MM (par exemple 19:00).")


def random_minutes(value: object) -> int:
    try:
        minutes = int(value or 0)
    except (TypeError, ValueError):
        raise UserError("Le délai aléatoire du scan automatique doit être un nombre de minutes.") from None
    return max(0, min(MAX_RANDOM_MINUTES, minutes))


def parse_duration_minutes(value: object) -> int | None:
    """ISO-8601 duration of the trigger's random delay ('PT1H30M') -> 90; '' -> 0; invalid -> None."""
    text = str(value or "").strip()
    if not text:
        return 0
    match = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", text)
    if not match:
        return None
    days, hours, minutes, seconds = (int(g or 0) for g in match.groups())
    return days * 1440 + hours * 60 + minutes + seconds // 60


def _iso_or_none(value: object) -> str | None:
    """Round-trip date from PowerShell -> canonical UTC ISO; the 1999 'never' sentinel -> None."""
    if not value:
        return None
    try:
        dt = util.parse_iso(str(value))
    except ValueError:
        return None
    return None if dt.year < 2000 else util.to_iso(dt)


def _time_of(start_boundary: object) -> str | None:
    """Local 'HH:MM' of the trigger start boundary ('2026-11-10T19:00:00')."""
    text = str(start_boundary or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:         # task created elsewhere with a UTC-synchronized trigger
        dt = dt.astimezone()
    return f"{dt.hour:02d}:{dt.minute:02d}"


def _same_path(a: object, b: object) -> bool:
    def norm(p: object) -> str:
        return os.path.normcase(os.path.normpath(str(p or "").strip().strip('"')))
    return norm(a) == norm(b)


def last_result_label(code: int | None) -> str | None:
    if code is None:
        return None
    code &= 0xFFFFFFFF
    return LAST_RESULT_LABELS.get(code, f"Code {code} (0x{code:08X})")


def _empty_status(**extra) -> dict:
    status = {
        "exists": False, "state": None, "next_run": None, "last_run": None, "last_result": None,
        "state_label": None, "last_result_label": None, "time": None, "random_minutes": None,
        "up_to_date": None, "demo": False,
    }
    status.update(extra)
    return status


def _demo_status() -> dict:
    return _empty_status(demo=True)


def normalize_status(raw: dict) -> dict:
    """PowerShell status -> TaskStatus JSON.

    {"exists", "state", "next_run", "last_run", "last_result"} (spec §8), plus
    "state_label" / "last_result_label" (French), "time" ('HH:MM'), "random_minutes",
    "up_to_date" (the task starts THIS InstaTracker folder) and "demo".
    """
    if not raw.get("exists"):
        return _empty_status()
    try:
        last_result: int | None = int(raw.get("last_result"))
    except (TypeError, ValueError):
        last_result = None
    last_run = _iso_or_none(raw.get("last_run"))
    if last_result == NEVER_RAN or last_run is None:
        last_result, last_run = None, None
    state = str(raw.get("state") or "") or None
    expected = task_action()
    up_to_date = (_same_path(raw.get("execute"), expected["execute"])
                  and _same_path(raw.get("working_directory"), expected["working_directory"])
                  and str(raw.get("arguments") or "").strip() == expected["arguments"])
    return {
        "exists": True,
        "state": state,
        "next_run": _iso_or_none(raw.get("next_run")),
        "last_run": last_run,
        "last_result": last_result,
        "state_label": STATE_LABELS.get(state or "", state),
        "last_result_label": last_result_label(last_result),
        "time": _time_of(raw.get("start_boundary")),
        "random_minutes": parse_duration_minutes(raw.get("random_delay")),
        "up_to_date": up_to_date,
        "demo": False,
    }


_FAILURE_MESSAGES = {
    "register": "Impossible de créer la tâche planifiée Windows du scan automatique",
    "remove": "Impossible de supprimer la tâche planifiée Windows du scan automatique",
    "status": "Impossible de lire l'état de la tâche planifiée Windows",
}


def _call(op: str, **params) -> dict:
    """Run one scheduler operation; returns the raw status of the task after it."""
    data = {"op": op, "name": TASK_NAME, "path": TASK_PATH, **params}
    try:
        with _lock:
            result = notify.run_powershell(SCHEDULER_SCRIPT, data, timeout=SCHEDULER_TIMEOUT)
    except notify.PowerShellError as exc:
        raise SchedulerError(f"{_FAILURE_MESSAGES[op]} : Windows PowerShell n'a pas répondu.",
                             detail=str(exc)) from exc
    if not result.get("ok"):
        reason = " ".join(str(result.get("error") or "").split())
        if len(reason) > 200:
            reason = reason[:199] + "…"
        message = f"{_FAILURE_MESSAGES[op]} : {reason}" if reason else f"{_FAILURE_MESSAGES[op]}."
        if op == "remove":
            message += f" Tu peux la supprimer à la main dans le Planificateur de tâches (« {TASK_NAME} »)."
        raise SchedulerError(message, detail=f"{op}: {result.get('error_id') or ''} {reason}".strip())
    return result


# --------------------------------------------------------------------------- #
# Public API (docs/SPEC.md §8, §9.6)
# --------------------------------------------------------------------------- #
def task_status() -> dict | None:
    """Status of the Windows task. None when unsupported or when it can't be read (logged).

    Demo mode never reads the real task: {"exists": false, "demo": true, ...}.
    """
    if not is_supported():
        return None
    if config.is_demo():
        return _demo_status()
    try:
        return normalize_status(_call("status"))
    except SchedulerError as exc:
        log.warning("Scheduled task status unavailable: %s", exc.detail or exc.message)
        return None


def apply_schedule(settings: dict) -> dict | None:
    """Register/replace the daily task when settings["schedule_enabled"], else remove it.

    Returns the task status (like task_status()), None when unsupported, the demo
    status in demo mode (the real Task Scheduler is never touched). Raises
    UserError for an invalid time and SchedulerError when Windows refuses.
    """
    if not is_supported():
        return None
    if config.is_demo():
        return _demo_status()
    if settings.get("schedule_enabled"):
        hour, minute = parse_time(settings.get("schedule_time", config.DEFAULT_SETTINGS["schedule_time"]))
        raw = _call(
            "register",
            hour=hour,
            minute=minute,
            random_minutes=random_minutes(settings.get("schedule_random_minutes", 0)),
            time_limit_minutes=EXECUTION_TIME_LIMIT_MINUTES,
            description=TASK_DESCRIPTION,
            **task_action(),
        )
        log.info("Automatic scan scheduled daily at %02d:%02d", hour, minute)
    else:
        raw = _call("remove")
        log.info("Automatic scan disabled (scheduled task removed if it existed)")
    return normalize_status(raw)


def remove_task() -> None:
    """Delete the Windows task if it exists (no-op when unsupported or in demo mode)."""
    if not is_supported() or config.is_demo():
        return
    _call("remove")


def sync_schedule(settings: dict) -> dict | None:
    """Best-effort repair for server start-up; never raises.

    When the automatic scan is enabled but the task is missing or outdated (the
    InstaTracker folder was moved, or time / random delay differ from the
    settings), register it again. Does nothing (returns None) when the scan is
    disabled, in demo mode or when unsupported.
    """
    try:
        if not settings.get("schedule_enabled") or config.is_demo() or not is_supported():
            return None
        status = task_status()
        if status is not None and status["exists"] and status["up_to_date"]:
            hour, minute = parse_time(settings.get("schedule_time"))
            same_time = status["time"] == f"{hour:02d}:{minute:02d}"
            same_delay = status["random_minutes"] == random_minutes(settings.get("schedule_random_minutes", 0))
            if same_time and same_delay:
                return status
        log.info("Scheduled task missing or outdated: registering it again")
        return apply_schedule(settings)
    except Exception as exc:  # start-up must never fail because of the Task Scheduler
        log.warning("Could not synchronize the scheduled task: %s", getattr(exc, "detail", None) or exc)
        return None
