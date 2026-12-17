"""Windows notifications (toasts), plus the small PowerShell runner shared with scheduler.py.

No third-party package is needed: Windows PowerShell 5.1 shows the toast through
WinRT with the AUMID of Windows PowerShell itself, so no app registration.

Safety: the PowerShell scripts are constants passed with ``-EncodedCommand``.
Their input is never interpolated into code: it travels as base64-encoded JSON
in an environment variable. The result comes back as ONE base64-encoded JSON
line on stdout, so neither quoting nor the console code page can break it.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable
from urllib.parse import urlsplit
from xml.sax.saxutils import escape, quoteattr

from . import config

log = logging.getLogger(__name__)

# AUMID of the "Windows PowerShell" Start menu entry ({1AC14E77-…} = System32 known folder).
POWERSHELL_AUMID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
DISABLE_ENV = "INSTATRACKER_NO_NOTIFY"     # "1" disables every notification (tests, automated checks)
DATA_ENV = "INSTATRACKER_PS_DATA"          # input of the PowerShell scripts (base64 JSON)
RESULT_MARKER = "INSTATRACKER-RESULT:"     # prefix of the result line printed by the scripts
NOTIFY_TIMEOUT = 15.0
TOAST_TAG = "instatracker"                 # same tag + group: a new toast replaces the previous one
CREATE_NO_WINDOW = 0x08000000              # Win32 process creation flag: no console window at all

TITLE_MAX = 100
LINE_MAX = 200
BODY_MAX = 400
MAX_LINES = 10
URL_MAX = 2000

_CONTROL_CHARS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\ufffe\uffff]")
_RESULT_RE = re.compile(re.escape(RESULT_MARKER) + r"([A-Za-z0-9+/=]+)")


class PowerShellError(Exception):
    """PowerShell could not run, timed out or printed no readable result (technical message)."""


# --------------------------------------------------------------------------- #
# PowerShell runner (also used by scheduler.py)
# --------------------------------------------------------------------------- #
# Common start of every script: strict errors, no progress records on stderr,
# result writer and input reader. ASCII only, so the file encoding never matters.
PS_PRELUDE = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

function Write-Result([hashtable]$Result) {
    $json = ConvertTo-Json -InputObject $Result -Compress -Depth 4
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($json)
    [Console]::Out.WriteLine('INSTATRACKER-RESULT:' + [System.Convert]::ToBase64String($bytes))
    [Console]::Out.Flush()
}

function Read-Data {
    $bytes = [System.Convert]::FromBase64String([string]$env:INSTATRACKER_PS_DATA)
    return ([System.Text.Encoding]::UTF8.GetString($bytes) | ConvertFrom-Json)
}
"""

TOAST_SCRIPT = PS_PRELUDE + r"""
try {
    $data = Read-Data
    $null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
    $null = [Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType = WindowsRuntime]
    $null = [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
    $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
    $xml.LoadXml([string]$data.xml)
    $toast = New-Object Windows.UI.Notifications.ToastNotification $xml
    $toast.Tag = [string]$data.tag
    $toast.Group = [string]$data.group
    $notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier([string]$data.app_id)
    $setting = ''
    try { $setting = [string]$notifier.Setting } catch { $setting = '' }
    $notifier.Show($toast)
    Write-Result @{ ok = $true; setting = $setting }
    exit 0
}
catch {
    Write-Result @{ ok = $false; error = [string]$_.Exception.Message }
    exit 1
}
"""


def is_windows() -> bool:
    return sys.platform == "win32"


def powershell_exe() -> str | None:
    """Absolute path of Windows PowerShell 5.1 (WinRT and ScheduledTasks need it, not pwsh).

    Never resolved through PATH or the current directory.
    """
    root = os.environ.get("SystemRoot") or os.environ.get("windir") or r"C:\Windows"
    candidate = Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(candidate) if candidate.is_file() else None


def encode_command(script: str) -> str:
    """Value for ``powershell -EncodedCommand``: base64 of the UTF-16LE script."""
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def encode_data(data: dict) -> str:
    return base64.b64encode(json.dumps(data, ensure_ascii=False).encode("utf-8")).decode("ascii")


def parse_result(output: bytes | str | None) -> dict | None:
    """Decode the last result line printed by a script; None if there is none or it is invalid."""
    if isinstance(output, bytes):
        text = output.decode("latin-1")
    else:
        text = output or ""
    matches = _RESULT_RE.findall(text)
    if not matches:
        return None
    try:
        value = json.loads(base64.b64decode(matches[-1], validate=True).decode("utf-8"))
    except ValueError:      # binascii.Error, UnicodeDecodeError and JSONDecodeError included
        return None
    return value if isinstance(value, dict) else None


def _decode_console(data: bytes) -> str:
    """PowerShell writes stderr in the OEM code page (cp850 on French Windows) unless it is UTF-8."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    for encoding in ("oem", "cp850"):   # the "oem" codec only exists on Windows
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("latin-1")


def summarize_output(output: bytes | str | None, limit: int = 300) -> str:
    """Short readable excerpt of PowerShell's stderr for logs (CLIXML wrapping removed)."""
    text = _decode_console(output) if isinstance(output, bytes) else (output or "")
    if "#< CLIXML" in text:
        text = text.replace("_x000D__x000A_", " ").replace("#< CLIXML", "")
        text = re.sub(r"<[^>]+>", " ", text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def run_powershell(script: str, data: dict, *, timeout: float) -> dict:
    """Run a constant script with Windows PowerShell 5.1 (hidden) and return its result dict.

    ``data`` is exposed to the script as ``Read-Data``. Raises PowerShellError when
    PowerShell is missing, fails to start, times out or prints no valid result line.
    The returned dict usually has ``ok`` (bool) and, on failure, ``error``.
    """
    exe = powershell_exe()
    if exe is None:
        raise PowerShellError("Windows PowerShell (powershell.exe) not found")
    env = dict(os.environ)
    env[DATA_ENV] = encode_data(data)
    command = [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encode_command(script)]
    try:
        proc = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            env=env,
            creationflags=CREATE_NO_WINDOW if is_windows() else 0,
        )
    except subprocess.TimeoutExpired as exc:
        raise PowerShellError(f"PowerShell did not answer within {timeout:g} s") from exc
    except OSError as exc:
        raise PowerShellError(f"cannot start PowerShell: {exc}") from exc
    result = parse_result(proc.stdout)
    if result is None:
        raise PowerShellError(
            f"no result from PowerShell (exit code {proc.returncode}): {summarize_output(proc.stderr)}"
        )
    return result


