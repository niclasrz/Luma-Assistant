"""User-configured coordinates for Windows weather, without IP-based tracking."""

from PySide6.QtCore import QSettings

from luma.location.models import Location
from luma.location.provider import LocationError
from luma.paths import application_settings


class WindowsLocationProvider:
    def __init__(self, settings: QSettings | None = None):
        self.settings = settings if settings is not None else application_settings()

    def get_location(self) -> Location:
        latitude = self.settings.value("weather_latitude")
        longitude = self.settings.value("weather_longitude")
        if latitude is None or longitude is None:
            raise LocationError("Set weather coordinates under Luma > Setup and Indexed Folders.")
        try:
            lat, lon = float(latitude), float(longitude)
        except (ValueError, TypeError) as error:
            raise LocationError("Invalid weather coordinates.") from error
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise LocationError("Weather coordinates are outside the valid range.")
        return Location(latitude=lat, longitude=lon)


# One reading from the Windows location service, which honours the Location privacy switches.
_WATCHER_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Device
$watcher = New-Object System.Device.Location.GeoCoordinateWatcher([System.Device.Location.GeoPositionAccuracy]::Default)
[void]$watcher.TryStart($false, [TimeSpan]::FromMilliseconds(500))
$deadline = (Get-Date).AddSeconds(15)
while ($watcher.Status -ne 'Ready' -and $watcher.Status -ne 'Disabled' -and $watcher.Permission -ne 'Denied' -and (Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 200
}
$point = $watcher.Position.Location
$result = [ordered]@{ permission = [string]$watcher.Permission; status = [string]$watcher.Status; latitude = $null; longitude = $null }
if ($watcher.Status -eq 'Ready' -and -not $point.IsUnknown) { $result.latitude = $point.Latitude; $result.longitude = $point.Longitude }
$watcher.Stop(); $watcher.Dispose()
$result | ConvertTo-Json -Compress
"""


class WindowsDeviceLocationProvider:
    """Current location from the Windows location service, requested once per call."""

    def __init__(self, timeout: float = 25.0) -> None:
        self.timeout = timeout

    def get_location(self) -> Location:
        import json
        import os
        import subprocess
        from pathlib import Path

        root = os.environ.get("SystemRoot", "")
        shell = Path(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        if not root or not shell.is_file():
            raise LocationError("Windows PowerShell is unavailable for the location service", "unavailable")
        try:
            completed = subprocess.run(
                [str(shell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _WATCHER_SCRIPT],
                capture_output=True, text=True, timeout=self.timeout, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            reading = json.loads(completed.stdout.strip() or "{}")
        except subprocess.TimeoutExpired as error:
            raise LocationError("The Windows location service did not respond in time", "timeout") from error
        except (OSError, ValueError) as error:
            raise LocationError(f"The Windows location service failed: {error}", "unavailable") from error
        if not isinstance(reading, dict):
            raise LocationError("The Windows location service returned no reading", "unavailable")
        if reading.get("permission") == "Denied":
            raise LocationError("Windows does not allow desktop apps to use your location", "denied")
        if reading.get("status") == "Disabled":
            raise LocationError("Location services are turned off in Windows", "disabled")
        latitude, longitude = reading.get("latitude"), reading.get("longitude")
        if not isinstance(latitude, (int, float)) or not isinstance(longitude, (int, float)):
            raise LocationError("Windows could not determine your location right now", "timeout")
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise LocationError("Windows returned an invalid location", "unavailable")
        return Location(latitude=float(latitude), longitude=float(longitude))
