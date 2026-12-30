"""Hosted Windows CI only: native Credential Manager under runner identity.

This is not a WinSW service-account or production credential test.
"""
import secrets
import sys
import uuid

from lab_app.agent.node_credentials import OSSecretStore


def main():
    if sys.platform != "win32":
        raise SystemExit("Windows runner required")
    account = "lab-ci-native-" + uuid.uuid4().hex
    value = secrets.token_urlsafe(32)
    store = OSSecretStore()
    try:
        store.set(account, value)
        if store.get(account) != value:
            raise RuntimeError("native credential round trip mismatch")
    finally:
        store.delete(account)
    try:
        store.get(account)
    except KeyError:
        print("PASS Windows native Credential Manager read/write/delete under runner identity")
        return
    raise RuntimeError("temporary credential deletion not verified")


if __name__ == "__main__":
    main()
