"""Read-only, bounded discovery from official Homebrew and WinGet sources."""

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from threading import Event, Thread
from unicodedata import category

from luma.maintenance import MaintenanceError
from luma.maintenance.scope import Cancel, check_cancel

_LIMIT = 4 * 1024 * 1024
_TAPS = {"homebrew/core", "homebrew/cask"}
_WINGET_URL = "https://cdn.winget.microsoft.com/cache"
_WINGET_TYPE = "Microsoft.PreIndexed.Package"
_WINGET_DISCOVERY = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$module = Get-Module -ListAvailable -Name 'Microsoft.WinGet.Client' |
    Where-Object { $_.Path.StartsWith($env:LUMA_MODULE_ROOT, [StringComparison]::OrdinalIgnoreCase) } |
    Sort-Object Version -Descending | Select-Object -First 1
if (-not $module) { exit 3 }
$dll = Join-Path $module.ModuleBase 'net48\Microsoft.WinGet.Client.Cmdlets.dll'
if (-not (Test-Path -LiteralPath $dll -PathType Leaf)) { exit 3 }
$signature = Get-AuthenticodeSignature -LiteralPath $dll
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch '(^|,\s*)O=Microsoft Corporation(,|$)') {
    exit 4
}
$manifestSignature = Get-AuthenticodeSignature -LiteralPath $module.Path
if ($manifestSignature.Status -ne 'Valid' -or $manifestSignature.SignerCertificate.Subject -notmatch '(^|,\s*)O=Microsoft Corporation(,|$)') {
    exit 4
}
Import-Module -Name $module.Path -ErrorAction Stop
$source = @(Get-WinGetSource -Name 'winget')
if ($source.Count -ne 1 -or $source[0].Argument -cne 'https://cdn.winget.microsoft.com/cache' -or
        $source[0].Type -cne 'Microsoft.PreIndexed.Package') { exit 5 }
$packages = @(Get-WinGetPackage -Source 'winget' |
    Select-Object Name,Id,Source,InstalledVersion,IsUpdateAvailable)
