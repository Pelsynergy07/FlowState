"""One way to send the user to a permission, shared by setup and Settings."""

from __future__ import annotations

import logging

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices

logger = logging.getLogger("flowstate.permissions")

SYSTEM_IS_ASKING = "Answer the macOS message, then switch FlowState on."
SWITCH_IT_ON = "FlowState is in the list. Switch it on; macOS asks for your password."


def ask_for(permission) -> str:
    """Ask, open the right page if needed, and return what to tell the user."""
    try:
        page = permission.ask()
    except Exception:
        logger.warning("Could not ask for %s", permission.id, exc_info=True)
        page = permission.settings_url
    if not page:
        return SYSTEM_IS_ASKING
    QDesktopServices.openUrl(QUrl(page))
    return SWITCH_IT_ON
