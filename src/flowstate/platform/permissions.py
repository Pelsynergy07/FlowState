"""OS privacy permissions as plain data, so onboarding and Settings can show
one checklist on every platform without knowing which OS they run on."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from . import IS_MACOS, IS_WINDOWS

ASKED_BY_SYSTEM = "asked"


@dataclass(frozen=True)
class Permission:
    id: str
    title: str
    why: str
    required: bool
    check: Callable[[], bool]
    request: Callable[[], object]
    settings_url: str
    # False hides it: this Mac turned out not to need it.
    needed: Callable[[], bool] = lambda: True
    # Granting it only takes effect once FlowState has been restarted.
    needs_restart: bool = False

    def granted(self) -> bool:
        try:
            return bool(self.check())
        except Exception:
            return False

    def ask(self) -> str:
        """Take the user to where they can allow this. Returns the page to
        open, or "" when the system is already showing its own message."""
        if self.granted():
            return ""
        return "" if self.request() == ASKED_BY_SYSTEM else self.settings_url


def all_permissions() -> list[Permission]:
    if IS_MACOS:
        from .macos.permissions import all_permissions as mac_permissions

        return mac_permissions()
    if IS_WINDOWS:
        from .windows.system import MICROPHONE_SETTINGS_URL, microphone_access_blocked

        return [Permission(
            id="microphone",
            title="Microphone",
            why="Windows must let desktop apps use the microphone.",
            required=True,
            check=lambda: not microphone_access_blocked(),
            request=lambda: None,
            settings_url=MICROPHONE_SETTINGS_URL,
        )]
    return []


def list_app() -> None:
    """Make sure FlowState is on the system's permission list, so the user
    only has to switch it on. Silent; meant for startup."""
    if IS_MACOS:
        from .macos.permissions import accessibility_granted, list_accessibility

        if not accessibility_granted():
            list_accessibility()


def missing_required() -> list[Permission]:
    return [p for p in all_permissions() if p.required and p.needed() and not p.granted()]
