from __future__ import annotations

import logging

from PySide6.QtCore import QObject, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QPushButton,
    QScrollArea,
    QSystemTrayIcon,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..constants import APP_NAME, APP_VERSION, MAX_CONTROLLERS, PROFILE_DIR
from ..engine.auto_profile import AutoProfileManager
from ..engine.cemuhook_server import CemuHookServer
from ..engine.multi_device_manager import MultiDeviceManager
from ..resource_paths import resource_path
from .auto_profiles_tab import AutoProfilesTab
from .controller_tab import ProfileTabWidget
from .controllers_table import ControllersTableWidget
from .osd_overlay import OSDOverlay
from .styles import get_stylesheet

logger = logging.getLogger(__name__)


class _LogEmitter(QObject):
    message = Signal(str)


class QtLogHandler(logging.Handler):
    """Forwards logging records to a Qt signal (thread-safe)."""

    def __init__(self):
        super().__init__()
        self.emitter = _LogEmitter()
        self.setFormatter(logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S"
        ))

    def emit(self, record):
        try:
            self.emitter.message.emit(self.format(record))
        except Exception:
            pass


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.setMinimumSize(980, 660)
        self.setStyleSheet(get_stylesheet())
        icon_path = resource_path("assets", "icon.png")
        if icon_path.is_file():
            self.setWindowIcon(QIcon(str(icon_path)))
        self._settings = QSettings("DS4Linux", "DS4Linux")

        self._multi_manager = MultiDeviceManager(max_slots=MAX_CONTROLLERS)
        self._auto_profile = AutoProfileManager(self._multi_manager._profile_manager)
        self._dsu_server = CemuHookServer()
        self._log_handler: QtLogHandler | None = None
        self._tray: QSystemTrayIcon | None = None
        self._osd = OSDOverlay()
        self._connected_count = 0
        self._battery_slots: dict[int, int] = {}

        self._setup_ui()
        self._setup_tray()
        self._connect_signals()
        self._install_log_handler()
        self._update_status()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _setup_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(10, 10, 10, 8)
        main_layout.setSpacing(8)

        header = QHBoxLayout()
        title = QLabel(f"{APP_NAME}")
        title.setStyleSheet("font-size: 18px; font-weight: bold; color: #ffffff;")
        header.addWidget(title)
        version = QLabel(f"v{APP_VERSION}")
        version.setObjectName("dimLabel")
        header.addWidget(version)
        header.addStretch()
        self.status_chip = QLabel("Nenhum controle conectado")
        self.status_chip.setObjectName("dimLabel")
        header.addWidget(self.status_chip)
        main_layout.addLayout(header)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        main_layout.addWidget(self.tabs, 1)

        self._controllers_table = ControllersTableWidget(self._multi_manager)
        self.tabs.addTab(self._controllers_table, "Controles")

        self._profiles_tab = QTabWidget()
        self._profiles_tab.setDocumentMode(True)
        profile_hint = QLabel("Selecione um controle na aba Controles e clique em Editar para configurar o perfil.\n"
                              "Para jogos que exigem XInput, escolha a saída Xbox 360.")
        profile_hint.setAlignment(Qt.AlignCenter)
        profile_hint.setWordWrap(True)
        self._profiles_tab.addTab(profile_hint, "Como configurar")
        self.tabs.addTab(self._profiles_tab, "Perfil")

        self.tabs.addTab(AutoProfilesTab(self._auto_profile), "Auto Perfis")
        self.tabs.addTab(self._build_settings_tab(), "Configurações")

        log_page = QWidget()
        log_layout = QVBoxLayout(log_page)
        log_layout.setContentsMargins(12, 12, 12, 12)
        log_header = QHBoxLayout()
        log_title = QLabel("Diagnóstico do aplicativo")
        log_title.setObjectName("sectionTitle")
        log_header.addWidget(log_title)
        log_header.addStretch()
        copy_log = QPushButton("Copiar log")
        copy_log.clicked.connect(self._copy_log)
        log_header.addWidget(copy_log)
        clear_log = QPushButton("Limpar tela")
        clear_log.clicked.connect(self._log_text_clear)
        log_header.addWidget(clear_log)
        log_layout.addLayout(log_header)
        self._log_text = QTextEdit()
        self._log_text.setReadOnly(True)
        self._log_text.setPlaceholderText("Os eventos do controle e do aplicativo aparecerão aqui.")
        log_layout.addWidget(self._log_text)
        self.tabs.addTab(log_page, "Log")

        self.statusBar().showMessage("Pronto")

    def _build_settings_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)

        about = QGroupBox("Sobre")
        about_form = QFormLayout(about)
        about_form.addRow("Aplicativo:", QLabel(f"{APP_NAME} v{APP_VERSION}"))
        about_form.addRow("Driver:", QLabel("udev + uinput (sem root)"))
        about_form.addRow("Emulação:", QLabel("Xbox 360 / PlayStation 4"))

        setup = QGroupBox("Sistema")
        setup_layout = QVBoxLayout(setup)
        self.udev_status = QLabel()
        setup_layout.addWidget(self.udev_status)
        buttons = QHBoxLayout()
        self.check_btn = QPushButton("Verificar de novo")
        self.check_btn.clicked.connect(self._refresh_system_status)
        buttons.addWidget(self.check_btn)
        self.install_btn = QPushButton("Reparar instalação manual...")
        self.install_btn.clicked.connect(self._run_setup_dialog)
        buttons.addWidget(self.install_btn)
        buttons.addStretch()
        setup_layout.addLayout(buttons)
        layout.addWidget(setup)

        folders = QGroupBox("Pastas")
        folders_layout = QHBoxLayout(folders)
        open_profiles = QPushButton("Abrir pasta de perfis")
        open_profiles.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(PROFILE_DIR)))
        )
        folders_layout.addWidget(open_profiles)
        folders_layout.addStretch()
        layout.addWidget(folders)

        tray_group = QGroupBox("Bandeja")
        tray_layout = QVBoxLayout(tray_group)
        self.close_to_tray_cb = QCheckBox("Fechar a janela minimiza para a bandeja")
        self.close_to_tray_cb.setChecked(
            self._settings.value("close_to_tray", True, type=bool)
        )
        self.close_to_tray_cb.toggled.connect(
            lambda v: self._settings.setValue("close_to_tray", v)
        )
        tray_layout.addWidget(self.close_to_tray_cb)
        layout.addWidget(tray_group)

        layout.addWidget(about)

        layout.addStretch()
        self._refresh_system_status()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidget(page)
        return scroll

    # ------------------------------------------------------------------
    def _setup_tray(self):
        icon_path = resource_path("assets", "icon.png")
        icon = QIcon(str(icon_path)) if icon_path.exists() else self.windowIcon()
        if icon.isNull():
            pixmap = QPixmap(64, 64)
            pixmap.fill(Qt.transparent)
            icon = QIcon(pixmap)

        self._tray = QSystemTrayIcon(icon, self)
        self._tray.setToolTip(f"{APP_NAME} — controle virtual ativo")

        menu = QMenu()
        show_action = QAction("Abrir", self)
        show_action.triggered.connect(self.show_normal)
        menu.addAction(show_action)
        quit_action = QAction("Sair", self)
        quit_action.triggered.connect(self._quit)
        menu.addAction(quit_action)

        self._tray.setContextMenu(menu)
        self._tray.activated.connect(
            lambda reason: self.show_normal() if reason == QSystemTrayIcon.Trigger else None
        )
        if QSystemTrayIcon.isSystemTrayAvailable():
            self._tray.show()

    def _install_log_handler(self):
        self._log_handler = QtLogHandler()
        self._log_handler.emitter.message.connect(self._append_log)
        logging.getLogger().addHandler(self._log_handler)

    def _append_log(self, text: str):
        self._log_text.append(text)
        # Keep the widget light
        if self._log_text.document().blockCount() > 800:
            self._log_text.clear()

    def _copy_log(self):
        QApplication.clipboard().setText(self._log_text.toPlainText())
        self.statusBar().showMessage("Log copiado", 3000)

    def _log_text_clear(self):
        self._log_text.clear()
        self.statusBar().showMessage("Log limpo", 3000)

    # ------------------------------------------------------------------
    def _connect_signals(self):
        self._controllers_table.controller_edit.connect(self._on_controller_edit)
        self._controllers_table.profile_changed_signal.connect(lambda *_: self._update_status())
        self._multi_manager.device_connected_signal.connect(self._on_devices_changed)
        self._multi_manager.device_disconnected_signal.connect(self._on_devices_changed)
        # Auto-profile: apply the profile bound to the foreground game on ALL
        # connected controllers (DS4Windows profile_apply_requested behavior).
        self._auto_profile.profile_apply_requested.connect(self._on_auto_profile_apply)
        self._auto_profile.log_message.connect(self._append_log)
        self._auto_profile.start()

        # Battery OSD: one timer per connected slot polls battery_update.
        self._battery_timer = QTimer(self)
        self._battery_timer.setInterval(60_000)  # 1 min
        self._battery_timer.timeout.connect(self._poll_battery)
        self._battery_timer.start()

        # CemuHook DSU motion server (emulators on UDP 26760).
        self._dsu_server.set_rumble_handler(self._on_dsu_rumble)
        if not self._dsu_server.start():
            logger.warning("DSU motion server unavailable (port in use?)")
        self._sync_dsu_providers()

    def _sync_dsu_providers(self):
        """Keep the DSU server's slot table in step with connected controllers."""
        for slot in self._multi_manager.get_all_slots():
            self._dsu_server.set_provider(
                slot.slot_id, slot.motion_provider if slot.is_connected else None
            )

    def _on_dsu_rumble(self, slot_id: int, motor: int, intensity: int):
        """Route rumble from a DSU client to the physical controller."""
        slot = self._multi_manager.get_slot(slot_id)
        if slot is not None and slot.is_connected:
            slot.set_external_rumble(motor, intensity)

    def _on_devices_changed(self, *args):
        was_connected = self._connected_count
        self._update_status()
        self._sync_dsu_providers()
        self._auto_profile.invalidate()
        # Drop battery baselines for slots that are no longer connected so a
        # reconnect starts from the current level instead of a stale one.
        connected_ids = {s.slot_id for s in self._multi_manager.get_all_slots()
                         if s.is_connected}
        for stale in [sid for sid in self._battery_slots if sid not in connected_ids]:
            del self._battery_slots[stale]
        if self._connected_count > was_connected:
            self._osd.notify("Controle conectado", level="info")
        elif self._connected_count < was_connected:
            self._osd.notify("Controle desconectado", level="warn")

    def _notify_battery(self, slot_id: int, level: int):
        if level <= 20:
            lvl = "low"
            text = f"Controle {slot_id + 1}: bateria baixa ({level}%)"
        elif level <= 50:
            lvl = "warn"
            text = f"Controle {slot_id + 1}: bateria {level}%"
        else:
            lvl = "info"
            text = f"Controle {slot_id + 1}: bateria {level}%"
        self._osd.notify(text, level=lvl)

    def _update_status(self):
        connected = [s for s in self._multi_manager.get_all_slots() if s.is_connected]
        self._connected_count = len(connected)
        if connected:
            text = f"{len(connected)} controle(s) conectado(s)"
            outputs = sorted({
                "Xbox 360" if s.profile.device_type.value == "xbox" else "PlayStation 4"
                for s in connected if s.profile is not None
            })
            output_text = ", ".join(outputs) or "desconhecida"
            self.status_chip.setText(f"● {text} · saída: {output_text}")
            self.status_chip.setToolTip(
                "O controle físico é DualShock 4. A saída virtual é o tipo recebido pelo jogo."
            )
            self.status_chip.setStyleSheet("color:#6bff6b; font-weight:bold;")
            self.statusBar().showMessage(f"{text} · saída virtual: {output_text}")
        else:
            self.status_chip.setText("○ Nenhum controle conectado")
            self.status_chip.setStyleSheet("color:#8a8fa3;")
            self.statusBar().showMessage("Aguardando controle...")

    def _refresh_system_status(self):
        try:
            from ..engine.system_checker import is_module_loaded, is_udev_rules_installed
            rules_ok = is_udev_rules_installed()
            module_ok = is_module_loaded()
        except Exception:
            rules_ok = module_ok = False
        rules_status = "✔ instaladas" if rules_ok else "⚠ ausentes ou substituídas"
        module_status = "✔ carregado" if module_ok else "será carregado ao conectar o controle"
        self.udev_status.setText(f"Regras udev: {rules_status}    Driver hid-playstation: {module_status}")
        self.udev_status.setStyleSheet(
            "color:#6bff6b;" if rules_ok else "color:#ffb454;"
        )

    def _run_setup_dialog(self):
        from .setup_dialog import SetupDialog
        dlg = SetupDialog(self)
        dlg.exec()
        self._refresh_system_status()

    # ------------------------------------------------------------------
    def _on_controller_edit(self, slot_id: int):
        logger.info("Opening profile editor for slot %s", slot_id)
        slot = self._multi_manager.get_slot(slot_id)
        if not slot:
            logger.warning("Slot %s not found", slot_id)
            return

        # Drop previous editor(s). removeTab alone only hides the widget:
        # each "edit controller" click would leak one widget plus one
        # worker.raw_event connection (closeEvent never fires for tab
        # children), so release + destroy explicitly.
        while self._profiles_tab.count() > 0:
            old = self._profiles_tab.widget(0)
            self._profiles_tab.removeTab(0)
            if old is not None:
                if hasattr(old, "cleanup"):
                    old.cleanup()
                old.deleteLater()

        profile_tab = ProfileTabWidget(
            slot_id, slot, self._multi_manager._profile_manager
        )
        profile_tab.save_requested.connect(self._on_profile_saved)
        profile_tab.profile_saved.connect(self._on_profile_saved)
        self._profiles_tab.addTab(profile_tab, f"Controle {slot_id + 1}")
        self.tabs.setCurrentWidget(self._profiles_tab)

    def _on_profile_saved(self):
        self._controllers_table.refresh()
        self._update_status()

    def _on_auto_profile_apply(self, profile_name: str):
        try:
            has_connected_slots = bool(self._multi_manager.get_connected_slots())
            applied = (
                self._multi_manager.apply_profile_to_all(profile_name)
                if has_connected_slots
                else profile_name.casefold()
                in {name.casefold() for name in self._multi_manager._profile_manager.list_profiles()}
            )
            self._auto_profile.report_profile_application(profile_name, applied)
            if applied:
                self._controllers_table.refresh()
                self._update_status()
                self._osd.notify(f"Perfil: {profile_name}", level="info")
            else:
                logger.warning("Auto-profile '%s' was not applied to any controller", profile_name)
        except Exception:
            self._auto_profile.report_profile_application(profile_name, False)
            logger.exception("Auto-profile apply failed for '%s'", profile_name)

    def _poll_battery(self):
        """Poll each connected slot's battery and notify on change/low level."""
        for slot in self._multi_manager.get_connected_slots():
            sid = slot.slot_id
            prev = self._battery_slots.get(sid)
            try:
                slot.refresh_battery()
                level = slot.battery_level
            except Exception:
                continue
            if level is None:
                continue  # unknown
            if prev is None:
                self._battery_slots[sid] = level
                continue  # first reading: baseline, no toast
            if level != prev:
                self._battery_slots[sid] = level
                self._notify_battery(sid, level)

    # ------------------------------------------------------------------
    def show_normal(self):
        self.show()
        self.raise_()
        self.activateWindow()

    def _quit(self):
        self.cleanup()
        from PySide6.QtWidgets import QApplication
        QApplication.instance().quit()

    def cleanup(self):
        if hasattr(self, "_battery_timer"):
            self._battery_timer.stop()
        self._dsu_server.stop()
        # Stop the auto-profile detection timer/thread; otherwise it keeps
        # running (and logging) after the window is gone.
        try:
            self._auto_profile.stop()
        except Exception:
            logger.debug("auto-profile stop failed", exc_info=True)
        if self._log_handler is not None:
            logging.getLogger().removeHandler(self._log_handler)
            self._log_handler = None
        if self._tray is not None:
            self._tray.hide()
        try:
            self._multi_manager.cleanup()
        except Exception:
            logger.debug("cleanup failed", exc_info=True)

    def closeEvent(self, event):
        close_to_tray = self._settings.value("close_to_tray", True, type=bool)
        if close_to_tray and self._tray is not None and self._tray.isVisible():
            event.ignore()
            self.hide()
            self._tray.showMessage(
                APP_NAME,
                "Continuo rodando na bandeja para manter o controle virtual ativo.",
                QSystemTrayIcon.Information,
                3000,
            )
            return
        self.cleanup()
        super().closeEvent(event)
