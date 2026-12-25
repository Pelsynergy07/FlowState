"""The four macOS privacy permissions FlowState uses, each with a check, a
way to ask, and the System Settings pane to fix it.

macOS grants these to the app the user launched. In development that is
the terminal or editor running Python, not FlowState itself.

Why FlowState clears its own entries before asking: FlowState is not signed
with an Apple certificate, so macOS ties each permission to one exact build.
After an update the entry in System Settings still belongs to the old build.
Its switch no longer does anything, and macOS will not add the new build
next to it, which left "+" and picking the app by hand as the only way.
With the old entry gone, macOS lists the new build by itself.
"""

from __future__ import annotations

import logging
import subprocess

logger = logging.getLogger("flowstate.permissions")

_PANE = "x-apple.systempreferences:com.apple.preference.security?"
SETTINGS_URLS = {
    "microphone": _PANE + "Privacy_Microphone",
    "accessibility": _PANE + "Privacy_Accessibility",
    "input_monitoring": _PANE + "Privacy_ListenEvent",
    "screen_recording": _PANE + "Privacy_ScreenCapture",
}


_TCC_SERVICES = {
    "microphone": "Microphone",
    "accessibility": "Accessibility",
    "input_monitoring": "ListenEvent",
    "screen_recording": "ScreenCapture",
}
_cleared: set[str] = set()


def clear_old_entry(permission_id: str) -> bool:
    """Remove FlowState's entry for a permission it does not have. Returns
    True when it did. Once per launch at most: Screen Recording only counts
    after a restart, so clearing twice could undo a switch the user has just
    turned on."""
    from .system import BUNDLE_ID, app_bundle

    if permission_id in _cleared or app_bundle() is None:
        return False  # in development the entry belongs to the terminal
    _cleared.add(permission_id)
    try:
        done = subprocess.run(["/usr/bin/tccutil", "reset", _TCC_SERVICES[permission_id], BUNDLE_ID],
                              capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        logger.warning("Could not clear the old %s entry", permission_id, exc_info=True)
        return False
    logger.info("Cleared the old %s entry: %s", permission_id, (done.stdout or done.stderr).strip())
    return done.returncode == 0


_microphone_allowed = False  # answered in this run; the status can lag behind


def microphone_status() -> str:
    """"granted", "denied" or "undetermined"."""
    if _microphone_allowed:
        return "granted"
    try:
        from AVFoundation import AVCaptureDevice, AVMediaTypeAudio

        status = AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio)
    except Exception:
        return "granted"  # no AVFoundation: let the recorder report problems
    # AVAuthorizationStatus: 0 not determined, 1 restricted, 2 denied, 3 authorized
    return {0: "undetermined", 1: "denied", 2: "denied", 3: "granted"}.get(int(status), "undetermined")


def request_microphone() -> None:
    """Shows the system prompt the first time; no-op once answered."""
    def answered(granted) -> None:
        global _microphone_allowed
        _microphone_allowed = bool(granted)

    try:
        from AVFoundation import AVCaptureDevice, AVMediaTypeAudio

        AVCaptureDevice.requestAccessForMediaType_completionHandler_(AVMediaTypeAudio, answered)
    except Exception:
        logger.debug("Could not request microphone access", exc_info=True)


def accessibility_granted(prompt: bool = False) -> bool:
    """Needed to post Cmd+V into other apps and to create the shortcut tap.
    Checking also puts FlowState on the Accessibility list, switched off."""
    try:
        from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt

        return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: bool(prompt)}))
    except Exception:
        logger.debug("Accessibility check unavailable", exc_info=True)
        return False


def input_monitoring_granted() -> bool:
    try:
        import Quartz

        return bool(Quartz.CGPreflightListenEventAccess())
    except Exception:
        return True  # older macOS without this API


def request_input_monitoring() -> None:
    try:
        import Quartz

        Quartz.CGRequestListenEventAccess()
    except Exception:
        logger.debug("Could not request Input Monitoring", exc_info=True)


def screen_recording_granted() -> bool:
    try:
        import Quartz

        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception:
        return True


def request_screen_recording() -> None:
    try:
        import Quartz

        Quartz.CGRequestScreenCaptureAccess()
    except Exception:
        logger.debug("Could not request Screen Recording", exc_info=True)


def _ask_microphone() -> str | None:
    from ..permissions import ASKED_BY_SYSTEM

    cleared = microphone_status() == "denied" and clear_old_entry("microphone")
    if not cleared and microphone_status() != "undetermined":
        return None
    request_microphone()
    return ASKED_BY_SYSTEM


def list_accessibility() -> None:
    """Put this build of FlowState on the Accessibility list, switched off."""
    clear_old_entry("accessibility")
    accessibility_granted()  # checking is what lists it


def _ask_input_monitoring() -> str | None:
    from ..permissions import ASKED_BY_SYSTEM

    first = clear_old_entry("input_monitoring")
    request_input_monitoring()
    return ASKED_BY_SYSTEM if first else None


def _ask_screen_recording() -> str | None:
    from ..permissions import ASKED_BY_SYSTEM

    first = clear_old_entry("screen_recording")
    request_screen_recording()
    # macOS shows its own message the first time, and lists FlowState once
    # the user continues from it. Opening the list ourselves would cover it.
    return ASKED_BY_SYSTEM if first else None


def input_monitoring_needed() -> bool:
    """Accessibility alone normally covers the shortcuts. Only when macOS
    still refuses them is Input Monitoring worth asking for."""
    from . import keyboard

    return accessibility_granted() and keyboard.tap_refused


def all_permissions():
    """Ordered for onboarding: required first, screenshots last."""
    from ..permissions import Permission

    return [
        Permission(
            id="microphone",
            title="Microphone",
            why="To hear you while you hold or tap your shortcut. Nothing is recorded otherwise.",
            required=True,
            check=lambda: microphone_status() == "granted",
            request=_ask_microphone,
            settings_url=SETTINGS_URLS["microphone"],
        ),
        Permission(
            id="accessibility",
            title="Accessibility",
            why="To paste your text into the app you're using, and to make your shortcuts work everywhere.",
            required=True,
            check=accessibility_granted,
            request=list_accessibility,
            settings_url=SETTINGS_URLS["accessibility"],
        ),
        Permission(
            id="input_monitoring",
            title="Input Monitoring",
            why="To notice when you press your FlowState shortcut in another app. Other keys are ignored.",
            required=True,
            check=input_monitoring_granted,
            request=_ask_input_monitoring,
            needed=input_monitoring_needed,
            settings_url=SETTINGS_URLS["input_monitoring"],
        ),
        Permission(
            id="screen_recording",
            title="Screen Recording",
            why="Only for screenshots you point at while dictating. Skip it if you don't need them.",
            required=False,
            check=screen_recording_granted,
            request=_ask_screen_recording,
            needs_restart=True,
            settings_url=SETTINGS_URLS["screen_recording"],
        ),
    ]