# --------------------------------------------------------------------------- #
# Toast content
# --------------------------------------------------------------------------- #
def _clean(value: object, limit: int) -> str:
    """One line of plain text: control chars removed, line breaks flattened, length capped."""
    text = _CONTROL_CHARS.sub("", "" if value is None else str(value))
    text = re.sub(r"[\t\r\n]+", " ", text).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _body_texts(lines: Iterable[str] | str | None) -> list[str]:
    """At most 2 body texts: a toast shows 3 <text> elements (title + 2), extra lines are merged."""
    if lines is None:
        return []
    if isinstance(lines, str):
        lines = [lines]
    cleaned = [t for t in (_clean(line, LINE_MAX) for line in list(lines)[:MAX_LINES]) if t]
    if len(cleaned) <= 2:
        return cleaned
    return [cleaned[0], _clean(" · ".join(cleaned[1:]), BODY_MAX)]


def safe_launch_url(url: str | None) -> str | None:
    """Only plain http(s) URLs may be opened by a click on the toast."""
    if not url:
        return None
    url = str(url).strip()
    if len(url) > URL_MAX or _CONTROL_CHARS.search(url) or any(ch.isspace() for ch in url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return None
    return url


def build_toast_xml(title: str, lines: Iterable[str] | str | None = (), url: str | None = None) -> str:
    """ToastGeneric XML: bold title + up to 2 text lines; a click opens ``url`` in the browser."""
    texts = [_clean(title, TITLE_MAX) or config.APP_NAME, *_body_texts(lines)]
    body = "".join(f"<text>{escape(text)}</text>" for text in texts)
    launch = safe_launch_url(url)
    attrs = f' activationType="protocol" launch={quoteattr(launch)}' if launch else ""
    return f'<toast{attrs}><visual><binding template="ToastGeneric">{body}</binding></visual></toast>'


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
_SETTING_MESSAGES = {
    "DisabledForApplication": ("Les notifications de « Windows PowerShell » sont désactivées : active-les dans "
                               "Paramètres Windows > Système > Notifications."),
    "DisabledForUser": ("Les notifications Windows sont désactivées : active-les dans "
                        "Paramètres Windows > Système > Notifications."),
    "DisabledByGroupPolicy": "Les notifications sont bloquées par une stratégie de sécurité de ce PC.",
    "DisabledByManifest": "Windows refuse les notifications de PowerShell sur ce PC.",
}


def notifications_disabled() -> bool:
    return os.environ.get(DISABLE_ENV, "").strip().lower() in {"1", "true", "yes", "on", "oui"}


def _show(title: str, lines: Iterable[str] | str | None, url: str | None) -> tuple[bool, str | None]:
    """Show a toast. Returns (shown, French reason when not shown)."""
    if notifications_disabled():
        return False, f"Les notifications sont désactivées (variable {DISABLE_ENV})."
    if not is_windows():
        return False, "Les notifications ne sont disponibles que sous Windows."
    data = {
        "xml": build_toast_xml(title, lines, url),
        "app_id": POWERSHELL_AUMID,
        "tag": TOAST_TAG,
        "group": TOAST_TAG,
    }
    try:
        result = run_powershell(TOAST_SCRIPT, data, timeout=NOTIFY_TIMEOUT)
    except PowerShellError as exc:
        log.warning("Windows notification not shown: %s", exc)
        return False, "Impossible d'afficher la notification : Windows PowerShell n'a pas répondu."
    if not result.get("ok"):
        log.warning("Windows notification not shown: %s", summarize_output(str(result.get("error") or "")))
        return False, "Impossible d'afficher la notification Windows."
    setting = str(result.get("setting") or "")
    if setting and setting != "Enabled":
        log.info("Windows notifications are disabled for PowerShell (%s)", setting)
        return False, _SETTING_MESSAGES.get(setting, "Les notifications Windows sont désactivées pour PowerShell.")
    return True, None


def notify(title: str, lines: list[str], url: str | None = None) -> bool:
    """Show a Windows toast: ``title`` in bold, then ``lines``; a click opens ``url``.

    Never raises. Returns False on failure, on non-Windows systems, when Windows
    notifications are turned off, or when the env var INSTATRACKER_NO_NOTIFY=1.
    """
    try:
        shown, _reason = _show(title, lines, url)
        return shown
    except Exception:  # a notification must never break a scan
        log.exception("Unexpected error while showing a Windows notification")
        return False


def send_test_notification() -> dict:
    """For POST /api/schedule/test-notification: {"ok": bool, "message": French reason or None}."""
    try:
        shown, reason = _show(
            config.APP_NAME,
            ["Notification de test : tout fonctionne ✅",
             "C'est ici que s'affichera le résumé de chaque scan automatique."],
            config.base_url() + "/#/parametres",
        )
    except Exception:
        log.exception("Unexpected error while showing the test notification")
        shown, reason = False, "Impossible d'afficher la notification Windows."
    return {"ok": shown, "message": reason}
