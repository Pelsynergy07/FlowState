"""Settings window: General, Shortcuts, Model, Cleanup, Capture, History.

Neo-brutalist & tactile aesthetic: stark black and white palette,
instrumental typography, Space Mono stamps, 2px solid borders,
interactive key recording, and 1-click clipboard copying for history.
"""

from __future__ import annotations

import os
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, QTimer, Signal, Slot
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__, paths, platform
from ..audio.devices import list_input_devices
from ..config import ConfigStore
from ..hotkeys.manager import bindings_conflict
from ..session.store import list_sessions, purge_all_sessions
from ..ui.update_notifier import UpdateNotifierSignals, check_for_update_async
from ..update_check import UpdateInfo
from .autostart import set_launch_at_login
from .fonts import make_font
from ..config import ShortcutConfig
from .key_recorder import KeyRecorderWidget, format_hotkey_display
from .theme import FONT_FAMILY, FONT_FAMILY_DISPLAY, FONT_FAMILY_MONO, LIME, build_stylesheet, paint_paper_background, setup_brutalist_combobox
from .widgets import BrutalistCheckBox, StickerBadge, GeometricMotif
from .usage_stats import UsageStatsView


def _eyebrow(text: str) -> QLabel:
    label = QLabel(text.upper())
    label.setProperty("role", "eyebrow")
    return label


def _headline(text: str) -> QLabel:
    label = QLabel(text)
    label.setProperty("role", "headline")
    return label


def _greeting_for_hour(hour: int) -> str:
    if 5 <= hour < 12:
        return "Good morning."
    if 12 <= hour < 17:
        return "Good afternoon."
    if 17 <= hour < 22:
        return "Good evening."
    return "Hello, night owl."


def _muted(text: str) -> QLabel:
    label = QLabel(text)
    label.setProperty("role", "muted")
    label.setWordWrap(True)
    return label


def _rule() -> QFrame:
    frame = QFrame()
    frame.setProperty("role", "rule")
    frame.setFrameShape(QFrame.NoFrame)
    return frame


