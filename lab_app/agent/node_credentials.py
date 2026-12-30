"""Operating-system credential storage; no plaintext fallback on Windows/macOS."""
from __future__ import annotations

import importlib
import sys

SERVICE_NAME = "mindos-agent-node"


def credential_policy(platform_name: str) -> str:
    if platform_name == "win32":
        return "windows_credential_manager"
    if platform_name == "darwin":
        return "macos_keychain"
    return "configured_os_keyring"


def select_backend(platform_name: str, importer=importlib.import_module):
    # Explicitly select the native backend on these platforms. An environment
    # override, third-party plaintext backend, or ChainerBackend is not allowed.
    if platform_name == "win32":
        backend = importer("keyring.backends.Windows").WinVaultKeyring()
    elif platform_name == "darwin":
        backend = importer("keyring.backends.macOS").Keyring()
    else:
        backend = importer("keyring").get_keyring()
    priority = getattr(backend, "priority", 0)
    if callable(priority):
        priority = priority()
    if not priority or priority <= 0:
        raise RuntimeError("no usable OS credential backend")
    return backend


class OSSecretStore:
    """Read/write through the selected OS keyring; never log credential values."""

    def __init__(self):
        try:
            self.backend = select_backend(sys.platform)
            self.errors = importlib.import_module("keyring.errors")
        except Exception:
            raise RuntimeError("OS credential backend is unavailable") from None

    def set(self, account: str, secret: str) -> None:
        try:
            self.backend.set_password(SERVICE_NAME, account, secret)
        except Exception:
            raise RuntimeError("OS credential write failed") from None

    def get(self, account: str) -> str:
        try:
            secret = self.backend.get_password(SERVICE_NAME, account)
        except Exception:
            raise RuntimeError("OS credential read failed") from None
        if not isinstance(secret, str) or not secret.strip():
            raise KeyError("Node credential is not present in the OS credential store")
        return secret

    def delete(self, account: str) -> None:
        try:
            self.backend.delete_password(SERVICE_NAME, account)
        except self.errors.PasswordDeleteError:
            pass
        except Exception:
            raise RuntimeError("OS credential deletion failed") from None
