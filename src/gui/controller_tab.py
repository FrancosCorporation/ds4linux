from __future__ import annotations

import copy
import logging
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..config.profile_manager import ProfileManager, sanitize_profile_name
from ..constants import DS4_TO_PS4_BTN_MAP, DS4_TO_XBOX_BTN_MAP, DS4Btn
from ..engine import evdev_io
from ..engine.input_mapper import AxisConfig, ProfileConfig, TriggerConfig
from ..engine.virtual_device import VirtualDeviceType as VDT
from .color_dialog import ColorDialog
from .mapping_tab import MappingTabWidget, physical_name, target_name
from .styles import get_stylesheet

logger = logging.getLogger(__name__)

LED_PRESETS = [
    ("Ciano", (0, 212, 170)),
    ("Azul", (0, 90, 255)),
    ("Roxo", (150, 60, 255)),
    ("Rosa", (255, 60, 150)),
    ("Vermelho", (255, 40, 40)),
    ("Verde", (40, 220, 90)),
    ("Laranja", (255, 140, 0)),
    ("Branco", (255, 255, 255)),
]


class _ScrollPage(QScrollArea):
    """Scrollable page used inside the profile editor tabs."""

    def __init__(self, content: QWidget):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setWidget(content)


class ProfileEditorWindow(QWidget):
    """DS4Windows-style per-controller profile editor.

    Layout::

        Perfil: [nome]  [Salvar] [Cancelar]   [Emular: Xbox/PS4]
        ┌ Controles | Leituras ┐ ┌ Eixos | Lightbar | Gyro | Outros ┐
        │  imagem + mapeamentos│ │  configurações avançadas          │
        └──────────────────────┘ └───────────────────────────────────┘
        Controle 1 usando o perfil "X"                          [Parar]
    """

    save_requested = Signal()
    profile_saved = Signal(str)

    def __init__(self, slot_id: int, slot, profile_manager, parent=None):
        super().__init__(parent)
        self.slot_id = slot_id
        self.slot = slot
        self.profile_manager = profile_manager or ProfileManager()
        self._current_profile: ProfileConfig | None = None
        self._settings = QSettings("DS4Linux", "DS4Linux")
        # Instance state (was a class attribute: mutable state on the class
        # is shared until first write — code smell).
        self._hat_x = 0
        self._hat_y = 0
        self._raw_stick_values: dict[int, int] = {}
        self._calibration_limits: dict[int, tuple[float, float]] | None = None
        self._captured_range: dict[int, tuple[float, float]] = {}
        self._range_timer = QTimer(self)
        self._range_timer.setSingleShot(True)
        self._range_timer.timeout.connect(self._finish_range_calibration)
        self._trace_mapping_text = "Mapeamento: aguardando entrada"
        self.setStyleSheet(get_stylesheet())

        self._setup_ui()
        self._connect_signals()
        self._load_current_profile()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _setup_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 10)
        root.setSpacing(10)

        # ---------------- header ----------------
        header = QVBoxLayout()
        header.setSpacing(8)

        profile_row = QHBoxLayout()
        profile_row.addWidget(QLabel("Perfil:"))
        self.profile_name_edit = QLineEdit()
        self.profile_name_edit.setPlaceholderText("Nome do perfil...")
        self.profile_name_edit.setMinimumWidth(180)
        self.profile_name_edit.setAccessibleName("Nome do perfil")
        profile_row.addWidget(self.profile_name_edit)

        self.save_btn = QPushButton("Salvar")
        self.save_btn.setObjectName("primaryButton")
        self.save_btn.clicked.connect(self._save_profile)
        profile_row.addWidget(self.save_btn)

        self.cancel_btn = QPushButton("Cancelar")
        self.cancel_btn.clicked.connect(self._cancel_profile)
        profile_row.addWidget(self.cancel_btn)

        profile_row.addSpacing(12)
        profile_row.addWidget(QLabel("Emular:"))
        self.device_type_combo = QComboBox()
        self.device_type_combo.addItem("Xbox 360", VDT.XBOX)
        self.device_type_combo.addItem("PlayStation 4", VDT.PS4)
        self.device_type_combo.setAccessibleName("Tipo do controle virtual")
        profile_row.addWidget(self.device_type_combo)
        profile_row.addStretch()
        header.addLayout(profile_row)

        self.output_hint = QLabel()
        self.output_hint.setObjectName("dimLabel")
        self.output_hint.setWordWrap(True)
        header.addWidget(self.output_hint)

        options_row = QHBoxLayout()
        options_row.addStretch()

        self.export_btn = QPushButton("Exportar...")
        self.export_btn.setToolTip("Salvar este perfil como arquivo .ds4profile compartilhável")
        self.export_btn.clicked.connect(self._export_profile)
        options_row.addWidget(self.export_btn)

        self.import_btn = QPushButton("Importar...")
        self.import_btn.setToolTip("Carregar um perfil de um arquivo .ds4profile")
        self.import_btn.clicked.connect(self._import_profile)
        options_row.addWidget(self.import_btn)

        self.keep_size_cb = QCheckBox("Manter o tamanho da janela ao fechar")
        options_row.addWidget(self.keep_size_cb)
        header.addLayout(options_row)
        root.addLayout(header)

        # ---------------- body ----------------
        body_widget = QWidget()
        body = QHBoxLayout(body_widget)
        body.setSpacing(12)

        self.left_tabs = QTabWidget()
        self.left_tabs.setDocumentMode(True)
        self.left_tabs.setAccessibleName("Controles e leituras físicas")
        self.left_tabs.addTab(self._build_controls_tab(), "Controles")
        self.left_tabs.addTab(self._build_readings_tab(), "Leituras")
        body.addWidget(self.left_tabs, 3)

        self.right_tabs = QTabWidget()
        self.right_tabs.setDocumentMode(True)
        self.right_tabs.setAccessibleName("Configuração do perfil")
        self.right_tabs.addTab(_ScrollPage(self._build_axis_tab()), "Eixos")
        self.right_tabs.addTab(_ScrollPage(self._build_lightbar_tab()), "Lightbar")
        self.right_tabs.addTab(_ScrollPage(self._build_gyro_tab()), "Gyro")
        self.right_tabs.addTab(_ScrollPage(self._build_other_tab()), "Outros")
        body.addWidget(self.right_tabs, 2)

        self.body_scroll = QScrollArea()
        self.body_scroll.setObjectName("profileEditorBodyScroll")
        self.body_scroll.setWidgetResizable(True)
        self.body_scroll.setFrameShape(QFrame.NoFrame)
        self.body_scroll.setMinimumSize(0, 0)
        self.body_scroll.setWidget(body_widget)
        root.addWidget(self.body_scroll, 1)
        QApplication.instance().installEventFilter(self)

        # ---------------- footer ----------------
        footer = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setObjectName("dimLabel")
        footer.addWidget(self.status_label)
        footer.addStretch()
        self.stop_btn = QPushButton("Parar")
        self.stop_btn.setObjectName("dangerButton")
        self.stop_btn.setAccessibleName("Parar ou retomar a emulação do controle")
        self.stop_btn.setToolTip("Interromper a emulação deste controle")
        self.stop_btn.clicked.connect(self._stop_controller)
        footer.addWidget(self.stop_btn)
        root.addLayout(footer)

    # ------------------------------------------------------------------
    def _build_controls_tab(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(12)

        self.mapping_tab = MappingTabWidget(worker=self.slot.worker if self.slot is not None else None)
        layout.addWidget(self.mapping_tab, 3)

        side = QVBoxLayout()
        side.setSpacing(10)

        dpad_group = QGroupBox("Saída do D-Pad")
        dpad_form = QFormLayout(dpad_group)
        self.dpad_output_mode = QComboBox()
        self.dpad_output_mode.addItem("HAT (padrão)", "hat")
        self.dpad_output_mode.addItem("Botões direcionais", "buttons")
        self.dpad_output_mode.setToolTip(
            "Use Botões direcionais se o jogo não reconhecer o D-Pad no modo HAT."
        )
        dpad_form.addRow("Formato:", self.dpad_output_mode)
        side.addWidget(dpad_group)

        touchpad_group = QGroupBox("Touchpad")
        touchpad_form = QFormLayout(touchpad_group)
        touchpad_form.setSpacing(8)
        self.touchpad_mode = QComboBox()
        self.touchpad_mode.addItem("Desativado", "off")
        self.touchpad_mode.addItem("Mouse, taps e rolagem", "mouse")
        self.touchpad_mode.addItem("Taps e rolagem", "gestures")
        touchpad_form.addRow("Modo:", self.touchpad_mode)
        self.touchpad_jitter = QDoubleSpinBox()
        self.touchpad_jitter.setRange(0.0, 1.0)
        self.touchpad_jitter.setSingleStep(0.05)
        self.touchpad_jitter.setDecimals(2)
        touchpad_form.addRow("Jitter:", self.touchpad_jitter)
        side.addWidget(touchpad_group)
        touchpad_notice = QLabel("Um dedo: mover e tocar para clique esquerdo. Dois dedos: tocar para clique direito ou deslizar para rolar. Requer acesso HID ao controle.")
        touchpad_notice.setWordWrap(True)
        touchpad_notice.setObjectName("dimLabel")
        side.addWidget(touchpad_notice)

        rumble_group = QGroupBox("Vibração")
        rumble_form = QFormLayout(rumble_group)
        rumble_form.setSpacing(8)
        self.rumble_enable = QCheckBox("Habilitar vibração")
        self.rumble_enable.setChecked(True)
        self.rumble_enable.setEnabled(False)
        self.rumble_enable.setToolTip(
            "O encaminhamento de vibração funciona; esta opção ainda não controla o motor."
        )
        rumble_form.addRow(self.rumble_enable)
        self.rumble_intensity = QSpinBox()
        self.rumble_intensity.setRange(0, 100)
        self.rumble_intensity.setValue(100)
        self.rumble_intensity.setSuffix(" %")
        self.rumble_intensity.setEnabled(False)
        self.rumble_intensity.setToolTip("A intensidade configurável ainda não é aplicada ao perfil.")
        rumble_form.addRow("Intensidade:", self.rumble_intensity)
        self.rumble_test_btn = QPushButton("Testar vibração")
        self.rumble_test_btn.clicked.connect(self._test_rumble)
        rumble_form.addRow(self.rumble_test_btn)
        rumble_notice = QLabel(
            "A vibração recebida do jogo é encaminhada; habilitação e intensidade configuráveis estão indisponíveis."
        )
        rumble_notice.setWordWrap(True)
        rumble_notice.setObjectName("dimLabel")
        rumble_form.addRow(rumble_notice)
        side.addWidget(rumble_group)

        side.addStretch()
        layout.addLayout(side, 2)
        return page

    # ------------------------------------------------------------------
    def _build_readings_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        info = QLabel("Pressione botões e mova os analógicos para conferir a leitura ao vivo.")
        info.setObjectName("dimLabel")
        info.setWordWrap(True)
        layout.addWidget(info)

        sticks_group = QGroupBox("Analógicos")
        sticks = QFormLayout(sticks_group)
        sticks.setSpacing(8)

        def make_bar(lo, hi):
            bar = QProgressBar()
            bar.setRange(lo, hi)
            bar.setValue(0)
            bar.setTextVisible(False)
            bar.setFixedHeight(14)
            return bar

        self.ls_x_bar = make_bar(-32768, 32767)
        self.ls_y_bar = make_bar(-32768, 32767)
        self.rs_x_bar = make_bar(-32768, 32767)
        self.rs_y_bar = make_bar(-32768, 32767)
        sticks.addRow("LS X:", self.ls_x_bar)
        sticks.addRow("LS Y:", self.ls_y_bar)
        sticks.addRow("RS X:", self.rs_x_bar)
        sticks.addRow("RS Y:", self.rs_y_bar)
        layout.addWidget(sticks_group)

        triggers_group = QGroupBox("Gatilhos (L2 / R2)")
        triggers = QFormLayout(triggers_group)
        triggers.setSpacing(8)
        self.l2_bar = make_bar(0, 255)
        self.r2_bar = make_bar(0, 255)
        triggers.addRow("L2:", self.l2_bar)
        triggers.addRow("R2:", self.r2_bar)
        layout.addWidget(triggers_group)

        buttons_group = QGroupBox("Botões e direcionais")
        grid = QGridLayout(buttons_group)
        grid.setSpacing(6)

        self.btn_states: dict[int, QLabel] = {}
        all_btns = [
            (DS4Btn.SOUTH, "✕"),
            (DS4Btn.EAST, "○"),
            (DS4Btn.NORTH, "△"),
            (DS4Btn.WEST, "□"),
            (DS4Btn.DPAD_UP, "↑"),
            (DS4Btn.DPAD_DOWN, "↓"),
            (DS4Btn.DPAD_LEFT, "←"),
            (DS4Btn.DPAD_RIGHT, "→"),
            (DS4Btn.TL, "L1"),
            (DS4Btn.TR, "R1"),
            (DS4Btn.TL2, "L2"),
            (DS4Btn.TR2, "R2"),
            (DS4Btn.SELECT, "Share"),
            (DS4Btn.START, "Options"),
            (DS4Btn.THUMBL, "L3"),
            (DS4Btn.THUMBR, "R3"),
            (DS4Btn.PS, "PS"),
            (DS4Btn.TOUCHPAD, "Touch"),
        ]
        for i, (code, label) in enumerate(all_btns):
            row, col = divmod(i, 6)
            name = QLabel(label)
            name.setStyleSheet("color:#9aa0b4; font-size:11px;")
            state = QLabel("○")
            state.setAlignment(Qt.AlignCenter)
            state.setStyleSheet("font-size:14px; color:#5a5f73;")
            self.btn_states[code] = state
            grid.addWidget(name, row, col * 2)
            grid.addWidget(state, row, col * 2 + 1)
        layout.addWidget(buttons_group)

        diagnostic_group = QGroupBox("Diagnóstico do fluxo")
        diagnostic_layout = QVBoxLayout(diagnostic_group)
        self.physical_trace = QLabel("Entrada física: aguardando controle")
        self.mapping_trace = QLabel("Mapeamento ativo: —")
        self.virtual_trace = QLabel("Saída virtual: aguardando evento")
        for label in (self.physical_trace, self.mapping_trace, self.virtual_trace):
            label.setWordWrap(True)
            diagnostic_layout.addWidget(label)

        capture_row = QHBoxLayout()
        self.capture_events = QCheckBox("Capturar sequência")
        self.capture_events.setAccessibleName("Ativar captura de eventos físicos e virtuais")
        capture_row.addWidget(self.capture_events)
        self.clear_capture_btn = QPushButton("Limpar")
        self.clear_capture_btn.setAccessibleName("Limpar captura de diagnóstico")
        self.clear_capture_btn.clicked.connect(self._clear_diagnostic_capture)
        capture_row.addWidget(self.clear_capture_btn)
        self.export_capture_btn = QPushButton("Exportar...")
        self.export_capture_btn.setAccessibleName("Exportar captura de diagnóstico")
        self.export_capture_btn.clicked.connect(self._export_diagnostic_capture)
        capture_row.addWidget(self.export_capture_btn)
        diagnostic_layout.addLayout(capture_row)

        self.capture_text = QTextEdit()
        self.capture_text.setReadOnly(True)
        self.capture_text.setPlaceholderText(
            "Ative a captura e pressione botões para registrar a entrada e a saída."
        )
        self.capture_text.document().setMaximumBlockCount(300)
        self.capture_text.setMinimumHeight(70)
        self.capture_text.setMaximumHeight(120)
        diagnostic_layout.addWidget(self.capture_text)
        layout.addWidget(diagnostic_group)

        self.connection_status = QLabel("Conectado: nenhum controle")
        self.connection_status.setStyleSheet("color:#ff6b6b; font-weight:bold;")
        layout.addWidget(self.connection_status)
        layout.addStretch()
        return page

    # ------------------------------------------------------------------
    def _build_axis_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(12)

        sticks_group = QGroupBox("Analógicos (LS / RS)")
        grid = QGridLayout(sticks_group)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(8)
        grid.addWidget(self._header_label(""), 0, 0)
        grid.addWidget(self._header_label("LS"), 0, 1)
        grid.addWidget(self._header_label("RS"), 0, 2)

        self.ls_deadzone = self._double(0.0, 0.99, 0.15)
        self.rs_deadzone = self._double(0.0, 0.99, 0.15)
        self._grid_row(grid, 1, "Dead Zone:", self.ls_deadzone, self.rs_deadzone)

        self.ls_maxzone = self._double(0.1, 1.0, 1.0)
        self.rs_maxzone = self._double(0.1, 1.0, 1.0)
        self._grid_row(grid, 2, "Max Zone:", self.ls_maxzone, self.rs_maxzone)

        self.ls_antideadzone = self._double(0.0, 0.99, 0.0)
        self.rs_antideadzone = self._double(0.0, 0.99, 0.0)
        self._grid_row(grid, 3, "Anti-dead Zone:", self.ls_antideadzone, self.rs_antideadzone)

        self.ls_sensitivity = self._double(0.1, 5.0, 1.0)
        self.rs_sensitivity = self._double(0.1, 5.0, 1.0)
        self._grid_row(grid, 4, "Sensitivity:", self.ls_sensitivity, self.rs_sensitivity)

        self.ls_curve = QComboBox()
        self.rs_curve = QComboBox()
        for combo in (self.ls_curve, self.rs_curve):
            combo.addItems(["Linear", "Exponential", "Quadratic"])
            combo.setMaximumWidth(78)
        self._grid_row(grid, 5, "Output Curve:", self.ls_curve, self.rs_curve)

        self.ls_square = QCheckBox()
        self.rs_square = QCheckBox()
        self._grid_row(grid, 6, "Square Stick:", self.ls_square, self.rs_square)

        self.ls_square_value = self._double(0.0, 50.0, 5.0, suffix=" %")
        self.rs_square_value = self._double(0.0, 50.0, 5.0, suffix=" %")
        self._grid_row(grid, 7, "Square Value:", self.ls_square_value, self.rs_square_value)

        self.ls_rotation = QSpinBox()
        self.rs_rotation = QSpinBox()
        for spin in (self.ls_rotation, self.rs_rotation):
            spin.setRange(-180, 180)
            spin.setSuffix(" °")
        self._grid_row(grid, 8, "Rotation:", self.ls_rotation, self.rs_rotation)

        self.ls_inverted = QCheckBox()
        self.rs_inverted = QCheckBox()
        self._grid_row(grid, 9, "Invertido:", self.ls_inverted, self.rs_inverted)
        self.ls_center_x = self._double(-0.3, 0.3, 0.0)
        self.rs_center_x = self._double(-0.3, 0.3, 0.0)
        self._grid_row(grid, 10, "Centro X:", self.ls_center_x, self.rs_center_x)
        self.ls_center_y = self._double(-0.3, 0.3, 0.0)
        self.rs_center_y = self._double(-0.3, 0.3, 0.0)
        self._grid_row(grid, 11, "Centro Y:", self.ls_center_y, self.rs_center_y)
        layout.addWidget(sticks_group)

        center_row = QHBoxLayout()
        calibrate_button = QPushButton("Capturar centro dos analógicos")
        calibrate_button.setToolTip("Solte os dois analógicos e clique para usar a posição atual como centro. Salve o perfil para aplicar.")
        calibrate_button.clicked.connect(self._capture_stick_centers)
        center_row.addWidget(calibrate_button)
        layout.addLayout(center_row)
        self.center_status = QLabel("Solte os analógicos antes de calibrar.")
        self.center_status.setWordWrap(True)
        layout.addWidget(self.center_status)
        range_row = QHBoxLayout()
        self.calibrate_range_btn = QPushButton("Calibrar alcance (4 s)")
        self.calibrate_range_btn.setToolTip("Gire os dois analógicos até as bordas durante quatro segundos. Salve o perfil depois.")
        self.calibrate_range_btn.clicked.connect(self._start_range_calibration)
        range_row.addWidget(self.calibrate_range_btn)
        reset_range_btn = QPushButton("Restaurar")
        reset_range_btn.setToolTip("Voltar ao alcance original do controle. Salve o perfil para aplicar.")
        reset_range_btn.clicked.connect(self._reset_range_calibration)
        range_row.addWidget(reset_range_btn)
        layout.addLayout(range_row)
        self.range_status = QLabel("Alcance padrão: 100%.")
        self.range_status.setWordWrap(True)
        layout.addWidget(self.range_status)

        triggers_group = QGroupBox("Gatilhos (L2 / R2)")
        tgrid = QGridLayout(triggers_group)
        tgrid.setHorizontalSpacing(10)
        tgrid.setVerticalSpacing(8)
        tgrid.addWidget(self._header_label(""), 0, 0)
        tgrid.addWidget(self._header_label("L2"), 0, 1)
        tgrid.addWidget(self._header_label("R2"), 0, 2)

        self.lt_deadzone = self._double(0.0, 0.99, 0.05)
        self.rt_deadzone = self._double(0.0, 0.99, 0.05)
        self._grid_row(tgrid, 1, "Dead Zone:", self.lt_deadzone, self.rt_deadzone)

        self.lt_maxzone = self._double(0.1, 1.0, 1.0)
        self.rt_maxzone = self._double(0.1, 1.0, 1.0)
        self._grid_row(tgrid, 2, "Max Zone:", self.lt_maxzone, self.rt_maxzone)

        self.lt_antideadzone = self._double(0.0, 0.99, 0.0)
        self.rt_antideadzone = self._double(0.0, 0.99, 0.0)
        self._grid_row(tgrid, 3, "Anti-dead Zone:", self.lt_antideadzone, self.rt_antideadzone)

        self.lt_sensitivity = self._double(0.1, 5.0, 1.0)
        self.rt_sensitivity = self._double(0.1, 5.0, 1.0)
        self._grid_row(tgrid, 4, "Sensitivity:", self.lt_sensitivity, self.rt_sensitivity)
        layout.addWidget(triggers_group)

        layout.addStretch()
        return page

    @staticmethod
    def _header_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("columnHeader")
        label.setAlignment(Qt.AlignCenter)
        return label

    @staticmethod
    def _double(lo, hi, value, suffix="", step=0.01) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(lo, hi)
        spin.setSingleStep(step)
        spin.setDecimals(2)
        spin.setValue(value)
        if suffix:
            spin.setSuffix(suffix)
        spin.setMaximumWidth(78)
        return spin

    @staticmethod
    def _grid_row(grid: QGridLayout, row: int, label: str, left, right):
        text = QLabel(label)
        grid.addWidget(text, row, 0)
        grid.addWidget(left, row, 1)
        grid.addWidget(right, row, 2)

    # ------------------------------------------------------------------
    def _build_lightbar_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(12)

        color_group = QGroupBox("Cor")
        color_layout = QVBoxLayout(color_group)
        color_layout.setSpacing(10)

        self.lightbar_preview = QLabel()
        self.lightbar_preview.setFixedHeight(42)
        self.lightbar_preview.setStyleSheet(
            "background:#00d4aa; border-radius:8px; border:1px solid #3a3a5c;"
        )
        color_layout.addWidget(self.lightbar_preview)

        self.lightbar_pick_btn = QPushButton("Escolher cor...")
        self.lightbar_pick_btn.clicked.connect(self._pick_lightbar_color)
        color_layout.addWidget(self.lightbar_pick_btn)

        presets = QGridLayout()
        self._preset_buttons = []
        for i, (name, rgb) in enumerate(LED_PRESETS):
            btn = QPushButton(name)
            btn.setFixedHeight(26)
            btn.setStyleSheet(
                f"QPushButton {{ background: rgb({rgb[0]},{rgb[1]},{rgb[2]});"
                " color: #101018; font-weight: bold; border-radius: 6px; }"
            )
            btn.clicked.connect(lambda _c=False, c=rgb: self._set_led_color(c))
            presets.addWidget(btn, i // 4, i % 4)
            self._preset_buttons.append(btn)
        color_layout.addLayout(presets)
        layout.addWidget(color_group)

        brightness_group = QGroupBox("Brilho")
        brightness_layout = QVBoxLayout(brightness_group)
        row = QHBoxLayout()
        self.lightbar_brightness = QSlider(Qt.Horizontal)
        self.lightbar_brightness.setRange(0, 255)
        self.lightbar_brightness.setValue(255)
        self.lightbar_brightness_label = QLabel("255")
        self.lightbar_brightness.valueChanged.connect(
            lambda v: self.lightbar_brightness_label.setText(str(v))
        )
        row.addWidget(self.lightbar_brightness, 1)
        row.addWidget(self.lightbar_brightness_label)
        brightness_layout.addLayout(row)
        layout.addWidget(brightness_group)

        layout.addStretch()
        return page

    # ------------------------------------------------------------------
    def _build_gyro_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(12)

        group = QGroupBox("Giroscópio")
        form = QFormLayout(group)
        form.setSpacing(8)
        self.gyro_enable = QCheckBox("Habilitar giroscópio")
        form.addRow(self.gyro_enable)
        self.gyro_mode = QComboBox()
        self.gyro_mode.addItem("Desativado", "off")
        self.gyro_mode.addItem("Mouse", "mouse")
        self.gyro_mode.addItem("Mouse (R2 pressionado)", "aim")
        form.addRow("Modo:", self.gyro_mode)
        self.gyro_sensitivity = self._double(0.1, 10.0, 1.0)
        form.addRow("Sensibilidade:", self.gyro_sensitivity)
        self.gyro_calibrate_btn = QPushButton("Calibrar")
        self.gyro_calibrate_btn.clicked.connect(self._calibrate_gyro)
        form.addRow(self.gyro_calibrate_btn)
        layout.addWidget(group)
        notice = QLabel(
            "Deixe o controle parado ao calibrar. O mouse virtual é criado somente quando esta opção está ativa; o fluxo DSU continua disponível."
        )
        notice.setWordWrap(True)
        notice.setObjectName("dimLabel")
        layout.addWidget(notice)
        layout.addStretch()
        return page

    # ------------------------------------------------------------------
    def _build_other_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(12)

        led_group = QGroupBox("Comportamento do LED")
        led_layout = QFormLayout(led_group)
        led_layout.setSpacing(8)
        self.led_mode = QComboBox()
        self.led_mode.addItems(
            [
                "Cor fixa do perfil",
            ]
        )
        self.led_mode.setEnabled(False)
        self.led_mode.setToolTip("Somente a cor fixa do perfil está implementada.")
        led_layout.addRow("Modo:", self.led_mode)
        layout.addWidget(led_group)

        conn_group = QGroupBox("Conexão")
        conn_layout = QFormLayout(conn_group)
        conn_layout.setSpacing(8)
        self.auto_reconnect = QCheckBox("Reconectar automaticamente")
        self.auto_reconnect.setChecked(True)
        self.auto_reconnect.setEnabled(False)
        self.auto_reconnect.setToolTip(
            "A reconexão é gerenciada automaticamente pelo aplicativo e não é configurável por perfil."
        )
        conn_layout.addRow(self.auto_reconnect)
        self.poll_rate = QComboBox()
        self._poll_values = [1, 2, 4, 10]
        self.poll_rate.addItems(
            [
                "1 ms (1000 Hz)",
                "2 ms (500 Hz)",
                "4 ms (250 Hz)",
                "10 ms (100 Hz)",
            ]
        )
        conn_layout.addRow("Polling:", self.poll_rate)
        self.button_debounce = QSpinBox()
        self.button_debounce.setRange(0, 50)
        self.button_debounce.setSuffix(" ms")
        self.button_debounce.setToolTip("Ignora pressionamentos mais curtos que este tempo. Zero desativa o filtro; valores maiores acrescentam atraso aos botões.")
        conn_layout.addRow("Filtro de botões:", self.button_debounce)
        layout.addWidget(conn_group)

        layout.addStretch()
        return page

    # ------------------------------------------------------------------
    # Signals
    # ------------------------------------------------------------------
    def _connect_signals(self):
        self.device_type_combo.currentIndexChanged.connect(self._on_device_type_changed)
        self.lightbar_brightness.valueChanged.connect(self._on_lightbar_brightness)
        self.gyro_enable.toggled.connect(self._on_gyro_enabled)
        self.gyro_mode.currentIndexChanged.connect(
            lambda: self.gyro_enable.setChecked(self.gyro_mode.currentData() != "off")
        )
        worker = self.slot.worker if self.slot is not None else None
        if worker is not None:
            try:
                worker.raw_event.connect(self._on_raw_event)
                worker.mapped_event.connect(self._on_mapped_event)
                self._raw_worker = worker
            except Exception:
                logger.debug("Could not connect worker.raw_event", exc_info=True)
        if self.slot is not None:
            for signal_name in ("status_changed", "device_connected", "device_disconnected"):
                signal = getattr(self.slot, signal_name, None)
                handler = self._refresh_connection_state
                if signal is not None:
                    try:
                        signal.connect(handler)
                    except (AttributeError, RuntimeError, TypeError):
                        logger.debug("Could not connect slot %s", signal_name, exc_info=True)

    # ------------------------------------------------------------------
    # Profile load/save
    # ------------------------------------------------------------------
    def _load_current_profile(self, profile_name: str | None = None):
        if profile_name:
            self._current_profile = self.profile_manager.load_profile(
                profile_name,
                remember=False,
            )
        elif self.slot is not None and self.slot.profile is not None:
            self._current_profile = copy.deepcopy(self.slot.profile)
        else:
            name = self.profile_manager.get_current_profile_name() or "Default"
            self._current_profile = self.profile_manager.load_profile(name)
        if not self._current_profile:
            self._current_profile = ProfileConfig(name="Default")
        self.profile_name_edit.setText(self._current_profile.name)
        self._apply_profile_to_ui()
        self._refresh_connection_state()

    def _apply_profile_to_ui(self):
        profile = self._current_profile
        if not profile:
            return
        self._range_timer.stop()
        self._calibration_limits = None
        self.calibrate_range_btn.setEnabled(True)

        # Keep the combo quiet while we sync it
        self.device_type_combo.blockSignals(True)
        idx = self.device_type_combo.findData(profile.device_type)
        if idx >= 0:
            self.device_type_combo.setCurrentIndex(idx)
        self.device_type_combo.blockSignals(False)
        self._update_output_hint()

        self.mapping_tab.set_device_type(profile.device_type)
        self.mapping_tab.set_mappings(profile.button_maps)
        self.mapping_tab.set_macros(profile.macros)
        output_mode = self.dpad_output_mode.findData(profile.dpad_output_mode)
        self.dpad_output_mode.setCurrentIndex(max(0, output_mode))

        self._fill_axis_widgets(
            profile.left_stick,
            self.ls_deadzone,
            self.ls_maxzone,
            self.ls_antideadzone,
            self.ls_sensitivity,
            self.ls_curve,
            self.ls_square,
            self.ls_square_value,
            self.ls_rotation,
            self.ls_inverted,
        )
        self._fill_axis_widgets(
            profile.right_stick,
            self.rs_deadzone,
            self.rs_maxzone,
            self.rs_antideadzone,
            self.rs_sensitivity,
            self.rs_curve,
            self.rs_square,
            self.rs_square_value,
            self.rs_rotation,
            self.rs_inverted,
        )
        self._fill_trigger_widgets(
            profile.left_trigger, self.lt_deadzone, self.lt_maxzone, self.lt_antideadzone, self.lt_sensitivity
        )
        self._fill_trigger_widgets(
            profile.right_trigger,
            self.rt_deadzone,
            self.rt_maxzone,
            self.rt_antideadzone,
            self.rt_sensitivity,
        )
        self.ls_center_x.setValue(profile.left_stick.center_x)
        self.ls_center_y.setValue(profile.left_stick.center_y)
        self.rs_center_x.setValue(profile.right_stick.center_x)
        self.rs_center_y.setValue(profile.right_stick.center_y)
        self.button_debounce.setValue(profile.button_debounce_ms)
        self._captured_range.clear()
        self.touchpad_mode.setCurrentIndex(max(0, self.touchpad_mode.findData(profile.touchpad_mode)))
        self.touchpad_jitter.setValue(profile.touchpad_jitter)
        self.gyro_mode.setCurrentIndex(max(0, self.gyro_mode.findData(profile.gyro_mode)))
        self.gyro_enable.setChecked(profile.gyro_mode != "off")
        self.gyro_sensitivity.setValue(profile.gyro_sensitivity)
        self.range_status.setText("Alcance salvo no perfil." if any(
            (axis.min_x != -1.0 or axis.max_x != 1.0 or
             axis.min_y != -1.0 or axis.max_y != 1.0)
            for axis in (profile.left_stick, profile.right_stick)
        ) else "Alcance padrão: 100%.")

        self._set_led_color(profile.led_color, update_profile=False)
        self.lightbar_brightness.setValue(profile.led_brightness)
        poll_index = (
            self._poll_values.index(profile.poll_rate_ms)
            if profile.poll_rate_ms in self._poll_values
            else len(self._poll_values) - 1
        )
        self.poll_rate.setCurrentIndex(poll_index)

        self._update_status_label()

    @staticmethod
    def _fill_axis_widgets(
        cfg: AxisConfig,
        deadzone,
        maxzone,
        antideadzone,
        sensitivity,
        curve,
        square,
        square_value,
        rotation,
        inverted,
    ):
        deadzone.setValue(cfg.deadzone)
        maxzone.setValue(cfg.max_zone)
        antideadzone.setValue(cfg.anti_deadzone)
        sensitivity.setValue(cfg.sensitivity)
        index = curve.findText(cfg.output_curve)
        curve.setCurrentIndex(index if index >= 0 else 0)
        square.setChecked(cfg.square_stick)
        square_value.setValue(cfg.square_stick_value)
        rotation.setValue(cfg.rotation)
        inverted.setChecked(cfg.inverted)

    @staticmethod
    def _fill_trigger_widgets(cfg: TriggerConfig, deadzone, maxzone, antideadzone, sensitivity):
        deadzone.setValue(cfg.deadzone)
        maxzone.setValue(cfg.max_zone)
        antideadzone.setValue(cfg.anti_deadzone)
        sensitivity.setValue(cfg.sensitivity)

    def _save_profile(self):
        name = self.profile_name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "Nome vazio", "Informe um nome para o perfil.")
            return
        if sanitize_profile_name(name) is None:
            QMessageBox.warning(self, "Nome inválido", "Use até 64 caracteres, sem barras ou caracteres especiais de arquivo.")
            return
        original_name = self._current_profile.name if self._current_profile else None
        if name != original_name and name in self.profile_manager.list_profiles():
            reply = QMessageBox.question(
                self, "Substituir perfil?", f'O perfil "{name}" já existe. Deseja substituí-lo?',
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return

        profile = copy.deepcopy(self._current_profile or ProfileConfig(name=name))
        profile.name = name
        profile.device_type = self.device_type_combo.currentData() or VDT.XBOX
        profile.dpad_output_mode = self.dpad_output_mode.currentData() or "hat"
        profile.button_maps = self.mapping_tab.get_mappings()
        profile.macros = self.mapping_tab.get_macros()

        profile.left_stick = AxisConfig(
            deadzone=self.ls_deadzone.value(),
            max_zone=self.ls_maxzone.value(),
            anti_deadzone=self.ls_antideadzone.value(),
            sensitivity=self.ls_sensitivity.value(),
            output_curve=self.ls_curve.currentText(),
            square_stick=self.ls_square.isChecked(),
            square_stick_value=self.ls_square_value.value(),
            rotation=self.ls_rotation.value(),
            inverted=self.ls_inverted.isChecked(),
            center_x=self.ls_center_x.value(),
            center_y=self.ls_center_y.value(),
            min_x=self._range_value(0, self._current_profile.left_stick.min_x),
            max_x=self._range_value(0, self._current_profile.left_stick.max_x, True),
            min_y=self._range_value(1, self._current_profile.left_stick.min_y),
            max_y=self._range_value(1, self._current_profile.left_stick.max_y, True),
        )
        profile.right_stick = AxisConfig(
            deadzone=self.rs_deadzone.value(),
            max_zone=self.rs_maxzone.value(),
            anti_deadzone=self.rs_antideadzone.value(),
            sensitivity=self.rs_sensitivity.value(),
            output_curve=self.rs_curve.currentText(),
            square_stick=self.rs_square.isChecked(),
            square_stick_value=self.rs_square_value.value(),
            rotation=self.rs_rotation.value(),
            inverted=self.rs_inverted.isChecked(),
            center_x=self.rs_center_x.value(),
            center_y=self.rs_center_y.value(),
            min_x=self._range_value(2, self._current_profile.right_stick.min_x),
            max_x=self._range_value(2, self._current_profile.right_stick.max_x, True),
            min_y=self._range_value(3, self._current_profile.right_stick.min_y),
            max_y=self._range_value(3, self._current_profile.right_stick.max_y, True),
        )
        profile.left_trigger = TriggerConfig(
            deadzone=self.lt_deadzone.value(),
            max_zone=self.lt_maxzone.value(),
            anti_deadzone=self.lt_antideadzone.value(),
            sensitivity=self.lt_sensitivity.value(),
        )
        profile.right_trigger = TriggerConfig(
            deadzone=self.rt_deadzone.value(),
            max_zone=self.rt_maxzone.value(),
            anti_deadzone=self.rt_antideadzone.value(),
            sensitivity=self.rt_sensitivity.value(),
        )
        profile.led_brightness = self.lightbar_brightness.value()
        profile.poll_rate_ms = self._poll_values[self.poll_rate.currentIndex()]
        profile.button_debounce_ms = self.button_debounce.value()
        profile.touchpad_mode = self.touchpad_mode.currentData() or "off"
        profile.touchpad_jitter = self.touchpad_jitter.value()
        profile.gyro_mode = self.gyro_mode.currentData() or "off"
        profile.gyro_sensitivity = self.gyro_sensitivity.value()
        if not self.profile_manager.save_profile(name, profile):
            QMessageBox.critical(self, "Erro", "Não foi possível salvar o perfil.")
            return
        self._current_profile = profile

        if self.slot is not None:
            applied = self.slot.set_profile(copy.deepcopy(profile))
            if applied is False:
                QMessageBox.warning(
                    self,
                    "Perfil salvo",
                    "O perfil foi salvo, mas o controle não pôde ser atualizado "
                    "com segurança. Ele continuará usando o perfil anterior até "
                    "a próxima tentativa.",
                )

        self.profile_saved.emit(name)
        self.save_requested.emit()
        self._update_status_label()
        logger.info("Profile saved: %s", name)

    def _cancel_profile(self):
        self._load_current_profile()
        logger.info("Profile edit cancelled")

    # ------------------------------------------------------------------
    # Import / export (.ds4profile)
    # ------------------------------------------------------------------
    def _export_profile(self):
        name = self.profile_name_edit.text().strip() or (
            self._current_profile.name if self._current_profile else ""
        )
        if not name:
            QMessageBox.warning(self, "Exportar", "Salve o perfil antes de exportar.")
            return
        default = name.replace(" ", "_") + ".ds4profile"
        dest, _filter = QFileDialog.getSaveFileName(
            self, "Exportar perfil", default, "Perfil DS4Linux (*.ds4profile)"
        )
        if not dest:
            return
        if self.profile_manager.export_profile(name, dest):
            QMessageBox.information(self, "Exportar", f"Perfil exportado:\n{dest}")
        else:
            QMessageBox.critical(self, "Erro", "Não foi possível exportar o perfil.")

    def _import_profile(self):
        src, _filter = QFileDialog.getOpenFileName(
            self, "Importar perfil", "", "Perfil DS4Linux (*.ds4profile *.json)"
        )
        if not src:
            return
        name = self.profile_manager.import_profile(src)
        if not name:
            QMessageBox.critical(self, "Erro", "Não foi possível importar o perfil (arquivo inválido?).")
            return
        QMessageBox.information(self, "Importar", f'Perfil "{name}" importado.')
        self._load_current_profile(name)
        self.profile_saved.emit(name)

    def _on_device_type_changed(self):
        device_type = self.device_type_combo.currentData()
        if not device_type:
            return
        previous_type = self.mapping_tab._device_type
        old_defaults = DS4_TO_XBOX_BTN_MAP if previous_type == VDT.XBOX else DS4_TO_PS4_BTN_MAP
        new_defaults = DS4_TO_XBOX_BTN_MAP if device_type == VDT.XBOX else DS4_TO_PS4_BTN_MAP
        mappings = self.mapping_tab.get_mappings()
        for physical, old_target in old_defaults.items():
            if mappings.get(physical) == old_target:
                if physical in new_defaults:
                    mappings[physical] = new_defaults[physical]
                else:
                    mappings.pop(physical)
        self.mapping_tab.set_mappings(mappings)
        self.mapping_tab.set_device_type(device_type)
        self._update_output_hint()

    def _update_output_hint(self):
        if self.device_type_combo.currentData() == VDT.XBOX:
            hint = ("Saída Xbox 360 (XInput): recomendada para jogos que aceitam apenas controle Xbox. "
                    "Os gatilhos L2/R2 usam eixos; OPTIONS abre o menu como START.")
        else:
            hint = ("Saída PlayStation 4: use em jogos com suporte nativo a DualShock 4. "
                    "Jogos que exigem XInput precisam da saída Xbox 360.")
        self.output_hint.setText(hint)
        self.device_type_combo.setToolTip(hint)

    def _set_led_color(self, rgb, update_profile=True):
        color = QColor(*rgb)
        self.lightbar_preview.setStyleSheet(
            f"background:{color.name()}; border-radius:8px; border:1px solid #3a3a5c;"
        )
        if update_profile and self._current_profile:
            self._current_profile.led_color = (color.red(), color.green(), color.blue())

    def _pick_lightbar_color(self):
        current = QColor(*(self._current_profile.led_color if self._current_profile else (0, 212, 170)))
        color = ColorDialog.get_color_static(current, self)
        if color.isValid():
            self._set_led_color((color.red(), color.green(), color.blue()))

    def _on_lightbar_brightness(self, value: int):
        if self._current_profile:
            self._current_profile.led_brightness = value

    # ------------------------------------------------------------------
    # Live readings
    # ------------------------------------------------------------------
    def _on_gyro_enabled(self, enabled: bool):
        if enabled and self.gyro_mode.currentData() == "off":
            self.gyro_mode.setCurrentIndex(1)
        elif not enabled and self.gyro_mode.currentData() != "off":
            self.gyro_mode.setCurrentIndex(0)

    def _calibrate_gyro(self):
        reader = getattr(self.slot, "_motion_reader", None) if self.slot else None
        if reader is None or self._current_profile is None:
            QMessageBox.information(self, "Giroscópio", "Conecte um controle com leitura HID para calibrar.")
            return
        _, _, _, pitch, yaw, _ = self.slot.motion_provider.get_motion()
        self._current_profile.gyro_bias_pitch = max(-20.0, min(20.0, pitch))
        self._current_profile.gyro_bias_yaw = max(-20.0, min(20.0, yaw))
        QMessageBox.information(self, "Giroscópio", "Centro capturado. Salve o perfil para aplicar.")

    @staticmethod
    def _raw_axis_ratio(raw: int, info) -> float:
        lo = getattr(info, "min", 0)
        hi = getattr(info, "max", 255)
        center = (lo + hi + 1) / 2.0 if hi > lo else 128.0
        span = hi - center if raw >= center else center - lo
        return max(-1.0, min(1.0, (raw - center) / span if span > 0 else 0.0))

    def _axis_info(self, code: int):
        worker = self.slot.worker if self.slot is not None else None
        device = getattr(worker, "_device", None)
        if device is not None:
            try:
                return evdev_io.absinfo(device.fd, code)
            except (AttributeError, OSError):
                pass
        return None

    def _start_range_calibration(self):
        from evdev import ecodes as e

        worker = self.slot.worker if self.slot is not None else None
        if worker is None or not getattr(worker, "_running", False):
            self.range_status.setText("Conecte o controle para calibrar.")
            return
        self._calibration_limits = {
            code: (1.0, -1.0)
            for code in (e.ABS_X, e.ABS_Y, e.ABS_RX, e.ABS_RY)
        }
        self.calibrate_range_btn.setEnabled(False)
        self.range_status.setText("Gire os dois analógicos até as bordas...")
        self._range_timer.start(4000)

    def _finish_range_calibration(self):
        self.calibrate_range_btn.setEnabled(True)
        limits = self._calibration_limits
        self._calibration_limits = None
        if not limits or any(low > -0.3 or high < 0.3
                             for low, high in limits.values()):
            self.range_status.setText("Alcance incompleto; repita girando ambos os analógicos.")
            return
        self._captured_range = {
            code: (round(low, 2), round(high, 2))
            for code, (low, high) in limits.items()
        }
        self.range_status.setText("Alcance capturado. Salve o perfil para aplicar.")

    def _reset_range_calibration(self):
        from evdev import ecodes as e

        self._range_timer.stop()
        self._calibration_limits = None
        self.calibrate_range_btn.setEnabled(True)
        self._captured_range = {
            code: (-1.0, 1.0)
            for code in (e.ABS_X, e.ABS_Y, e.ABS_RX, e.ABS_RY)
        }
        self.range_status.setText("Alcance padrão selecionado. Salve o perfil para aplicar.")

    def _range_value(self, axis_index: int, fallback: float, maximum: bool = False) -> float:
        from evdev import ecodes as e

        codes = (e.ABS_X, e.ABS_Y, e.ABS_RX, e.ABS_RY)
        pair = getattr(self, "_captured_range", {}).get(codes[axis_index])
        return pair[int(maximum)] if pair else fallback

    def _capture_stick_centers(self):
        from evdev import ecodes as e

        worker = self.slot.worker if self.slot is not None else None
        if worker is None or not getattr(worker, "_running", False):
            self.center_status.setText("Conecte o controle para calibrar.")
            return

        device = getattr(worker, "_device", None)
        widgets = (
            (e.ABS_X, self.ls_center_x), (e.ABS_Y, self.ls_center_y),
            (e.ABS_RX, self.rs_center_x), (e.ABS_RY, self.rs_center_y),
        )
        centers = []
        for code, widget in widgets:
            info = None
            if device is not None:
                try:
                    info = evdev_io.absinfo(device.fd, code)
                except (AttributeError, OSError):
                    pass
            raw = (getattr(info, "value", None) if info is not None
                   else self._raw_stick_values.get(code))
            if raw is None:
                self.center_status.setText("Aguardando leitura dos quatro eixos.")
                return
            ratio = self._raw_axis_ratio(raw, info)
            if abs(ratio) > 0.3:
                self.center_status.setText("Analógico fora do centro; solte e tente novamente.")
                return
            centers.append((widget, ratio))
        for widget, ratio in centers:
            widget.setValue(round(ratio, 2))
        self.center_status.setText("Centro capturado. Salve o perfil para aplicar.")

    def _on_raw_event(self, event_type: int, code: int, value: int):
        from evdev import ecodes as e

        if event_type == e.EV_ABS and code in (e.ABS_X, e.ABS_Y, e.ABS_RX, e.ABS_RY):
            self._raw_stick_values[code] = value
            if self._calibration_limits is not None:
                low, high = self._calibration_limits[code]
                ratio = self._raw_axis_ratio(value, self._axis_info(code))
                self._calibration_limits[code] = min(low, ratio), max(high, ratio)

        self._record_physical_trace(event_type, code, value)

        if event_type == e.EV_KEY:
            ds4_code = {
                e.BTN_SOUTH: DS4Btn.SOUTH,
                e.BTN_EAST: DS4Btn.EAST,
                e.BTN_NORTH: DS4Btn.NORTH,
                e.BTN_WEST: DS4Btn.WEST,
                e.BTN_TL: DS4Btn.TL,
                e.BTN_TR: DS4Btn.TR,
                e.BTN_THUMBL: DS4Btn.THUMBL,
                e.BTN_THUMBR: DS4Btn.THUMBR,
                e.BTN_START: DS4Btn.START,
                e.BTN_SELECT: DS4Btn.SELECT,
                e.BTN_MODE: DS4Btn.PS,
                e.BTN_TOUCH: DS4Btn.TOUCHPAD,
                e.BTN_DPAD_UP: DS4Btn.DPAD_UP,
                e.BTN_DPAD_DOWN: DS4Btn.DPAD_DOWN,
                e.BTN_DPAD_LEFT: DS4Btn.DPAD_LEFT,
                e.BTN_DPAD_RIGHT: DS4Btn.DPAD_RIGHT,
            }.get(code)
            if ds4_code is not None:
                self._set_button_state(ds4_code, value != 0)

        elif event_type == e.EV_ABS:
            if code in (e.ABS_HAT0X, e.ABS_HAT0Y):
                if code == e.ABS_HAT0X:
                    self._hat_x = value
                else:
                    self._hat_y = value
                self._set_button_state(DS4Btn.DPAD_LEFT, self._hat_x < 0)
                self._set_button_state(DS4Btn.DPAD_RIGHT, self._hat_x > 0)
                self._set_button_state(DS4Btn.DPAD_UP, self._hat_y < 0)
                self._set_button_state(DS4Btn.DPAD_DOWN, self._hat_y > 0)
                return

            bars = {
                e.ABS_X: self.ls_x_bar,
                e.ABS_Y: self.ls_y_bar,
                e.ABS_RX: self.rs_x_bar,
                e.ABS_RY: self.rs_y_bar,
                e.ABS_Z: self.l2_bar,
                e.ABS_RZ: self.r2_bar,
            }
            bar = bars.get(code)
            if bar is not None:
                if code in (e.ABS_X, e.ABS_Y, e.ABS_RX, e.ABS_RY) and -255 <= value <= 255:
                    value = int((value - 128) * 258)
                bar.setValue(max(bar.minimum(), min(bar.maximum(), value)))

    def _record_physical_trace(self, event_type: int, code: int, value: int):
        from evdev import ecodes as e

        profile = self._current_profile
        device_type = self.device_type_combo.currentData() or VDT.XBOX
        if event_type == e.EV_KEY:
            name = physical_name(code)
            state = "pressionado" if value == 1 else "repetição" if value == 2 else "solto"
            if profile and code in profile.macros:
                mapping = "macro; observe as etapas na captura"
            elif (
                profile
                and code
                in (
                    int(DS4Btn.DPAD_UP),
                    int(DS4Btn.DPAD_DOWN),
                    int(DS4Btn.DPAD_LEFT),
                    int(DS4Btn.DPAD_RIGHT),
                )
                and profile.dpad_output_mode == "hat"
            ):
                mapping = "D-Pad → HAT"
            else:
                destination = profile.button_maps.get(code, code) if profile else code
                mapping = f"{name} → {target_name(destination, device_type)}"
            self.physical_trace.setText(f"Entrada física: {name} — {state}")
            self._trace_mapping_text = f"Mapeamento ativo: {mapping}"
            self.mapping_trace.setText(self._trace_mapping_text)
            event_line = f"IN EV_KEY {name} {state}; {mapping}"
        elif event_type == e.EV_ABS:
            axis_name = e.ABS.get(code, f"ABS_{code}")
            if code in (e.ABS_HAT0X, e.ABS_HAT0Y):
                axis_direction = (
                    "centro"
                    if value == 0
                    else ("esquerda" if value < 0 else "direita")
                    if code == e.ABS_HAT0X
                    else ("cima" if value < 0 else "baixo")
                )
                mapping = (
                    f"D-Pad {axis_direction} → "
                    f"{'HAT' if profile and profile.dpad_output_mode == 'hat' else 'botões'}"
                )
            else:
                mapping = "ajustes de eixo do perfil"
            self.physical_trace.setText(f"Entrada física: {axis_name} = {value}")
            self._trace_mapping_text = f"Mapeamento ativo: {mapping}"
            self.mapping_trace.setText(self._trace_mapping_text)
            event_line = f"IN EV_ABS {axis_name} = {value}; {mapping}"
        else:
            return
        self._append_diagnostic_event(event_line)

    def _on_mapped_event(self, event_type: int, code: int, value: int):
        from evdev import ecodes as e

        device_type = self.device_type_combo.currentData() or VDT.XBOX
        if event_type == e.EV_KEY:
            name = target_name(code, device_type)
            state = "pressionado" if value else "solto"
            self.virtual_trace.setText(f"Saída virtual: {name} — {state}")
            event_line = f"OUT EV_KEY {name} {state}"
        elif event_type == e.EV_ABS:
            name = e.ABS.get(code, f"ABS_{code}")
            self.virtual_trace.setText(f"Saída virtual: {name} = {value}")
            event_line = f"OUT EV_ABS {name} = {value}"
        else:
            return
        self._append_diagnostic_event(event_line)

    def _append_diagnostic_event(self, event_line: str):
        if self.capture_events.isChecked():
            timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
            self.capture_text.append(f"{timestamp} {event_line}")

    def _clear_diagnostic_capture(self):
        self.capture_text.clear()
        self.physical_trace.setText("Entrada física: aguardando controle")
        self.mapping_trace.setText("Mapeamento ativo: —")
        self.virtual_trace.setText("Saída virtual: aguardando evento")

    def _export_diagnostic_capture(self):
        content = self.capture_text.toPlainText()
        if not content:
            QMessageBox.information(self, "Captura", "Não há eventos capturados para exportar.")
            return
        path, _filter = QFileDialog.getSaveFileName(
            self, "Exportar captura de entrada", "ds4linux-input-capture.txt", "Texto (*.txt)"
        )
        if not path:
            return
        try:
            Path(path).write_text(content + "\n", encoding="utf-8")
        except OSError as exc:
            QMessageBox.critical(self, "Erro ao exportar", str(exc))
            return
        QMessageBox.information(
            self, "Captura", "Captura exportada sem IDs de dispositivo ou identificadores pessoais."
        )

    def _set_button_state(self, code: int, pressed: bool):
        label = self.btn_states.get(code)
        if label is None:
            return
        label.setText("●" if pressed else "○")
        label.setStyleSheet("font-size:14px; color:#00d4aa;" if pressed else "font-size:14px; color:#5a5f73;")

    def set_connected(self, connected: bool, device_name: str = ""):
        if connected:
            self.connection_status.setText(f"Conectado: {device_name or 'controle'}")
            self.connection_status.setStyleSheet("color:#6bff6b; font-weight:bold;")
        else:
            self.connection_status.setText("Conectado: nenhum controle")
            self.connection_status.setStyleSheet("color:#ff6b6b; font-weight:bold;")

    def _update_status_label(self):
        name = self._current_profile.name if self._current_profile else "?"
        connected = bool(self.slot is not None and getattr(self.slot, "is_connected", False))
        state = "conectado" if connected else "desconectado"
        self.status_label.setText(f'Controle {self.slot_id + 1} {state} — perfil "{name}"')

    def _refresh_connection_state(self, *_args):
        connected = bool(self.slot is not None and getattr(self.slot, "is_connected", False))
        device = getattr(self.slot, "physical_device", None) if connected else None
        name = getattr(device, "name", "controle") if connected else ""
        self.set_connected(connected, name)
        worker = getattr(self.slot, "worker", None) if connected else None
        running = bool(worker is not None and worker.isRunning())
        self.stop_btn.setEnabled(connected)
        self.stop_btn.setText("Parar" if running else "Retomar")
        self.stop_btn.setToolTip(
            "Interromper a emulação deste controle"
            if running
            else "Retomar a leitura e emulação deste controle"
        )
        self._update_status_label()

    # ------------------------------------------------------------------
    # Misc
    # ------------------------------------------------------------------
    def _test_rumble(self):
        if self.slot is not None and self.slot.is_connected:
            try:
                ok = self.slot.test_rumble()
            except Exception:
                logger.debug("Rumble test failed", exc_info=True)
                ok = False
            if ok:
                QMessageBox.information(self, "Vibração", "Teste enviado ao controle.")
                return
        QMessageBox.information(self, "Vibração", "Controle não conectado.")

    def _toggle_controller_worker(self):
        if self.slot is None:
            return
        worker = getattr(self.slot, "worker", None)
        if worker is None:
            return
        try:
            if worker.isRunning():
                stopped = self.slot.stop_worker()
                if stopped is False:
                    QMessageBox.warning(
                        self,
                        "Controle ocupado",
                        "A thread de entrada ainda está encerrando. O dispositivo foi "
                        "mantido aberto para evitar corrupção; tente novamente.",
                    )
                    self._refresh_connection_state()
                    return
                self.status_label.setText(f"Controle {self.slot_id + 1} parado.")
                self._refresh_connection_state()
                return
            if not getattr(self.slot, "is_connected", False):
                return
            self.slot.start_worker()
            self.stop_btn.setText("Parar")
            self.stop_btn.setToolTip("Interromper a emulação deste controle")
            QTimer.singleShot(100, self._refresh_connection_state)
        except Exception:
            logger.exception("Could not toggle controller worker")
            QMessageBox.warning(self, "Controle", "Não foi possível alterar o estado do controle.")
            self._refresh_connection_state()

    def _stop_controller(self):
        """Compatibility name retained for integrations that invoke the old slot."""
        self._toggle_controller_worker()

    def _disconnect_raw_worker(self):
        # Drop the worker.raw_event connection so discarding the editor
        # doesn't leave a dangling slot on a long-lived ControllerSlot worker.
        raw_worker = getattr(self, "_raw_worker", None)
        if raw_worker is not None:
            try:
                raw_worker.raw_event.disconnect(self._on_raw_event)
            except (RuntimeError, TypeError):
                pass
            try:
                raw_worker.mapped_event.disconnect(self._on_mapped_event)
            except (AttributeError, RuntimeError, TypeError):
                pass
            self._raw_worker = None
        if self.slot is not None:
            for signal_name in ("status_changed", "device_connected", "device_disconnected"):
                signal = getattr(self.slot, signal_name, None)
                if signal is not None:
                    try:
                        signal.disconnect(self._refresh_connection_state)
                    except (AttributeError, RuntimeError, TypeError):
                        pass

    def cleanup(self):
        """Release external references before the widget is discarded.

        ``closeEvent`` never fires for a widget embedded in a QTabWidget
        (it is hidden by removeTab, not closed), so the main window calls
        this when swapping profile tabs.
        """
        self._disconnect_raw_worker()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)

    def closeEvent(self, event):
        self._range_timer.stop()
        self._disconnect_raw_worker()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)

        if self.keep_size_cb.isChecked():
            self._settings.setValue("profile_editor/geometry", self.saveGeometry())
        else:
            self._settings.remove("profile_editor/geometry")
        super().closeEvent(event)

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Wheel and isinstance(watched, QWidget)
                and (watched is self or self.isAncestorOf(watched))):
            area = watched
            while area is not None and area is not self and not isinstance(area, QScrollArea):
                area = area.parentWidget() if hasattr(area, "parentWidget") else None
            if not isinstance(area, QScrollArea) or area.verticalScrollBar().maximum() == 0:
                area = self.body_scroll
            bar = area.verticalScrollBar()
            if bar.maximum() > 0:
                pixels = event.pixelDelta().y()
                amount = pixels if pixels else event.angleDelta().y() / 120 * 40
                bar.setValue(round(bar.value() - amount))
                event.accept()
                return True
        return super().eventFilter(watched, event)


class ProfileTabWidget(ProfileEditorWindow):
    """Backwards-compatible alias."""

    pass