$result = @{ argument = $source[0].Argument; type = $source[0].Type; packages = $packages }
ConvertTo-Json -InputObject $result -Depth 4 -Compress
"""


@dataclass(frozen=True, slots=True)
class Package:
    name: str
    installed: str
    available: str
    source: str
    status: str


@dataclass(frozen=True, slots=True)
class UpdateReport:
    provider: str
    packages: tuple[Package, ...]
    unsupported: int


def _run(argv: list[str], env: dict[str, str], cancelled: Cancel) -> str:
    check_cancel(cancelled)
    platform = sys.platform
    process = subprocess.Popen(
        argv, env=env, cwd=Path.home(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, bufsize=0, start_new_session=platform != "win32",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if platform == "win32" else 0,
    )
    assert process.stdout is not None
    stream = process.stdout
    finished = Event()
    exceeded = Event()
    data = bytearray()

    def collect() -> None:
        try:
            with stream:
                while chunk := stream.read(65536):
                    if len(data) + len(chunk) > _LIMIT:
                        exceeded.set()
                        return
                    data.extend(chunk)
        finally:
            finished.set()

    Thread(target=collect, daemon=True, name="Luma maintenance provider").start()
    deadline = time.monotonic() + 18
    try:
        while not (reader_done := finished.wait(0.05)) or process.poll() is None:
            check_cancel(cancelled)
            if exceeded.is_set() or time.monotonic() >= deadline:
                raise MaintenanceError("The update source exceeded its response or time limit.")
            if reader_done:
                time.sleep(0.05)
        if exceeded.is_set():
            raise MaintenanceError("The update source exceeded its response limit.")
        check_cancel(cancelled)
        if process.returncode:
            raise MaintenanceError("The update source could not be verified or queried. No update result is available.")
        return data.decode("utf-8-sig")
    finally:
        if process.poll() is None:
            try:
                if platform == "win32":
                    process.kill()
                else:
                    import_module("os").killpg(process.pid, import_module("signal").SIGKILL)
            except ProcessLookupError:
                pass
        process.wait(timeout=2)
        finished.wait(0.2)


def _object(text: str) -> dict:
    value = json.loads(text)
    if not isinstance(value, dict):
        raise MaintenanceError("The provider returned an unsupported inventory format.")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or any(category(letter) in {"Cc", "Cf", "Cs"} for letter in value):
        return ""
    return " ".join(value.split())[:120]


def homebrew_report(inventory: dict, outdated: dict) -> UpdateReport:
    packages: list[Package] = []
    unsupported = 0
    for kind, official in (("formulae", "homebrew/core"), ("casks", "homebrew/cask")):
        rows, offered = inventory.get(kind), outdated.get(kind)
        if not isinstance(rows, list) or not isinstance(offered, list) or any(
            not isinstance(row, dict) for row in rows + offered
        ):
            raise MaintenanceError("Homebrew returned an unsupported inventory format.")
        candidates = {}
        for row in offered:
            name = _text(row.get("name"))
            if not name or name in candidates:
                raise MaintenanceError("Homebrew did not identify updates unambiguously.")
            candidates[name] = row
        observed = set()
        for entry in rows:
            kind_name = "name" if kind == "formulae" else "token"
            name = _text(entry.get(kind_name))
            tap = _text(entry.get("tap"))
            installed = entry.get("installed")
            if isinstance(installed, list):
                installed = ", ".join(_text(item.get("version")) for item in installed if isinstance(item, dict))
            version = _text(installed)
            if tap != official or not name or name in observed or not version:
                unsupported += 1
                continue
            observed.add(name)
            update = candidates.get(name)
            if kind == "casks" and (entry.get("auto_updates") or entry.get("version") == "latest" or version == "latest"):
                packages.append(Package(name, version, "", official, "Self-updating or unversioned · check the app"))
            elif update is not None:
                available = _text(update.get("current_version"))
                if not available or available.casefold() in {"latest", "head", "latest head"}:
                    unsupported += 1
                    continue
                status = "Update reported · pinned" if update.get("pinned") else "Update available"
                packages.append(Package(name, version, available, official, status))
            else:
                packages.append(Package(name, version, "", official, "No update reported"))
        unsupported += len(candidates.keys() - observed)
    return UpdateReport("Homebrew", tuple(packages), unsupported)


def winget_report(response: dict) -> UpdateReport:
    if response.get("argument") != _WINGET_URL or response.get("type") != _WINGET_TYPE:
        raise MaintenanceError("The WinGet source does not match Microsoft's default catalog.")
    packages = response.get("packages")
    if not isinstance(packages, list) or not all(isinstance(item, dict) for item in packages):
        raise MaintenanceError("WinGet returned an unsupported inventory format.")
    duplicate = set()
    seen = set()
    for row in packages:
        identity = _text(row.get("Id")).casefold()
        if identity in seen:
            duplicate.add(identity)
        seen.add(identity)
    results = []
    unsupported = 0
    for row in packages:
        identity = _text(row.get("Id"))
        version = _text(row.get("InstalledVersion"))
        available = row.get("IsUpdateAvailable")
        if (not identity or identity.casefold() in duplicate or not version
                or version.casefold() in {"unknown", "n/a"} or row.get("Source") != "winget"
                or type(available) is not bool):
            unsupported += 1
            continue
        name = _text(row.get("Name")) or identity
        status = "Update available" if available else "No update reported"
        results.append(Package(name, version, "", f"winget · {identity}", status))
    return UpdateReport("Microsoft WinGet", tuple(results), unsupported)


def check_updates(cancelled: Cancel) -> UpdateReport:
    platform = sys.platform
    try:
        if platform == "darwin":
            brew = next((path for path in (Path("/opt/homebrew/bin/brew"), Path("/usr/local/bin/brew"))
                         if path.is_file()), None)
            if brew is None:
                raise MaintenanceError("Homebrew is unavailable in a standard install location.")
            prefix = brew.parent.parent
            if not brew.resolve(strict=True).is_relative_to(prefix):
                raise MaintenanceError("The Homebrew executable could not be verified.")
            env = {name: os.environ[name] for name in ("HOME", "USER", "LOGNAME", "TMPDIR") if name in os.environ}
            env.update(PATH="/usr/bin:/bin:/usr/sbin:/sbin", LANG="en_US.UTF-8",
                       HOMEBREW_NO_AUTO_UPDATE="1", HOMEBREW_NO_ANALYTICS="1")
            taps = _run([str(brew), "tap"], env, cancelled)
            if set(taps.splitlines()) - _TAPS:
                raise MaintenanceError("Third-party Homebrew taps are present. Use Homebrew directly to check this installation.")
            inventory = _object(_run([str(brew), "info", "--json=v2", "--installed"], env, cancelled))
            outdated = _object(_run([str(brew), "outdated", "--json=v2"], env, cancelled))
            return homebrew_report(inventory, outdated)
        if platform == "win32":
            root = os.environ.get("SystemRoot", "")
            program_files = os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles", "")
            command = Path(root) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            modules = Path(program_files) / "WindowsPowerShell/Modules"
            if not root or not program_files or not command.is_absolute() or not command.is_file() or not modules.is_dir():
                raise MaintenanceError("Microsoft WinGet's structured provider is unavailable.")
            env = dict(os.environ)
            env.update(
                PSModulePath=os.pathsep.join((str(modules), str(command.parent / "Modules"))),
                LUMA_MODULE_ROOT=str(modules) + os.sep,
            )
            response = _run([str(command), "-NoProfile", "-NonInteractive", "-Command", _WINGET_DISCOVERY], env, cancelled)
            return winget_report(_object(response))
    except InterruptedError:
        raise
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise MaintenanceError("The installed package source did not return a usable update result.") from error
    raise MaintenanceError("Update discovery is unavailable on this platform.")
