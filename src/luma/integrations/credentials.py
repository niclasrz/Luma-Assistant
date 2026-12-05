"""Store integration credentials using the operating system's credential vault."""

import sys

_SERVICE = "com.niclasrz.lumaassistant"


class CredentialError(RuntimeError):
    """The platform credential vault is unavailable or locked."""


def _vault():
    platform = sys.platform
    if platform == "darwin":
        from keyring.backends.macOS import Keyring

        return Keyring()
    if platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring

        vault = WinVaultKeyring()
        vault.persist = "local machine"
        return vault
    raise CredentialError("Secure credential storage is unavailable on this platform.")


def read_secret(slot: str) -> str | None:
    try:
        value = _vault().get_password(f"{_SERVICE}.{slot}", slot)
    except Exception as error:
        raise CredentialError("Could not read the system credential vault. Unlock it and try again.") from error
    if value is None or isinstance(value, str):
        return value
    raise CredentialError("The system credential vault returned an invalid entry.")


def save_secret(slot: str, secret: str) -> None:
    try:
        _vault().set_password(f"{_SERVICE}.{slot}", slot, secret)
    except Exception as error:
        raise CredentialError("Could not save to the system credential vault. Unlock it and try again.") from error


def remove_secret(slot: str) -> None:
    if read_secret(slot) is None:
        return
    try:
        _vault().delete_password(f"{_SERVICE}.{slot}", slot)
    except Exception as error:
        raise CredentialError("Could not remove the credential from the system vault.") from error
