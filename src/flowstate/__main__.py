"""FlowState entry point: single-instance guard, tray icon, recording HUD,
hotkeys, and (on first run) the setup wizard. This is what the installed
FlowState.exe (Windows) and FlowState.app (macOS) launch.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from . import paths, platform
from .app import RecordingController
from .diagnostics import exit_within
from .logging_setup import configure_logging
from .platform.permissions import list_app
from .session.store import enforce_retention, purge_all_sessions
from .ui.drag_overlay import DragSelectionOverlay
from .ui.fonts import load_bundled_fonts
from .ui.hud import RecordingHUD
from .ui.onboarding import OnboardingDialog
from .ui.settings_window import SettingsWindow
from .ui.theme import apply_light_palette, build_stylesheet
from .ui.tray import TrayController
from .ui.update_installer import UpdateInstallDialog
from .ui.update_notifier import UpdateNotifierSignals, check_for_update_async
from .update_check import UpdateInfo


def _acquire_single_instance_lock(wait_seconds: float = 0.0):
    """Best-effort single-instance guard (a named mutex on Windows, a lock
    file on macOS). Returns the lock on success, or None if another
    instance still holds it after wait_seconds."""
    return platform.adapter("system").acquire_single_instance_lock(wait_seconds)


class _QuitWatch(QObject):
    """Knows that FlowState is quitting before its windows are closed, so a
    setup window closed by quitting isn't mistaken for a finished setup."""

    def __init__(self, app):
        super().__init__(app)
        self.quitting = False
        app.installEventFilter(self)

    def eventFilter(self, _obj, event) -> bool:
        if event.type() == QEvent.Type.Quit:
            self.quitting = True
        return False


def _saved_setup_step() -> str | None:
    try:
        return paths.setup_progress_path().read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _approx_download_gb(controller) -> float:
    try:
        from .ui.onboarding import _missing_download_mb

        return max(_missing_download_mb(controller, None), 1) / 1024
    except Exception:
        return 3.0