def _card(*widgets: QWidget) -> QFrame:
    frame = QFrame()
    frame.setProperty("role", "card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(22, 18, 22, 18)
    layout.setSpacing(12)
    for w in widgets:
        layout.addWidget(w)
    return frame


def _open_path(path: Path) -> None:
    platform.open_path(path)


class SettingsWindow(QDialog):
    history_cleared = Signal()
    update_checked = Signal(object)

    def __init__(
        self,
        config_store: ConfigStore,
        on_applied: Callable[[], None] | None = None,
        controller=None,
        on_update_requested: Callable[[UpdateInfo], None] | None = None,
        update_info: UpdateInfo | None = None,
    ):
        super().__init__(None, Qt.Window | Qt.WindowTitleHint | Qt.WindowSystemMenuHint | Qt.WindowCloseButtonHint | Qt.WindowMinimizeButtonHint)
        self.config_store = config_store
        self._on_applied = on_applied
        self._controller = controller
        self._on_update_requested = on_update_requested
        self._update_info = update_info
        self.setWindowTitle("FlowState Settings")
        self.setStyleSheet(build_stylesheet())
        self.resize(920, 760)
        self.setMinimumSize(780, 620)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(34, 22, 34, 22)
        outer.setSpacing(14)

        # Header with metadata version tag and dynamic update action
        header_row = QHBoxLayout()

        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        brand_row.addWidget(GeometricMotif("star", size=22))
        wordmark = QLabel("FlowState")
        wordmark.setProperty("role", "wordmark")
        brand_row.addWidget(wordmark)
        brand_row.addSpacing(16)
        brand_row.addWidget(_eyebrow("YOUR VOICE. YOUR MACHINE."))
        brand_row.addStretch(1)
        header_row.addLayout(brand_row, 1)

        badge_row = QHBoxLayout()
        badge_row.setSpacing(8)
        badge_row.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self._version_badge = StickerBadge(f"v{__version__} // {platform.badge_label()}", bg_color=LIME, text_color="#121212", is_pill=False)
        badge_row.addWidget(self._version_badge)

        self._header_download_btn = QPushButton("DOWNLOAD UPDATE →")
        self._header_download_btn.setCursor(Qt.PointingHandCursor)
        self._header_download_btn.setStyleSheet(
            f"""
            QPushButton {{
                background-color: #000000;
                color: #FFFFFF;
                border: 2px solid #000000;
                border-radius: 0px;
                font-family: {FONT_FAMILY_MONO};
                font-size: 10px;
                font-weight: 900;
                padding: 4px 10px;
            }}
            QPushButton:hover {{
                background-color: #D8FF3E;
                color: #000000;
            }}
            """
        )
        self._header_download_btn.clicked.connect(self._trigger_update_install)
        self._header_download_btn.hide()
        badge_row.addWidget(self._header_download_btn)

        header_row.addLayout(badge_row)

        outer.addLayout(header_row)
        outer.addWidget(_rule())

        intro_row = QHBoxLayout()
        intro_row.setSpacing(24)
        intro = QVBoxLayout()
        intro.setSpacing(5)
        intro.setAlignment(Qt.AlignVCenter)
        self._page_headline = _headline(_greeting_for_hour(datetime.now().hour))
        intro.addWidget(self._page_headline)
        self._welcome_line = _muted("Glad you’re here. FlowState helps you turn thoughts into clear text.")
        intro.addWidget(self._welcome_line)
        intro_row.addLayout(intro, 1)

        shortcut_panel = QFrame()
        shortcut_panel.setProperty("role", "shortcut-panel")
        shortcut_layout = QVBoxLayout(shortcut_panel)
        shortcut_layout.setContentsMargins(18, 12, 18, 12)
        shortcut_layout.setSpacing(6)
        shortcut_layout.addWidget(_eyebrow("HOLD TO TALK"))
        from .key_recorder import format_hotkey_display
        # The same configured binding shown in the shortcut editor.
        binding = self.config_store.config.shortcuts.push_to_talk
        self._shortcut_hint = QLabel(format_hotkey_display(binding))
        self._shortcut_hint.setProperty("role", "key-hint")
        self._shortcut_hint.setAlignment(Qt.AlignCenter)
        shortcut_layout.addWidget(self._shortcut_hint)
        shortcut_layout.addWidget(_muted("Release to paste anywhere."))
        intro_row.addWidget(shortcut_panel)
        outer.addLayout(intro_row)
        outer.addSpacing(5)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        for build, title in (
            (self._build_general_tab, "General"),
            (self._build_shortcuts_tab, "Shortcuts"),
            (self._build_model_tab, "Model"),
            (self._build_cleanup_tab, "Cleanup"),
            (self._build_capture_tab, "Capture"),
            (self._build_history_tab, "History"),
            (self._build_about_tab, "About"),
            (self._build_stats_tab, "Stats"),
        ):
            page = build()
            if title != "History":
                scroll = QScrollArea()
                scroll.setWidgetResizable(True)
                scroll.setFrameShape(QFrame.NoFrame)
                scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
                scroll.setWidget(page)
                page = scroll
            self.tabs.addTab(page, title)
        outer.addWidget(self.tabs, 1)
        self.tabs.currentChanged.connect(self._on_history_tab_selected)
        outer.addWidget(_rule())

        button_row = QHBoxLayout()
        button_row.addWidget(_eyebrow("PRIVATE. LOCAL. YOURS."))
        button_row.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setProperty("role", "secondary")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save changes  →")
        save_btn.setProperty("role", "primary")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self._save)
        button_row.addWidget(cancel_btn)
        button_row.addWidget(save_btn)
        outer.addLayout(button_row)

        self._greeting_timer = QTimer(self)
        self._greeting_timer.setInterval(60_000)
        self._greeting_timer.timeout.connect(self._refresh_greeting)
        self._greeting_timer.start()
        self._update_signals = UpdateNotifierSignals(self)
        self._update_signals.checked.connect(self._on_update_checked)
        self._update_signals.failed.connect(self._on_update_failed)
        self._update_check_running = False
        self._history_signature = getattr(self, "_history_signature", None)
        self._history_timer = QTimer(self)
        self._history_timer.setInterval(2000)
        self._history_timer.timeout.connect(self._poll_history)
        self._history_timer.start()
        if controller is not None and hasattr(controller, "signals"):
            controller.signals.recording_finished.connect(self._on_recording_finished)

    def _refresh_greeting(self) -> None:
        greeting = _greeting_for_hour(datetime.now().hour)
        if self._page_headline.text() != greeting:
            self._page_headline.setText(greeting)

    def showEvent(self, event) -> None:
        self._refresh_greeting()
        self._refresh_history_list()
        super().showEvent(event)
        if self._on_update_requested is not None:
            self._manual_check_updates()

    @Slot(str)
    def _on_recording_finished(self, _text: str) -> None:
        self.refresh_history()

    @staticmethod
    def _history_snapshot() -> list:
        signature = []
        for folder in list_sessions():
            try:
                stat = (folder / "transcript.txt").stat()
                signature.append((folder.name, stat.st_mtime_ns, stat.st_size))
            except OSError:
                continue
        return signature

    @Slot()
    def _poll_history(self) -> None:
        if not self.isVisible() or self.tabs.tabText(self.tabs.currentIndex()) != "History":
            return
        # Only rebuild for changes no other refresh has shown yet; a rebuild
        # resets the reader's scroll position.
        if self._history_snapshot() != self._history_signature:
            self._refresh_history_list()

    @Slot(int)
    def _on_history_tab_selected(self, index: int) -> None:
        if self.tabs.tabText(index) == "History":
            self._refresh_history_list()

    @Slot()
    def refresh_history(self) -> None:
        if self.isVisible():
            self._refresh_history_list()

    def _restart_app(self) -> None:
        from .restart import restart_flowstate
        self.accept()
        restart_flowstate()

    def _rerun_setup(self) -> None:
        """Show first-run setup again (model download, microphone, tutorial)."""
        if self._controller is not None and (self._controller.is_recording or self._controller.is_processing):
            QMessageBox.information(self, "FlowState", "Finish recording and processing first.")
            return
        reply = QMessageBox.question(
            self,
            "Run setup again",
            "FlowState will restart and show setup again. Your settings, history and "
            "downloaded models are kept.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if reply != QMessageBox.Yes:
            return
        paths.first_run_flag_path().unlink(missing_ok=True)
        self._restart_app()

    def paintEvent(self, event):
        painter = QPainter(self)
        paint_paper_background(painter, self.rect())

    def bring_to_front(self) -> None:
        self._refresh_history_list()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized | Qt.WindowActive)
        self.show()
        self.raise_()
        self.activateWindow()
        platform.adapter("window").bring_to_front(self)

    # -- General --------------------------------------------------------
    def _build_stats_tab(self) -> QWidget:
        return UsageStatsView(self.config_store, getattr(self._controller, "_usage", None))

    def _build_general_tab(self) -> QWidget:
        cfg = self.config_store.config.general
        self._initial_mic = cfg.microphone_device
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 20, 4, 8)
        layout.setSpacing(18)

        self.mic_combo = QComboBox()
        self.mic_combo.setFixedHeight(40)
        setup_brutalist_combobox(self.mic_combo)
        self.mic_combo.addItem("System default", None)
        for d in list_input_devices():
            self.mic_combo.addItem(d.name, d.name)
        idx = self.mic_combo.findData(cfg.microphone_device)
        self.mic_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.mic_combo.currentIndexChanged.connect(self._on_mic_selected)

        mic_meta_widget = QWidget()
        mic_meta_row = QHBoxLayout(mic_meta_widget)
        mic_meta_row.setContentsMargins(0, 0, 0, 0)
        mic_meta_row.setSpacing(8)
        self.mic_status_lbl = QLabel(f"Uses your selected {platform.name()} audio input")
        self.mic_status_lbl.setProperty("role", "mono")
        self.mic_status_lbl.setProperty("role", "muted")
        mic_meta_row.addWidget(self.mic_status_lbl, 1)

        self._mic_restart_btn = QPushButton("Restart to reset audio")
        self._mic_restart_btn.setProperty("role", "secondary")
        self._mic_restart_btn.setStyleSheet(f"font-family: {FONT_FAMILY_MONO}; font-size: 10px; font-weight: 800; padding: 4px 10px;")
        self._mic_restart_btn.clicked.connect(self._restart_app)
        self._mic_restart_btn.hide()
        mic_meta_row.addWidget(self._mic_restart_btn)

        layout.addWidget(_card(_eyebrow("Microphone"), self.mic_combo, mic_meta_widget))

        if platform.supports("permissions_page"):
            layout.addWidget(self._build_permissions_card())

        self.launch_at_login = BrutalistCheckBox("Launch FlowState automatically when you log in", checked=cfg.launch_at_login)
        self.sound_cues = BrutalistCheckBox("Play a sound when recording starts and stops", checked=cfg.sound_cues)
        layout.addWidget(_card(_eyebrow("Everyday behavior"), self.launch_at_login, self.sound_cues))

        layout.addStretch(1)
        return page

    def _build_permissions_card(self) -> QFrame:
        """macOS privacy permissions, each with its state and a button to fix it."""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        from ..platform.permissions import all_permissions

        rows = []
        awaiting: set[str] = set()  # sent to System Settings; come back once on
        widgets = [_eyebrow("Permissions")]
        for permission in all_permissions():
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            label = QLabel()
            label.setWordWrap(True)
            fix = QPushButton("Open settings")
            fix.setProperty("role", "secondary")

            def _fix(_checked=False, p=permission):
                if not p.granted():
                    awaiting.add(p.id)
                try:
                    p.request()
                except Exception:
                    pass
                if not p.granted():
                    QDesktopServices.openUrl(QUrl(p.settings_url))

            fix.clicked.connect(_fix)
            line.addWidget(label, 1)
            line.addWidget(fix)
            widgets.append(row)
            rows.append((permission, label, fix))
        widgets.append(_muted("Switch FlowState on in System Settings; this window comes back by itself."))

        def refresh() -> None:
            came_back = False
            for permission, label, fix in rows:
                granted = permission.granted()
                if granted and permission.id in awaiting:
                    awaiting.discard(permission.id)
                    came_back = True
                mark = "✓ Allowed" if granted else ("✕ Needed" if permission.required else "Optional")
                label.setText(f"<b>{permission.title}</b> · {mark}<br><span style='color:#555'>{permission.why}</span>")
                fix.setVisible(not granted)
            if came_back:
                self.bring_to_front()
            controller = self._controller
            if controller is not None and getattr(controller, "shortcuts_blocked", False):
                from ..platform.permissions import missing_required

                if not missing_required():
                    controller.retry_shortcuts()

        refresh()
        self._permission_timer = QTimer(self)
        self._permission_timer.setInterval(1000)
        # Each check is a call into macOS privacy services on the UI thread:
        # only while the window is actually on screen.
        self._permission_timer.timeout.connect(lambda: refresh() if self.isVisible() else None)
        self._permission_timer.start()
        return _card(*widgets)

    def _on_mic_selected(self) -> None:
        new_mic = self.mic_combo.currentData()
        self.config_store.config.general.microphone_device = new_mic
        self.config_store.save()
        if self._controller and hasattr(self._controller, "switch_microphone"):
            self._controller.switch_microphone(new_mic)
        elif self._on_applied:
            self._on_applied()
        if new_mic != self._initial_mic:
            self._mic_restart_btn.show()
            self.mic_status_lbl.setText("● Audio source changed. Restart to reset device stream.")
            self.mic_status_lbl.setStyleSheet("color: #b05a00; font-weight: 700; font-size: 11px;")
        else:
            self._mic_restart_btn.hide()
            self.mic_status_lbl.setText(f"Uses your selected {platform.name()} audio input")
            self.mic_status_lbl.setProperty("role", "muted")


    # -- Shortcuts --------------------------------------------------------
    def _build_shortcuts_tab(self) -> QWidget:
        cfg = self.config_store.config.shortcuts
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 20, 4, 8)
        layout.setSpacing(12)

        header_row = QHBoxLayout()
        header_row.addWidget(
            _muted("Click any box or press RECORD, then tap your keyboard shortcut.")
        )
        header_row.addStretch(1)
        reset_btn = QPushButton("Reset to defaults")
        reset_btn.setProperty("role", "secondary")
        reset_btn.setStyleSheet(f"font-family: {FONT_FAMILY_MONO}; font-size: 10px; font-weight: 800; padding: 4px 10px;")
        reset_btn.clicked.connect(self._reset_shortcuts)
        header_row.addWidget(reset_btn)
        layout.addLayout(header_row)

        self.toggle_edit = KeyRecorderWidget(cfg.toggle, default_combo=ShortcutConfig.toggle)
        layout.addWidget(
            _card(
                _eyebrow("Hands-free dictation"),
                self.toggle_edit,
                _muted("Press once to start dictation, press again to stop and paste transcription."),
            )
        )

        self.ptt_edit = KeyRecorderWidget(cfg.push_to_talk, default_combo=ShortcutConfig.push_to_talk)
        layout.addWidget(
            _card(
                _eyebrow("Push to talk"),
                self.ptt_edit,
                _muted("Hold while speaking. Release key to transcribe and paste immediately."),
            )
        )

        layout.addStretch(1)
        return page

    def _reset_shortcuts(self) -> None:
        from ..hotkeys.manager import DEFAULT_PUSH_TO_TALK, DEFAULT_TOGGLE

        self.toggle_edit.setText(DEFAULT_TOGGLE)
        self.ptt_edit.setText(DEFAULT_PUSH_TO_TALK)

    # -- Model --------------------------------------------------------
    def _build_model_tab(self) -> QWidget:
        cfg = self.config_store.config.model
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 20, 4, 8)
        layout.setSpacing(18)

        self.asr_model_combo = None
        if platform.is_apple_silicon():
            self.asr_model_combo = QComboBox()
            self.asr_model_combo.setFixedHeight(40)
            setup_brutalist_combobox(self.asr_model_combo)
            self.asr_model_combo.addItem("Parakeet v2 · English · fastest (recommended)", "parakeet-v2")
            self.asr_model_combo.addItem("Whisper large-v3-turbo · 99 languages", "large-v3-turbo")
            index = self.asr_model_combo.findData(cfg.asr_model_id)
            self.asr_model_combo.setCurrentIndex(index if index >= 0 else 0)
            layout.addWidget(_card(
                _eyebrow("Speech model"),
                self.asr_model_combo,
                _muted("Parakeet runs on the Apple Neural Engine and is the most accurate for English. "
                       "Choose Whisper if you dictate in other languages. Switching downloads the model "
                       "once and restarts FlowState."),
            ))

        self.device_combo = QComboBox()
        self.device_combo.setFixedHeight(40)
        setup_brutalist_combobox(self.device_combo)
        self.device_combo.addItems(["auto", "cuda", "cpu"] if platform.supports("cuda") else ["auto", "cpu"])
        self.device_combo.setCurrentText(cfg.compute_device)
        layout.addWidget(
            _card(
                _eyebrow("Speech recognition device"),
                self.device_combo,
                _muted("Auto uses Apple silicon's GPU and Neural Engine and falls back to the processor automatically."
                       if platform.IS_MACOS else
                       "Auto uses your GPU when available and falls back to CPU automatically."),
                self._build_device_status_label(),
            )
        )

        layout.addStretch(1)
        return page

    def _build_device_status_label(self) -> QLabel:
        label = QLabel()
        label.setProperty("role", "muted")
        label.setWordWrap(True)
        asr = getattr(self._controller, "_asr", None)
        active_device = getattr(asr, "active_device", None) if asr else None
        active_model = getattr(asr, "active_model_id", None) if asr else None
        if active_device == "cuda":
            label.setText(f"Currently running on: your GPU (CUDA, {active_model}) -- fast transcription.")
        elif active_device == "neural-engine":
            label.setText(f"Currently running on: the Apple Neural Engine ({active_model}) -- fast transcription.")
        elif active_device == "mlx":
            label.setText(f"Currently running on: Apple silicon (MLX, {active_model}) -- fast transcription.")
        elif active_device == "cpu":
            label.setText(
                f"Currently running on: CPU ({active_model}) -- no supported graphics acceleration was "
                "detected, so FlowState fell back to a smaller, CPU-friendly model. Transcription "
                "still works, just noticeably slower than on a GPU."
            )
        else:
            label.setText("Compute device not determined yet -- it's decided the first time you record.")
        return label

    # -- Cleanup --------------------------------------------------------
    def _build_cleanup_tab(self) -> QWidget:
        cfg = self.config_store.config.cleanup
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 20, 4, 8)
        layout.setSpacing(18)

        self.vocab_check = BrutalistCheckBox(
            "Correct vocabulary, acronyms, and product names",
            checked=cfg.vocabulary_enabled,
        )
        self.grammar_check = BrutalistCheckBox(
            "Polish grammar and punctuation; remove fillers and stammers",
            checked=cfg.grammar_enabled,
        )
        layout.addWidget(_card(_eyebrow("Text cleanup"), self.vocab_check, self.grammar_check))

        layout.addStretch(1)
        return page

    # -- Capture --------------------------------------------------------
    def _build_capture_tab(self) -> QWidget:
        cfg = self.config_store.config.capture
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 20, 4, 8)
        layout.setSpacing(18)

        self.capture_mode = QComboBox()
        self.capture_mode.setFixedHeight(40)
        setup_brutalist_combobox(self.capture_mode)
        self.capture_mode.addItem(f"Hold {format_hotkey_display(platform.drag_modifier_token())} and drag", "drag")
        self.capture_mode.addItem("Click to draw circle", "circle")
        self.capture_mode.addItem("Off", "off")
        idx = self.capture_mode.findData(cfg.mode)
        self.capture_mode.setCurrentIndex(idx if idx >= 0 else 0)
        layout.addWidget(_card(
            _eyebrow("Screen capture gesture"),
            self.capture_mode,
            _muted("Capture screen context alongside audio to clarify code, ambiguous references, and diagrams."),
        ))

        self.sensitivity_slider = QSlider(Qt.Horizontal)
        self.sensitivity_slider.setRange(0, 100)
        self.sensitivity_slider.setValue(int(cfg.sensitivity * 100))
        self.sensitivity_label = QLabel(f"Sensitivity: {cfg.sensitivity:.2f}")
        self.sensitivity_label.setProperty("role", "mono")
        self.sensitivity_slider.valueChanged.connect(
            lambda v: self.sensitivity_label.setText(f"Sensitivity: {v / 100.0:.2f}")
        )
        layout.addWidget(_card(_eyebrow("Motion Sensitivity Threshold"), self.sensitivity_slider, self.sensitivity_label))

        layout.addStretch(1)
        return page

    # -- History --------------------------------------------------------
    def _build_history_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 20, 4, 8)
        layout.setSpacing(12)

        # Header action bar
        top_bar = QHBoxLayout()
        header_text = QVBoxLayout()
        header_text.setSpacing(4)
        header_text.addWidget(_eyebrow("Current session"))

        # Brutalist callout chips
        chip_row = QHBoxLayout()
        chip_row.setSpacing(8)
        chip_purge = StickerBadge("CLEARS ON RESTART", bg_color="#FFFFFF", text_color="#000000", is_pill=False)
        chip_copy = StickerBadge("LOCAL HISTORY", bg_color="#000000", text_color="#FFFFFF", is_pill=False)
        chip_row.addWidget(chip_purge)
        chip_row.addWidget(chip_copy)
        chip_row.addStretch(1)
        header_text.addLayout(chip_row)

        top_bar.addLayout(header_text, 1)

        purge_btn = QPushButton("Clear history")
        purge_btn.setProperty("role", "secondary")
        purge_btn.setStyleSheet(
            f"font-family: {FONT_FAMILY_MONO}; font-size: 10px; font-weight: 900; padding: 6px 12px;"
        )
        purge_btn.clicked.connect(self._purge_history)
        top_bar.addWidget(purge_btn)

        open_folder_btn = QPushButton("Open folder")
        open_folder_btn.setProperty("role", "secondary")
        open_folder_btn.setStyleSheet(
            f"font-family: {FONT_FAMILY_MONO}; font-size: 10px; font-weight: 900; padding: 6px 12px;"
        )
        open_folder_btn.clicked.connect(lambda: _open_path(paths.sessions_dir()))
        top_bar.addWidget(open_folder_btn)

        layout.addLayout(top_bar)

        # Scrollable session cards area
        self._history_scroll = QScrollArea()
        self._history_scroll.setWidgetResizable(True)
        self._history_scroll.setFrameShape(QFrame.NoFrame)
        self._history_scroll.setStyleSheet(
            """
            QScrollArea {
                background: transparent;
                border: none;
            }
            """
        )

        self._history_content = QWidget()
        self._history_layout = QVBoxLayout(self._history_content)
        self._history_layout.setContentsMargins(0, 8, 8, 8)
        self._history_layout.setSpacing(12)

        self._history_scroll.setWidget(self._history_content)
        layout.addWidget(self._history_scroll, 1)

        self._refresh_history_list()
        return page

    def _purge_history(self) -> None:
        if self._controller is not None and (self._controller.is_recording or self._controller.is_processing):
            QMessageBox.information(self, "FlowState History", "Finish recording and processing before clearing history.")
            return
        deleted = purge_all_sessions()
        self._refresh_history_list()
        self.history_cleared.emit()
        remaining = len(list_sessions())
        message = f"Cleared {len(deleted)} session(s) from history."
        if remaining:
            message += f" {remaining} session(s) could not be removed."
        QMessageBox.information(self, "FlowState History", message)

    def _refresh_history_list(self) -> None:
        self._history_signature = self._history_snapshot()
        scrollbar = self._history_scroll.verticalScrollBar()
        position = scrollbar.value()
        QTimer.singleShot(0, lambda: scrollbar.setValue(min(position, scrollbar.maximum())))
        # Clear existing cards
        while self._history_layout.count():
            item = self._history_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.hide()
                widget.deleteLater()

        sessions = []
        for folder in list_sessions():
            try:
                transcript = (folder / "transcript.txt").read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if transcript.strip():
                sessions.append((folder, transcript))
            if len(sessions) == 30:
                break
        if not sessions:
            empty_card = QFrame()
            empty_card.setObjectName("historyEmpty")
            empty_card.setStyleSheet(
                """
                QFrame#historyEmpty {
                    background-color: #FFFFFF;
                    border: 1px dashed #B7B0A4;
                    border-radius: 0px;
                    padding: 12px;
                }
                """
            )
            empty_layout = QVBoxLayout(empty_card)
            empty_layout.setAlignment(Qt.AlignCenter)
            empty_title = QLabel("Your next thought starts here.")
            empty_title.setStyleSheet(
                f"font-family: {FONT_FAMILY_DISPLAY}; font-size: 34px; font-weight: 400; color: #1A1A1A;"
            )
            empty_subtitle = QLabel("Speak with your dictation shortcut. Your transcripts will appear here, ready to copy.")
            empty_subtitle.setStyleSheet(
                "font-size: 13px; color: #5C5751; margin-top: 8px;"
            )
            empty_title.setAlignment(Qt.AlignCenter)
            empty_subtitle.setWordWrap(True)
            empty_subtitle.setAlignment(Qt.AlignCenter)
            empty_card.setMinimumHeight(190)
            empty_layout.addWidget(empty_title)
            empty_layout.addWidget(empty_subtitle)
            self._history_layout.addWidget(empty_card)
            self._history_layout.addStretch(1)
            return

        for folder, transcript in sessions:

            card = QFrame()
            card.setObjectName("historyEntry")
            card.setStyleSheet(
                """
                QFrame#historyEntry {
                    background-color: #FFFFFF;
                    border: 1px solid #D8D2C6;
                    border-radius: 0px;
                }
                """
            )
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(14, 12, 14, 12)
            card_layout.setSpacing(8)

            # Card Header
            card_head = QHBoxLayout()
            date_str = folder.name
            try:
                date_part, time_part, _ = folder.name.split("-", 2)
                date_str = f"{date_part[:4]}-{date_part[4:6]}-{date_part[6:]}  {time_part[:2]}:{time_part[2:4]}:{time_part[4:]}"
            except Exception:
                pass

            stamp = QLabel(f"REC // {date_str}")
            stamp.setStyleSheet(
                f"font-family: {FONT_FAMILY_MONO}; font-size: 10px; font-weight: 900; color: #000000;"
            )
            card_head.addWidget(stamp, 1)

            card_layout.addLayout(card_head)

            # Transcript Box
            text_preview = QPlainTextEdit(transcript)
            text_preview.setReadOnly(True)
            text_preview.setStyleSheet(
                f"""
                QPlainTextEdit {{
                    background-color: #FAFAFA;
                    color: #000000;
                    border: 1px solid #CCCCCC;
                    border-radius: 0px;
                    font-family: {FONT_FAMILY_MONO};
                    font-size: 11px;
                    padding: 8px;
                }}
                """
            )
            # Estimate height based on line count
            line_count = min(max(2, len(transcript.splitlines()) + (len(transcript) // 70)), 6)
            text_preview.setFixedHeight(line_count * 20 + 20)
            card_layout.addWidget(text_preview)

            # Bottom action row
            action_row = QHBoxLayout()
            word_count = len(transcript.split())
            count_lbl = QLabel(f"{word_count} WORDS // {len(transcript)} CHARACTERS")
            count_lbl.setStyleSheet(
                f"font-family: {FONT_FAMILY_MONO}; font-size: 9px; font-weight: 700; color: #777777;"
            )
            action_row.addWidget(count_lbl, 1)

            copy_btn = QPushButton("COPY TEXT")
            copy_btn.setStyleSheet(
                f"""
                QPushButton {{
                    background-color: #000000;
                    color: #FFFFFF;
                    border: 2px solid #000000;
                    border-radius: 0px;
                    font-family: {FONT_FAMILY_MONO};
                    font-size: 10px;
                    font-weight: 900;
                    padding: 6px 14px;
                }}
                QPushButton:hover {{
                    background-color: #222222;
                }}
                """
            )

            def _make_copy_handler(btn: QPushButton, text: str):
                reset_timer = QTimer(btn)
                reset_timer.setSingleShot(True)
                def _do_copy():
                    clipboard = QApplication.clipboard()
                    if clipboard:
                        clipboard.setText(text)
                    btn.setText("COPIED!")
                    btn.setStyleSheet(
                        f"""
                        QPushButton {{
                            background-color: #FFFFFF;
                            color: #000000;
                            border: 2px solid #000000;
                            border-radius: 0px;
                            font-family: {FONT_FAMILY_MONO};
                            font-size: 10px;
                            font-weight: 900;
                            padding: 6px 14px;
                        }}
                        """
                    )
                    reset_timer.start(1500)

                def _reset_btn(b: QPushButton):
                    b.setText("COPY TEXT")
                    b.setStyleSheet(
                        f"""
                        QPushButton {{
                            background-color: #000000;
                            color: #FFFFFF;
                            border: 2px solid #000000;
                            border-radius: 0px;
                            font-family: {FONT_FAMILY_MONO};
                            font-size: 10px;
                            font-weight: 900;
                            padding: 6px 14px;
                        }}
                        QPushButton:hover {{
                            background-color: #222222;
                        }}
                        """
                    )

                reset_timer.timeout.connect(lambda: _reset_btn(btn))
                return _do_copy

            copy_btn.clicked.connect(_make_copy_handler(copy_btn, transcript))
            action_row.addWidget(copy_btn)

            card_layout.addLayout(action_row)

            self._history_layout.addWidget(card)

        self._history_layout.addStretch(1)

    # -- About --------------------------------------------------------
    def _build_about_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 20, 4, 8)
        layout.setSpacing(12)

        # 1. System Capabilities & Overview Card (Clean 2x2 grid without bulky subtext)
        about_card = QFrame()
        about_card.setProperty("role", "card")
        about_layout = QVBoxLayout(about_card)
        about_layout.setContentsMargins(18, 12, 18, 12)
        about_layout.setSpacing(8)

        about_layout.addWidget(_eyebrow("Made to stay with you"))

        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(8)

        def _make_about_chip(icon: str, title: str) -> QWidget:
            chip = QWidget()
            row = QHBoxLayout(chip)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            icon_badge = QLabel(icon)
            icon_badge.setFixedSize(24, 24)
            icon_badge.setAlignment(Qt.AlignCenter)
            icon_badge.setStyleSheet(
                "background-color: #FAF6EF; border: 1.5px solid #000000; "
                "border-right: 2.5px solid #000000; border-bottom: 2.5px solid #000000; "
                "border-radius: 3px; font-size: 12px;"
            )
            t_lbl = QLabel(title)
            t_lbl.setStyleSheet(f"font-family: {FONT_FAMILY}; font-size: 13px; font-weight: 500; color: #1A1A1A;")
            row.addWidget(icon_badge)
            row.addWidget(t_lbl, 1)
            return chip

        grid.addWidget(_make_about_chip("01", "Offline speech recognition"), 0, 0)
        grid.addWidget(_make_about_chip("02", "Local text polishing"), 0, 1)
        grid.addWidget(_make_about_chip("03", "Screen context capture"), 1, 0)
        grid.addWidget(_make_about_chip("04", "Private, with optional anonymous stats"), 1, 1)
        about_layout.addLayout(grid)
        layout.addWidget(about_card)

        # 2. Developer Profile Card
        dev_card = QFrame()
        dev_card.setProperty("role", "card")
        dev_card_layout = QVBoxLayout(dev_card)
        dev_card_layout.setContentsMargins(18, 12, 18, 12)
        dev_card_layout.setSpacing(8)

        dev_card_layout.addWidget(_eyebrow("Creator & community"))

        author_name = QLabel("Made by Pelsynergy")
        author_name.setStyleSheet(f"font-family: {FONT_FAMILY_DISPLAY}; font-size: 28px; font-weight: 400; color: #1A1A1A;")
        dev_card_layout.addWidget(author_name)

        # Social & portfolio link buttons
        links_row = QHBoxLayout()
        links_row.setSpacing(8)

        def _make_link_btn(text: str, url: str) -> QPushButton:
            btn = QPushButton(text)
            btn.setProperty("role", "secondary")
            btn.setStyleSheet(
                f"font-family: {FONT_FAMILY_MONO}; font-size: 11px; font-weight: 700; padding: 7px 12px;"
            )
            btn.clicked.connect(lambda: webbrowser.open(url))
            return btn

        links_row.addWidget(_make_link_btn("Portfolio ↗", "https://pelsynergy.framer.website/"))
        links_row.addWidget(_make_link_btn("LinkedIn ↗", "https://www.linkedin.com/in/pranav-kumar-95708723b/"))
        links_row.addWidget(_make_link_btn("GitHub ↗", "https://github.com/Pelsynergy07/FlowState"))
        links_row.addStretch(1)
        dev_card_layout.addLayout(links_row)

        layout.addWidget(dev_card)

        # 3. Release & Updates Card
        update_card = QFrame()
        update_card.setProperty("role", "card")
        update_card_layout = QVBoxLayout(update_card)
        update_card_layout.setContentsMargins(18, 12, 18, 12)
        update_card_layout.setSpacing(8)

        update_card_layout.addWidget(_eyebrow("Version & updates"))

        ver_row = QHBoxLayout()
        ver_lbl = QLabel(f"FlowState v{__version__} // {platform.build_label()}")
        ver_lbl.setStyleSheet(f"font-family: {FONT_FAMILY_MONO}; font-size: 12px; font-weight: 800; color: #000000;")
        ver_row.addWidget(ver_lbl, 1)

        self._check_update_btn = QPushButton("CHECK FOR UPDATES")
        self._check_update_btn.setProperty("role", "secondary")
        self._check_update_btn.setStyleSheet(
            f"font-family: {FONT_FAMILY_MONO}; font-size: 10px; font-weight: 900; padding: 5px 12px;"
        )
        self._check_update_btn.clicked.connect(self._manual_check_updates)
        ver_row.addWidget(self._check_update_btn)

        rerun_setup_btn = QPushButton("RUN SETUP AGAIN")
        rerun_setup_btn.setProperty("role", "secondary")
        rerun_setup_btn.setStyleSheet(
            f"font-family: {FONT_FAMILY_MONO}; font-size: 10px; font-weight: 900; padding: 5px 12px;"
        )
        rerun_setup_btn.clicked.connect(self._rerun_setup)
        ver_row.addWidget(rerun_setup_btn)
        update_card_layout.addLayout(ver_row)

        # Status text & Install button container
        self._update_status_lbl = QLabel("Ready to check for updates.")
        self._update_status_lbl.setProperty("role", "muted")
        update_card_layout.addWidget(self._update_status_lbl)

        self._update_action_box = QFrame()
        self._update_action_box.setStyleSheet(
            """
            QFrame {
                background-color: #000000;
                border: 2px solid #000000;
            }
            QLabel {
                color: #FFFFFF;
                background-color: transparent;
            }
            """
        )
        act_layout = QHBoxLayout(self._update_action_box)
        act_layout.setContentsMargins(16, 12, 16, 12)
        act_layout.setSpacing(12)

        self._update_banner_lbl = QLabel("NEW VERSION AVAILABLE!")
        self._update_banner_lbl.setStyleSheet(
            f"font-family: {FONT_FAMILY_MONO}; font-size: 11px; font-weight: 900; color: #FFFFFF; background-color: transparent;"
        )
        act_layout.addWidget(self._update_banner_lbl, 1)

        self._update_now_btn = QPushButton("INSTALL UPDATE NOW →")
        self._update_now_btn.setStyleSheet(
            f"""
            QPushButton {{
                background-color: #FFFFFF;
                color: #000000;
                border: 2px solid #000000;
                border-radius: 0px;
                font-family: {FONT_FAMILY_MONO};
                font-size: 10px;
                font-weight: 900;
                padding: 6px 14px;
            }}
            QPushButton:hover {{
                background-color: #EEEEEE;
            }}
            """
        )
        self._update_now_btn.clicked.connect(self._trigger_update_install)
        act_layout.addWidget(self._update_now_btn)

        self._update_action_box.hide()
        update_card_layout.addWidget(self._update_action_box)

        layout.addWidget(update_card)

        # Populate initial status
        if self._update_info is not None:
            self.set_update_info(self._update_info)

        layout.addStretch(1)
        return page

    def set_update_info(self, info: UpdateInfo | None) -> None:
        self._update_info = info
        if hasattr(self, "_version_badge"):
            if info is None:
                self._version_badge.setText(f"v{__version__} // {platform.badge_label()}")
                self._version_badge.setColors(LIME, "#121212")
                if hasattr(self, "_header_download_btn"):
                    self._header_download_btn.hide()
            else:
                self._version_badge.setText(f"UPDATE AVAILABLE // v{info.version}")
                self._version_badge.setColors("#D8FF3E", "#000000")
                if hasattr(self, "_header_download_btn"):
                    self._header_download_btn.setText(f"DOWNLOAD v{info.version} →")
                    self._header_download_btn.show()

        if not hasattr(self, "_update_status_lbl"):
            return
        if info is None:
            self._update_status_lbl.setText(f"FlowState is up to date (v{__version__}).")
            self._update_action_box.hide()
        else:
            self._update_status_lbl.setText(f"Release v{info.version} is ready for installation.")
            self._update_banner_lbl.setText(f"✦ UPDATE READY: v{info.version}")
            self._update_action_box.show()

    def _manual_check_updates(self) -> None:
        if self._update_check_running:
            return
        self._update_check_running = True
        self._check_update_btn.setEnabled(False)
        self._check_update_btn.setText("CHECKING...")
        self._update_status_lbl.setText("Connecting to GitHub Releases...")

        check_for_update_async(self._update_signals, force=True)

    @Slot(object)
    def _on_update_checked(self, info: UpdateInfo | None) -> None:
        self._update_check_running = False
        self._check_update_btn.setEnabled(True)
        self._check_update_btn.setText("CHECK FOR UPDATES")
        self.set_update_info(info)
        self.update_checked.emit(info)

    @Slot(str)
    def _on_update_failed(self, message: str) -> None:
        self._update_check_running = False
        self._check_update_btn.setEnabled(True)
        self._check_update_btn.setText("TRY AGAIN")
        self._update_status_lbl.setText(message)

    def _trigger_update_install(self) -> None:
        if self._update_info and self._on_update_requested:
            self.accept()
            self._on_update_requested(self._update_info)

    # -- Save --------------------------------------------------------
    def _save(self) -> None:
        cfg = self.config_store.config

        new_toggle = self.toggle_edit.text().strip() or cfg.shortcuts.toggle
        new_ptt = self.ptt_edit.text().strip() or cfg.shortcuts.push_to_talk
        if bindings_conflict(new_toggle, new_ptt):
            QMessageBox.warning(
                self,
                "FlowState",
                f"Toggle ({new_toggle!r}) and push-to-talk ({new_ptt!r}) can't share "
                "all their keys. A quick tap of the toggle shortcut would be read as "
                "push-to-talk instead, so the toggle would seem to do nothing. Pick "
                "keys that don't overlap -- e.g. alt_r for push-to-talk.",
            )
            return

        cfg.general.microphone_device = self.mic_combo.currentData()
        if cfg.general.launch_at_login != self.launch_at_login.isChecked():
            set_launch_at_login(self.launch_at_login.isChecked())
        cfg.general.launch_at_login = self.launch_at_login.isChecked()
        cfg.general.sound_cues = self.sound_cues.isChecked()

        cfg.shortcuts.toggle = new_toggle
        cfg.shortcuts.push_to_talk = new_ptt

        cfg.model.compute_device = self.device_combo.currentText()
        model_changed = False
        if self.asr_model_combo is not None:
            chosen = self.asr_model_combo.currentData()
            model_changed = chosen != cfg.model.asr_model_id
            cfg.model.asr_model_id = chosen

        cfg.cleanup.vocabulary_enabled = self.vocab_check.isChecked()
        cfg.cleanup.grammar_enabled = self.grammar_check.isChecked()

        cfg.capture.mode = self.capture_mode.currentData() or "drag"
        cfg.capture.sensitivity = self.sensitivity_slider.value() / 100.0

        self.config_store.save()
        if self._on_applied:
            self._on_applied()
        self.accept()
        if model_changed:
            reply = QMessageBox.question(
                None, "FlowState",
                "The new speech model is used after FlowState restarts. Restart now?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
            if reply == QMessageBox.Yes:
                self._restart_app()
