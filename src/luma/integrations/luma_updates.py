"""Discover official Luma releases and stage verified guided updates."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import httpx

from luma.version import CHANNEL, RELEASE_VERSION

REPOSITORY = "niclasrz/Luma-Assistant"
RELEASES = f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=20"
RELEASE_PAGE = f"https://github.com/{REPOSITORY}/releases/tag/"
DOWNLOAD = f"https://github.com/{REPOSITORY}/releases/download/"
MANIFEST = "luma-publication.json"
TEAM_REQUIREMENT = '=identifier "com.niclasrz.lumaassistant" and anchor apple generic and certificate leaf[subject.OU] = "6892UB5X93"'
_VERSION = re.compile(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:-(alpha|beta|preview|rc)\.(\d{1,4}))?")
_SHA256 = re.compile(r"[\da-f]{64}", re.ASCII)
_MAX_PACKAGE = 2 * 1024**3
_MAX_MANIFEST = 65_536
_METADATA_LIMIT = 4 * 1024**2
Stop = Callable[[], bool]


class UpdateError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Release:
    version: str
    channel: str
    notes: str
    filename: str
    size: int
    sha256: str
    system: str

    @property
    def url(self) -> str:
        return f"{DOWNLOAD}v{self.version}/{self.filename}"

    @property
    def page(self) -> str:
        return f"{RELEASE_PAGE}v{self.version}"


@dataclass(frozen=True, slots=True)
class StagedUpdate:
    directory: Path
    package: Path
    verification: str


def version_key(version: str) -> tuple[int, int, int, int, int] | None:
    match = _VERSION.fullmatch(version)
    if match is None:
        return None
    major, minor, patch, pre, serial = match.groups()
    return int(major), int(minor), int(patch), ("alpha", "beta", "preview", "rc", None).index(pre), int(serial or 0)


def _allowed_url(url: httpx.URL) -> bool:
    return (
        url.scheme == "https" and url.port in (None, 443) and not url.userinfo
        and url.host in {"api.github.com", "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
    )


def _chunks(client: httpx.Client, url: str, limit: int, stop: Stop, *, deadline: float):
    import httpx

    target = httpx.URL(url)
    received = 0
    for _ in range(4):
        if stop():
            raise InterruptedError()
        if not _allowed_url(target):
            raise UpdateError("GitHub redirected to an unexpected download host.")
        with client.stream("GET", target, headers={"Accept-Encoding": "identity"}) as response:
            if response.is_redirect:
                target = target.join(response.headers.get("location", ""))
                continue
            response.raise_for_status()
            for chunk in response.iter_raw(chunk_size=65_536):
                if stop():
                    raise InterruptedError()
                if time.monotonic() > deadline:
                    raise UpdateError("The update operation timed out.")
                received += len(chunk)
                if received > limit:
                    raise UpdateError("The download exceeded its expected size.")
                yield chunk
            return
    raise UpdateError("GitHub redirected too many times.")


def _fetch(client: httpx.Client, url: str, limit: int, stop: Stop, *, deadline: float) -> bytes:
    return b"".join(_chunks(client, url, limit, stop, deadline=deadline))


def _asset(assets: object, name: str, tag: str) -> tuple[int, str] | None:
    if not isinstance(assets, list):
        return None
    found = [asset for asset in assets if isinstance(asset, dict) and asset.get("name") == name]
    if len(found) != 1:
        return None
    asset = found[0]
    digest = asset.get("digest")
    size = asset.get("size")
    if (asset.get("state") != "uploaded" or asset.get("browser_download_url") != f"{DOWNLOAD}{tag}/{name}"
            or type(size) is not int or size <= 0 or not isinstance(digest, str)
            or not digest.startswith("sha256:") or not _SHA256.fullmatch(digest[7:])):
        return None
    return size, digest[7:]


def _compatible(required: object, host: str) -> bool:
    def version(value: object) -> tuple[int, ...]:
        if not isinstance(value, str) or not re.fullmatch(r"\d+(?:\.\d+){0,3}", value):
            return ()
        number = tuple(int(part) for part in value.split("."))
        return (*number, *((0,) * (4 - len(number))))

    if required is None:
        return True
    minimum = version(required)
    return bool(minimum and version(host) >= minimum)


def _select(
    releases: object, fetch_manifest: Callable[[str, int], bytes], *,
    installed: str, channel: str, system: str, architecture: str, os_version: str,
) -> Release | None:
    installed_key = version_key(installed)
    if installed_key is None or not isinstance(releases, list):
        raise UpdateError("The release version information is invalid.")
    matches = []
    for item in releases:
        if not isinstance(item, dict) or item.get("draft") is not False or not item.get("published_at"):
            continue
        tag = item.get("tag_name")
        if not isinstance(tag, str) or not tag.startswith("v"):
            continue
        key = version_key(tag)
        if key is None or (channel == "stable" and item.get("prerelease") is not False):
            continue
        if item.get("prerelease") is not (key[3] != 4):
            continue
        manifest_asset = _asset(item.get("assets"), MANIFEST, tag)
        if manifest_asset is not None and manifest_asset[0] <= _MAX_MANIFEST:
            matches.append((key, tag, item, manifest_asset))
    for _, tag, item, (count, digest) in sorted(matches, key=lambda match: match[0], reverse=True):
        raw = fetch_manifest(f"{DOWNLOAD}{tag}/{MANIFEST}", count)
        if len(raw) != count or hashlib.sha256(raw).hexdigest() != digest:
            raise UpdateError("The release publication manifest failed its checksum.")
        try:
            manifest = json.loads(raw)
        except (ValueError, UnicodeError) as error:
            raise UpdateError("The release publication manifest is invalid.") from error
        if not isinstance(manifest, dict) or manifest.get("version") != tag[1:]:
            continue
        released_channel = manifest.get("channel")
        allowed = {"stable"} if channel == "stable" else {"stable", "preview"} if channel == "preview" else {
            "stable", "preview", "beta",
        }
        if released_channel not in allowed or (released_channel == "stable") == item["prerelease"]:
            continue
        platforms = manifest.get("platforms")
        spec = platforms.get(system) if isinstance(platforms, dict) else None
        if not isinstance(spec, dict):
            continue
        architectures = spec.get("architectures")
        if (not isinstance(architectures, list) or architecture not in architectures
                or not _compatible(spec.get("min_os"), os_version)):
            continue
        filename = spec.get("file")
        prefix = f"LumaAssistant-{tag[1:]}-"
        if (not isinstance(filename, str) or not filename.startswith(prefix) or ".." in filename
                or not re.fullmatch(r"[A-Za-z0-9_.-]+\.zip", filename) or spec.get("format") != "zip"):
            continue
        package_asset = _asset(item.get("assets"), filename, tag)
        if package_asset is None or package_asset != (spec.get("size"), spec.get("sha256")):
            continue
        size, checksum = package_asset
        if size > _MAX_PACKAGE:
            continue
        notes = item.get("body")
        return Release(tag[1:], released_channel, notes[:12_000] if isinstance(notes, str) else "",
                       filename, size, checksum, system)
    return None


def lookup(stop: Stop, *, installed: str = RELEASE_VERSION, channel: str = CHANNEL) -> Release | None:
    import httpx

    system = {"darwin": "macos", "win32": "windows"}.get(sys.platform)
    if system is None:
        return None
    machine = platform.machine().lower()
    architecture = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(machine, machine)
    os_version = platform.mac_ver()[0] if system == "macos" else platform.version()
    deadline = time.monotonic() + 25
    try:
        with httpx.Client(timeout=httpx.Timeout(4.0), trust_env=False) as client:
            metadata = _fetch(client, RELEASES, _METADATA_LIMIT, stop, deadline=deadline)
            return _select(
                json.loads(metadata), lambda url, size: _fetch(client, url, size, stop, deadline=deadline),
                installed=installed, channel=channel, system=system, architecture=architecture, os_version=os_version,
            )
    except (ValueError, httpx.HTTPError) as error:
        raise UpdateError("Couldn't check GitHub for updates. Try again in a moment.") from error


def _run(argv: list[str], stop: Stop, *, timeout: int = 25) -> str:
    deadline = time.monotonic() + timeout
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    with subprocess.Popen(
        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True, creationflags=flags,
    ) as process:
        try:
            while True:
                if stop():
                    raise InterruptedError()
                if time.monotonic() > deadline:
                    raise UpdateError("Platform verification timed out.")
                try:
                    output, _ = process.communicate(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.communicate(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()
        if process.returncode:
            raise UpdateError("The release failed its platform verification.")
        return output.strip()


def _inspect_zip(package: Path, system: str) -> None:
    with zipfile.ZipFile(package) as archive:
        files = archive.infolist()
        if not files or len(files) > 80_000 or sum(item.file_size for item in files) > 6 * 1024**3:
            raise UpdateError("Unexpected contents in the update archive.")
        for item in files:
            parts = PurePosixPath(item.filename)
            if parts.is_absolute() or ".." in parts.parts or "\\" in item.filename or ":" in item.filename:
                raise UpdateError("Unsafe path in the update archive.")
        names = archive.namelist()
        if not any(name.endswith("LumaAssistant.exe" if system == "windows"
                                 else "LumaAssistant.app/Contents/MacOS/LumaAssistant") for name in names):
            raise UpdateError("The update archive does not contain Luma Assistant.")


def _verify_mac(package: Path, staging: Path, stop: Stop, version: str) -> Path:
    _run(["/usr/bin/ditto", "-x", "-k", str(package), str(staging)], stop, timeout=120)
    if stop():
        raise InterruptedError()
    bundle = staging / "LumaAssistant.app"
    _run(["/usr/bin/codesign", "--verify", "--deep", "--strict", "-R", TEAM_REQUIREMENT, str(bundle)], stop)
    _run(["/usr/sbin/spctl", "--assess", "--type", "execute", str(bundle)], stop, timeout=45)
    with (bundle / "Contents" / "Info.plist").open("rb") as stream:
        metadata = plistlib.load(stream)
    expected = version.partition("-")[0]
    if metadata.get("CFBundleShortVersionString") != expected:
        raise UpdateError("The signed app version does not match this release.")
    return bundle


def _verify_windows(package: Path, staging: Path, stop: Stop) -> str:
    if platform.system() != "Windows":
        raise UpdateError("Windows platform verification is unavailable on this device.")
    with zipfile.ZipFile(package) as archive:
        expected = [item for item in archive.infolist()
                    if PurePosixPath(item.filename).name == "LumaAssistant.exe" and not item.is_dir()]
        if len(expected) != 1 or expected[0].file_size > 128 * 1024**2:
            raise UpdateError("The portable ZIP has an unexpected executable layout.")
        executable = staging / "LumaAssistant.exe"
        with archive.open(expected[0]) as source, executable.open("xb") as target:
            shutil.copyfileobj(source, target)
    system = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    powershell = system / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    literal = str(executable).replace("'", "''")
    try:
        status = _run([str(powershell), "-NoProfile", "-NonInteractive", "-Command",
                       f"(Get-AuthenticodeSignature -LiteralPath '{literal}').Status.ToString()"], stop)
    finally:
        executable.unlink()
    if status == "NotSigned":
        return "SHA-256 verified. This Windows portable executable is unsigned."
    if status != "Valid":
        raise UpdateError("Windows could not verify the portable executable's signature.")
    return "SHA-256 and Windows Authenticode verified."


def stage(release: Release, destination: Path, stop: Stop, progress: Callable[[int], None]) -> StagedUpdate:
    import httpx

    destination.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(destination).free < release.size * (5 if release.system == "macos" else 3) + 64 * 1024**2:
        raise UpdateError("Free some disk space before downloading the update.")
    digest = hashlib.sha256()
    try:
        with TemporaryDirectory(prefix=".download-", dir=destination) as work:
            temporary = Path(work)
            package = temporary / release.filename
            size = 0
            with httpx.Client(timeout=httpx.Timeout(4.0), trust_env=False) as client, package.open("wb") as output:
                for chunk in _chunks(client, release.url, release.size, stop, deadline=time.monotonic() + 900):
                    output.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                    progress(size)
            if size != release.size or digest.hexdigest() != release.sha256:
                raise UpdateError("The downloaded update failed its size or SHA-256 check.")
            _inspect_zip(package, release.system)
            if stop():
                raise InterruptedError()
            if release.system == "macos":
                _verify_mac(package, temporary, stop, release.version)
                verification = "SHA-256, Developer ID and macOS Gatekeeper verified."
            else:
                verification = _verify_windows(package, temporary, stop)
            staged = destination / temporary.name.removeprefix(".download-")
            if stop():
                raise InterruptedError()
            temporary.rename(staged)
            return StagedUpdate(staged, staged / package.name, verification)
    except InterruptedError:
        raise
    except (OSError, httpx.HTTPError, zipfile.BadZipFile, subprocess.TimeoutExpired, plistlib.InvalidFileException) as error:
        raise UpdateError("Couldn't complete and verify the download. The installed app is still available.") from error