def main() -> int:
    # Belt-and-suspenders alongside packaging/entry_point.py's identical
    # guard: a windowed build (no console attached) has sys.stdout/stderr
    # as literally None, and logging.StreamHandler() (configure_logging,
    # right below) captures sys.stderr at construction time -- so this
    # has to run before that, no matter how this function ends up called.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

    logger = configure_logging()

    system = platform.adapter("system")
    system.prepare_process()

    app = QApplication(sys.argv)
    app.setApplicationName("FlowState")
    app.setQuitOnLastWindowClosed(False)
    system.configure_qt_application(app)
    quit_watch = _QuitWatch(app)

    from PySide6.QtNetwork import QLocalServer, QLocalSocket

    IPC_SERVER_NAME = "FlowStateSingleInstanceIPC"

    # After an update, a restart or a quit, the previous FlowState may need a
    # moment to finish. Give it that, instead of handing over to a process
    # that is about to be gone and leaving nothing running.
    lock = _acquire_single_instance_lock(10.0 if "--relaunched" in sys.argv else 0.0)
    if lock is None:
        logger.info("FlowState is already running. Signaling instance to activate window...")
        system.allow_other_instance_to_take_focus()
        test_socket = QLocalSocket()
        for attempt in range(12):
            test_socket.connectToServer(IPC_SERVER_NAME)
            if test_socket.waitForConnected(500):
                test_socket.write(b"ACTIVATE\n")
                test_socket.flush()
                test_socket.waitForBytesWritten(500)
                test_socket.disconnectFromServer()
                logger.info("Activation signal sent to running instance.")
                os._exit(0)
            time.sleep(0.25)
            lock = _acquire_single_instance_lock()
            if lock is not None:
                logger.info("The previous FlowState has quit; starting normally.")
                break
        else:
            logger.warning("Could not connect to IPC server on running instance.")
            os._exit(0)

    # Start IPC server immediately so any quick subsequent launches connect right away
    ipc_server = QLocalServer(app)
    QLocalServer.removeServer(IPC_SERVER_NAME)
    ipc_server.listen(IPC_SERVER_NAME)
    logger.info("IPC server listening on %s: %s", IPC_SERVER_NAME, ipc_server.isListening())

    def _handle_ipc_connection():
        logger.info("Incoming single-instance IPC connection detected.")
        while ipc_server.hasPendingConnections():
            conn = ipc_server.nextPendingConnection()
            if conn:
                conn.close()
        open_settings()

    ipc_server.newConnection.connect(_handle_ipc_connection)

    try:
        purge_all_sessions()
        logger.info("Purged session history on startup.")
    except Exception as e:
        logger.warning("Could not purge session history on startup: %s", e)

    load_bundled_fonts()
    apply_light_palette(app)
    app.setStyleSheet(build_stylesheet())

    from .ui.icon import build_app_icon
    app.setWindowIcon(build_app_icon())

    from PySide6.QtWidgets import QSystemTrayIcon

    if not QSystemTrayIcon.isSystemTrayAvailable():
        logger.warning("System tray is not available on this machine.")

    controller = RecordingController()

    hud = RecordingHUD(level_provider=controller.get_input_level)
    controller.signals.recording_started.connect(hud.show_recording)
    controller.signals.processing_started.connect(hud.show_processing)
    controller.signals.settled.connect(lambda: hud.settle(controller.is_recording, controller.is_processing))

    drag_overlay = DragSelectionOverlay()
    controller.signals.drag_selection_started.connect(drag_overlay.begin)
    controller.signals.drag_selection_moved.connect(drag_overlay.move_to)
    controller.signals.drag_selection_ended.connect(drag_overlay.end)

    settings_dlg: SettingsWindow | None = None
    setup_dlg: OnboardingDialog | None = None
    current_update_info: UpdateInfo | None = None

    def open_settings() -> None:
        nonlocal settings_dlg
        logger.info("open_settings invoked. Existing dialog visible: %s", settings_dlg.isVisible() if settings_dlg else False)
        try:
            if setup_dlg is not None:
                platform.adapter("window").bring_to_front(setup_dlg)
                return
            if settings_dlg is not None and settings_dlg.isVisible():
                settings_dlg.bring_to_front()
                settings_dlg._manual_check_updates()
                return
            settings_dlg = SettingsWindow(
                controller.config_store,
                on_applied=controller.apply_config_change,
                controller=controller,
                on_update_requested=start_update,
                update_info=current_update_info,
            )
            def _on_closed(_result=None, dialog=settings_dlg):
                nonlocal settings_dlg
                tray.refresh_recent_sessions()
                # A closed window is rebuilt on the next open, so free this
                # one: kept alive, its timers polled history and macOS
                # permissions every second for as long as FlowState ran.
                if settings_dlg is dialog:
                    settings_dlg = None
                dialog.deleteLater()
            settings_dlg.finished.connect(_on_closed)
            settings_dlg.history_cleared.connect(tray.refresh_recent_sessions)
            settings_dlg.update_checked.connect(_handle_update_checked)
            settings_dlg.bring_to_front()
            logger.info("SettingsWindow brought to front successfully.")
        except Exception:
            logger.error("Failed to open SettingsWindow", exc_info=True)

    def shut_down() -> None:
        # Closed first: a FlowState being opened right now must wait for this
        # one to finish instead of handing over to it.
        ipc_server.close()
        exit_within(6)
        tray.tray_icon.hide()
        hud.hide_recording()
        controller.stop()

    app.aboutToQuit.connect(shut_down)

    def start_update(info: UpdateInfo) -> None:
        if controller.is_recording or controller.is_processing:
            QMessageBox.information(None, "FlowState", "Finish recording and processing before updating.")
            return
        reply = QMessageBox.question(
            None,
            "FlowState",
            f"Update to v{info.version} now?\n\n"
            "FlowState will close and reopen automatically once the update finishes installing.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if reply != QMessageBox.Yes:
            return
        dlg = UpdateInstallDialog(info)
        dlg.exec()
        if dlg.succeeded:
            app.quit()

    tray = TrayController(
        on_toggle_recording=controller.request_toggle,
        on_open_settings=open_settings,
        on_quit=app.quit,
        on_update_requested=start_update,
    )
    controller.signals.recording_started.connect(lambda: tray.set_recording_state(True))
    controller.signals.processing_started.connect(lambda: tray.set_recording_state(controller.is_recording))
    controller.signals.settled.connect(lambda: tray.set_recording_state(controller.is_recording))
    def refresh_session_history(_text: str) -> None:
        tray.refresh_recent_sessions()
        if settings_dlg is not None:
            settings_dlg.refresh_history()
    controller.signals.recording_finished.connect(refresh_session_history)

    def show_error(message: str) -> None:
        # In the recording bar, where the user is looking. A dialog could open
        # behind other windows, and FlowState then seemed to be stuck.
        hud.show_notice(message, duration_ms=7000)

    controller.signals.error.connect(show_error)

    def _handle_no_speech() -> None:
        hud.show_notice("No speech detected (check mic)")
        if QSystemTrayIcon.isSystemTrayAvailable():
            tray.tray_icon.showMessage(
                "FlowState",
                "No speech was detected. Please check your microphone in Settings.",
                QSystemTrayIcon.Information,
                3000,
            )

    controller.signals.no_speech_detected.connect(_handle_no_speech)

    tray.show()

    def _handle_update_checked(info: UpdateInfo | None) -> None:
        nonlocal current_update_info
        current_update_info = info
        tray.set_update_available(info)
        if info is not None and QSystemTrayIcon.isSystemTrayAvailable():
            tray.tray_icon.showMessage(
                "FlowState Update Available",
                f"Release v{info.version} is available. Open Settings to update.",
                QSystemTrayIcon.Information,
                4000,
            )
        if settings_dlg is not None and settings_dlg.isVisible():
            settings_dlg.set_update_info(info)

    update_signals = UpdateNotifierSignals()
    update_signals.checked.connect(_handle_update_checked)
    check_for_update_async(update_signals, force=True)
    update_timer = QTimer(app)
    update_timer.setInterval(15 * 60 * 1000)
    update_timer.timeout.connect(lambda: check_for_update_async(update_signals, force=True))
    update_timer.start()

    history_timer = QTimer(app)
    history_timer.setInterval(6 * 60 * 60 * 1000)
    history_timer.timeout.connect(lambda: threading.Thread(target=enforce_retention, daemon=True).start())
    history_timer.start()

    is_first_run = ("--first-run" in sys.argv) or (not paths.first_run_flag_path().exists())
    # On first run, the onboarding dialog below does its own (visible,
    # progress-tracked) model download/load -- warming up here too would
    # race it for the exact same models, with the onboarding UI showing
    # no real progress while the invisible background warmup does the
    # actual work (or vice versa). Only warm up here on normal launches.
    controller.start(warmup=not is_first_run)

    def _prepare_models_in_background(download) -> None:
        """Setup ended before the models were ready. Let its download go on,
        or start one if it was skipped or failed, instead of the first
        dictation silently starting it."""
        def _announce_ready(speech_ready: bool) -> None:
            if QSystemTrayIcon.isSystemTrayAvailable():
                tray.tray_icon.showMessage(
                    "FlowState",
                    "FlowState is ready. Press your hotkey to dictate." if speech_ready else
                    "FlowState couldn't download its speech model. Check your connection, "
                    "then use Settings > About > Run setup again.",
                    QSystemTrayIcon.Information if speech_ready else QSystemTrayIcon.Warning,
                    5000,
                )
        if download is not None:
            download.finished.connect(lambda: _announce_ready(True))
            download.failed.connect(lambda _message: _announce_ready(False))
        else:
            controller.signals.models_ready.connect(_announce_ready)
            controller.warmup_async()
        if QSystemTrayIcon.isSystemTrayAvailable():
            tray.tray_icon.showMessage(
                "FlowState",
                "Downloading the speech and formatting models in the background (about "
                f"{_approx_download_gb(controller):.1f} GB). You'll get a notification when FlowState is ready.",
                QSystemTrayIcon.Information,
                5000,
            )

    def _setup_ended(_result: int) -> None:
        nonlocal setup_dlg
        dialog, setup_dlg = setup_dlg, None
        if quit_watch.quitting:
            return  # not finished: the next launch continues at the same step
        # However setup ended (finished, skipped or closed), it must not
        # reappear on every launch. Settings > About can run it again.
        paths.first_run_flag_path().write_text("done", encoding="utf-8")
        paths.setup_progress_path().unlink(missing_ok=True)
        if not dialog.models_ready:
            _prepare_models_in_background(dialog.worker if dialog.preparing_models else None)
        QTimer.singleShot(200, open_settings)

    if is_first_run:
        # Shown inside the app's one event loop rather than exec() before it:
        # quitting or restarting during setup used to end only the setup
        # window and leave the old FlowState running behind the new one.
        setup_dlg = OnboardingDialog(controller, resume_at=_saved_setup_step())
        setup_dlg.finished.connect(_setup_ended)
        setup_dlg.show()
        platform.adapter("window").bring_to_front(setup_dlg)
    else:
        if "--autostart" not in sys.argv:
            # If user opened the app explicitly (not silent boot startup), show settings!
            logger.info("Scheduling initial open_settings()")
            QTimer.singleShot(100, open_settings)
        threading.Thread(target=list_app, name="FlowStateListApp", daemon=True).start()

        # People who updated from a version without the sharing question are
        # asked once, when nothing else is going on.
        def _ask_consent_once() -> None:
            if controller.is_recording or controller.is_processing:
                QTimer.singleShot(30_000, _ask_consent_once)
                return
            from .ui.consent import ask_once
            try:
                ask_once(controller.config_store)
            except Exception:
                logger.warning("Could not ask about anonymous stats", exc_info=True)

        QTimer.singleShot(2500, _ask_consent_once)

    def _warn_if_shortcuts_blocked() -> None:
        # macOS refuses the keyboard tap until Accessibility is granted; say
        # so instead of silently ignoring keys. Setup explains it itself.
        if setup_dlg is not None or not controller.shortcuts_blocked or not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray.tray_icon.showMessage(
            "FlowState needs permission",
            "Your shortcuts won't work until FlowState is allowed under Privacy & Security > "
            "Accessibility. Open FlowState's Settings and choose Turn on.",
            QSystemTrayIcon.Warning,
            8000,
        )

    QTimer.singleShot(1500, _warn_if_shortcuts_blocked)

    logger.info(
        "FlowState is running. Toggle: %s  Push-to-talk: %s",
        controller.config_store.config.shortcuts.toggle,
        controller.config_store.config.shortcuts.push_to_talk,
    )

    exit_code = app.exec()
    shut_down()
    # Everything is saved and unloaded. Python's own teardown can still block
    # on a library's threads, and a FlowState that never quite exits keeps
    # the next one from starting.
    logging.shutdown()
    os._exit(exit_code)


if __name__ == "__main__":
    sys.exit(main())
