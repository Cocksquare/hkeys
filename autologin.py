import sys
import os
import re
import time
import ctypes
import subprocess
from dataclasses import dataclass
from typing import Optional, Tuple
import subprocess
import time
import pyautogui
from PySide6 import QtCore, QtGui, QtWidgets

# ----------------------------
# Helpers: host validation
# ----------------------------
HOST_RE = re.compile(r"^(?:(?:[a-zA-Z0-9_-]+\.)*[a-zA-Z0-9_-]+|(?:\d{1,3}\.){3}\d{1,3})$")

def is_valid_host(text: str) -> bool:
    if not text:
        return False
    return bool(HOST_RE.match(text.strip()))


# ----------------------------
# Hotkey parsing (text <-> WinAPI)
# ----------------------------
VK_CODES = {f"F{i}": 0x6F + i for i in range(1, 25)}
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_MAP = {"ALT": MOD_ALT, "CTRL": MOD_CONTROL, "CONTROL": MOD_CONTROL, "SHIFT": MOD_SHIFT, "WIN": MOD_WIN, "WINDOWS": MOD_WIN}

def parse_hotkey(combo: str) -> Tuple[int, int]:
    parts = [p.strip().upper() for p in combo.split("+") if p.strip()]
    mods = 0
    vk = None
    for p in parts:
        if p in MOD_MAP:
            mods |= MOD_MAP[p]
        elif p in VK_CODES:
            vk = VK_CODES[p]
        else:
            raise ValueError(f"Unsupported key token: {p}")
    if vk is None:
        raise ValueError("No function key found (need F1..F24)")
    return mods, vk


# ----------------------------
# WinAPI basics (ctypes)
# ----------------------------
try:
    from ctypes import wintypes  # обычно есть
except Exception:
    # очень редкий случай (кастомный Python): определим минимум сами
    class _WT:
        class MSG(ctypes.Structure):
            _fields_ = [
                ("hwnd", ctypes.c_void_p),
                ("message", ctypes.c_uint),
                ("wParam", ctypes.c_uintptr),
                ("lParam", ctypes.c_intptr),
                ("time", ctypes.c_uint),
                ("pt_x", ctypes.c_long),
                ("pt_y", ctypes.c_long),
            ]
    wintypes = _WT()

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WM_HOTKEY = 0x0312

RegisterHotKey = user32.RegisterHotKey
UnregisterHotKey = user32.UnregisterHotKey

EnumWindows = user32.EnumWindows
EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
GetWindowTextW = user32.GetWindowTextW
GetWindowTextLengthW = user32.GetWindowTextLengthW
IsWindowVisible = user32.IsWindowVisible
GetClassNameW = user32.GetClassNameW
SetForegroundWindow = user32.SetForegroundWindow
ShowWindow = user32.ShowWindow
# extra WinAPI
GetForegroundWindow = user32.GetForegroundWindow
GetWindowThreadProcessId = user32.GetWindowThreadProcessId
AttachThreadInput = user32.AttachThreadInput
BringWindowToTop = user32.BringWindowToTop
MapVirtualKeyW = user32.MapVirtualKeyW

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
GetCurrentThreadId = kernel32.GetCurrentThreadId

SW_SHOW = 5

SW_RESTORE = 9

# ----------------------------
# Qt: hotkey filter + manager
# ----------------------------
class HotkeyNativeFilter(QtCore.QObject, QtCore.QAbstractNativeEventFilter):
    hotkeyPressed = QtCore.Signal(int)

    def __init__(self, parent=None):
        QtCore.QObject.__init__(self, parent)
        QtCore.QAbstractNativeEventFilter.__init__(self)

    def nativeEventFilter(self, eventType, message):
        if eventType != "windows_generic_MSG":
            return False, 0
        msg = wintypes.MSG.from_address(message.__int__())
        if msg.message == WM_HOTKEY:
            self.hotkeyPressed.emit(int(msg.wParam))
            return True, 0
        return False, 0


class HotkeyManager(QtCore.QObject):
    def __init__(self, hwnd: int, parent=None):
        super().__init__(parent)
        self._hwnd = hwnd
        self._registered = {}

    def register(self, hk_id: int, combo: str):
        mods, vk = parse_hotkey(combo)
        if hk_id in self._registered:
            self.unregister(hk_id)

        ok = RegisterHotKey(ctypes.c_int(self._hwnd), ctypes.c_int(hk_id),
                            ctypes.c_uint(mods), ctypes.c_uint(vk))
        if not ok:
            err = ctypes.get_last_error()
            raise OSError(f"RegisterHotKey failed (id={hk_id}) err={err}")
        self._registered[hk_id] = (mods, vk)

    def unregister(self, hk_id: int):
        if hk_id in self._registered:
            UnregisterHotKey(ctypes.c_int(self._hwnd), ctypes.c_int(hk_id))
            self._registered.pop(hk_id, None)

    def unregister_all(self):
        for hk_id in list(self._registered.keys()):
            self.unregister(hk_id)


# ----------------------------
# UI: credentials (startup) + settings
# ----------------------------
class CredentialsDialog(QtWidgets.QDialog):
    """Стартовый диалог: login/password + duty password."""
    def __init__(self, parent=None, login="", password="", duty_password=""):
        super().__init__(parent)
        self.setWindowTitle("Credentials")
        self.setModal(True)

        self.login = QtWidgets.QLineEdit(login)
        self.password = QtWidgets.QLineEdit(password)
        self.password.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)

        self.duty_password = QtWidgets.QLineEdit(duty_password)
        self.duty_password.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)

        form = QtWidgets.QFormLayout()
        form.addRow("Login (SSH/Telnet):", self.login)
        form.addRow("Password (SSH/Telnet):", self.password)
        form.addRow("Duty password (SSH user: duty):", self.duty_password)

        btn_ok = QtWidgets.QPushButton("OK")
        btn_ok.clicked.connect(self.accept)
        btn_cancel = QtWidgets.QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)

        btns = QtWidgets.QHBoxLayout()
        btns.addStretch(1)
        btns.addWidget(btn_ok)
        btns.addWidget(btn_cancel)

        root = QtWidgets.QVBoxLayout(self)
        root.addLayout(form)
        root.addLayout(btns)

    def get(self):
        return (self.login.text().strip(),
                self.password.text().strip(),
                self.duty_password.text().strip())


class HotkeyRecorder(QtWidgets.QWidget):
    """Поле + кнопка 'Запись' (жмёшь -> жмёшь комбинацию -> сохранено)."""
    changed = QtCore.Signal(str)

    def __init__(self, label: str, initial: str, parent=None):
        super().__init__(parent)
        self._recording = False
        self._current = initial

        self.lbl = QtWidgets.QLabel(label)
        self.edit = QtWidgets.QLineEdit(initial)
        self.edit.setReadOnly(True)
        self.btn = QtWidgets.QPushButton("Запись")
        self.btn.clicked.connect(self._toggle)

        lay = QtWidgets.QHBoxLayout(self)
        lay.addWidget(self.lbl)
        lay.addWidget(self.edit, 1)
        lay.addWidget(self.btn)

    def _toggle(self):
        if not self._recording:
            self._recording = True
            self.btn.setText("Готово")
            self.edit.setText("<нажми комбинацию>")
            self.setFocus(QtCore.Qt.FocusReason.OtherFocusReason)
        else:
            self._recording = False
            self.btn.setText("Запись")
            self.edit.setText(self._current)

    def keyPressEvent(self, event: QtGui.QKeyEvent):
        if not self._recording:
            return super().keyPressEvent(event)

        mods = []
        if event.modifiers() & QtCore.Qt.ControlModifier:
            mods.append("Ctrl")
        if event.modifiers() & QtCore.Qt.AltModifier:
            mods.append("Alt")
        if event.modifiers() & QtCore.Qt.ShiftModifier:
            mods.append("Shift")

        key = event.key()
        if QtCore.Qt.Key_F1 <= key <= QtCore.Qt.Key_F24:
            f = key - QtCore.Qt.Key_F1 + 1
            combo = "+".join(mods + [f"F{f}"])
            self._current = combo
            self.edit.setText(combo)
            self._recording = False
            self.btn.setText("Запись")
            self.changed.emit(combo)
            return
        # иначе игнорим (только F1..F24)
        return

    def value(self) -> str:
        return self._current


class SettingsDialog(QtWidgets.QDialog):
    def __init__(self, h1: str, h2: str, h3: str, h4: str, h5: str, h6: str, h7: str, h8: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Hotkeys (Shift+F1..F8)")

        self.r1 = HotkeyRecorder("F1 (telnet из буфера):", h1)
        self.r2 = HotkeyRecorder("F2 (ssh из буфера):", h2)
        self.r3 = HotkeyRecorder("F3 (ping из буфера):", h3)
        self.r4 = HotkeyRecorder("F4 (ssh duty из буфера):", h4)
        self.r5 = HotkeyRecorder("F5 (telnet спросить куда):", h5)
        self.r6 = HotkeyRecorder("F6 (ssh спросить куда):", h6)
        self.r7 = HotkeyRecorder("F7 (ping спросить куда):", h7)
        self.r8 = HotkeyRecorder("F8 (ssh duty спросить куда):", h8)

        lay = QtWidgets.QVBoxLayout(self)
        for w in (self.r1, self.r2, self.r3, self.r4, self.r5, self.r6, self.r7, self.r8):
            lay.addWidget(w)

        btn_ok = QtWidgets.QPushButton("Apply")
        btn_ok.clicked.connect(self.accept)
        btn_cancel = QtWidgets.QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)

        btns = QtWidgets.QHBoxLayout()
        btns.addStretch(1)
        btns.addWidget(btn_ok)
        btns.addWidget(btn_cancel)

        lay.addLayout(btns)

    def get(self):
        return (self.r1.value(), self.r2.value(), self.r3.value(), self.r4.value(),
                self.r5.value(), self.r6.value(), self.r7.value(), self.r8.value())



# ----------------------------
# Telnet auto-login (Windows telnet.exe) через pyautogui
# ----------------------------


class TelnetAutoLogin(QtCore.QObject):
    """
    Автовход в Windows telnet.exe через pyautogui.
    Работает с живой консолью, можно продолжать работать вручную.
    """
    def __init__(self, app: QtWidgets.QApplication, parent=None):
        super().__init__(parent)
        self.app = app

    def run(self, host: str, username: str, password: str):
        # Запускаем telnet.exe в отдельном окне
        try:
            subprocess.Popen([r"C:\Windows\System32\telnet.exe", host])
        except Exception as e:
            QtWidgets.QMessageBox.critical(None, "Telnet", f"Не удалось запустить telnet.exe: {e}")
            return

        # Ждём, пока процесс поднимет окно
        QtCore.QTimer.singleShot(1500, lambda: self._type_credentials(username, password))

    def _type_credentials(self, username: str, password: str):
        # Вводим логин
        pyautogui.typewrite(username, interval=0)
        pyautogui.press("enter")
        time.sleep(0.3)

        # Вводим пароль
        pyautogui.typewrite(password, interval=0)
        pyautogui.press("enter")


# ----------------------------
# Main application (tray + hotkeys + actions)
# ----------------------------

@dataclass
class AppConfig:
    telnet_hotkey: str = "Shift+F1"
    ssh_hotkey: str = "Shift+F2"
    ping_hotkey: str = "Shift+F3"
    ssh_duty_hotkey: str = "Shift+F4"
    telnet_ask_hotkey: str = "Shift+F5"
    ssh_ask_hotkey: str = "Shift+F6"
    ping_ask_hotkey: str = "Shift+F7"
    ssh_duty_ask_hotkey: str = "Shift+F8"


class autologinApp(QtWidgets.QApplication):
    def __init__(self, argv):
        super().__init__(argv)
        self.setApplicationName("autologin")

        self.cfg = AppConfig()
        self.username = ""
        self.password = ""
        self.duty_password = ""  # username для duty фиксированный: "duty"

        # ---------------- Главное окно ----------------
        self.main_win = QtWidgets.QMainWindow()
        self.main_win.setWindowTitle("autologin")
        self.main_win.resize(540, 240)

        central = QtWidgets.QWidget()
        self.main_win.setCentralWidget(central)
        lay = QtWidgets.QVBoxLayout(central)

        self.lbl = QtWidgets.QLabel(
            "autologin:\n"
            "1) Копируй host (IP/hostname) в буфер\n"
            "2) Жми хоткей:\n"
            "   Shift+F1 = telnet (с автологином)\n"
            "   Shift+F2 = ssh (putty)\n"
            "   Shift+F3 = ping -t\n"
            "   Shift+F4 = ssh (duty)\n"
            "   Shift+F5..F8 = 'спросить куда' (telnet/ssh/ping/ssh duty)\n"
        )
        self.lbl.setWordWrap(True)

        self.btn_settings = QtWidgets.QPushButton("горячие клавиши")
        self.btn_settings.clicked.connect(self._open_hotkeys)

        self.btn_creds = QtWidgets.QPushButton("данные для входа")
        self.btn_creds.clicked.connect(self._edit_credentials)

        #self.btn_show = QtWidgets.QPushButton("Show window")
        #self.btn_show.clicked.connect(lambda: self.main_win.showNormal())

        lay.addWidget(self.lbl)
        lay.addWidget(self.btn_settings)
        lay.addWidget(self.btn_creds)
        #lay.addWidget(self.btn_show)
        lay.addStretch(1)

        # ---------------- Tray ----------------
        self.tray = QtWidgets.QSystemTrayIcon(self.main_win)
        self.tray.setToolTip("autologin (SSH/Telnet launcher)")
        self.tray.setIcon(self.style().standardIcon(QtWidgets.QStyle.StandardPixmap.SP_ComputerIcon))

        tray_menu = QtWidgets.QMenu()
        m_show = tray_menu.addAction("развернуть окно")
        m_hot = tray_menu.addAction("горячие клавиши")
        m_creds = tray_menu.addAction("данные")
        m_exit = tray_menu.addAction("выход")
        self.tray.setContextMenu(tray_menu)

        m_show.triggered.connect(lambda: self._show_window())
        m_hot.triggered.connect(self._open_hotkeys)
        m_creds.triggered.connect(self._edit_credentials)
        m_exit.triggered.connect(self.quit)
        self.tray.activated.connect(self._on_tray_activated)

        # ---------------- Hotkeys ----------------
        self.main_win.show()  # нужно для winId
        hwnd = int(self.main_win.winId())
        self.hk = HotkeyManager(hwnd)
        self.nf = HotkeyNativeFilter()
        self.installNativeEventFilter(self.nf)
        self.nf.hotkeyPressed.connect(self._on_hotkey)

        # ---------------- Telnet helper ----------------
        self.telnet_auto = TelnetAutoLogin(self)

        # ---------------- Start credentials flow ----------------
        self._ask_credentials_and_start()

        # Показываем только трей при старте
        self.tray.show()
        self.main_win.hide()

        # Ловим события окна (сворачивание/закрытие)
        self.main_win.installEventFilter(self)

    # ---------------- Event filter ----------------
    def eventFilter(self, obj, event):
        if obj == self.main_win:
            if event.type() == QtCore.QEvent.Close:
                event.ignore()
                self.main_win.hide()
            elif event.type() == QtCore.QEvent.WindowStateChange:
                if self.main_win.isMinimized():
                    QtCore.QTimer.singleShot(0, self.main_win.hide)
        return super().eventFilter(obj, event)

    # ---------------- Tray handlers ----------------
    def _on_tray_activated(self, reason):
        if reason in (QtWidgets.QSystemTrayIcon.ActivationReason.Trigger,
                      QtWidgets.QSystemTrayIcon.ActivationReason.DoubleClick):
            self._show_window()

    def _show_window(self):
        self.main_win.showNormal()
        self.main_win.raise_()
        self.main_win.activateWindow()

    # ---------------- Flows ----------------
    def _ask_credentials_and_start(self):
        dlg = CredentialsDialog(login=self.username, password=self.password, duty_password=self.duty_password)
        if dlg.exec() != QtWidgets.QDialog.Accepted:
            self.quit()
            return
        self.username, self.password, self.duty_password = dlg.get()
        self._apply_hotkeys()

    def _edit_credentials(self):
        dlg = CredentialsDialog(login=self.username, password=self.password, duty_password=self.duty_password)
        if dlg.exec() == QtWidgets.QDialog.Accepted:
            self.username, self.password, self.duty_password = dlg.get()

    def _open_hotkeys(self):
        dlg = SettingsDialog(
            self.cfg.telnet_hotkey,
            self.cfg.ssh_hotkey,
            self.cfg.ping_hotkey,
            self.cfg.ssh_duty_hotkey,
            self.cfg.telnet_ask_hotkey,
            self.cfg.ssh_ask_hotkey,
            self.cfg.ping_ask_hotkey,
            self.cfg.ssh_duty_ask_hotkey,
        )
        if dlg.exec() == QtWidgets.QDialog.Accepted:
            (t1, t2, t3, t4, t5, t6, t7, t8) = dlg.get()
            self.cfg.telnet_hotkey = t1 or self.cfg.telnet_hotkey
            self.cfg.ssh_hotkey = t2 or self.cfg.ssh_hotkey
            self.cfg.ping_hotkey = t3 or self.cfg.ping_hotkey
            self.cfg.ssh_duty_hotkey = t4 or self.cfg.ssh_duty_hotkey
            self.cfg.telnet_ask_hotkey = t5 or self.cfg.telnet_ask_hotkey
            self.cfg.ssh_ask_hotkey = t6 or self.cfg.ssh_ask_hotkey
            self.cfg.ping_ask_hotkey = t7 or self.cfg.ping_hotkey
            self.cfg.ssh_duty_ask_hotkey = t8 or self.cfg.ssh_duty_ask_hotkey
            try:
                self._apply_hotkeys()
            except Exception as e:
                QtWidgets.QMessageBox.critical(None, "Hotkeys", f"Failed to apply hotkeys:\n{e}")

    def _apply_hotkeys(self):
        self.hk.unregister_all()
        self.hk.register(1, self.cfg.telnet_hotkey)
        self.hk.register(2, self.cfg.ssh_hotkey)
        self.hk.register(3, self.cfg.ping_hotkey)
        self.hk.register(4, self.cfg.ssh_duty_hotkey)
        self.hk.register(5, self.cfg.telnet_ask_hotkey)
        self.hk.register(6, self.cfg.ssh_ask_hotkey)
        self.hk.register(7, self.cfg.ping_ask_hotkey)
        self.hk.register(8, self.cfg.ssh_duty_ask_hotkey)

    # ---------------- Host helpers ----------------
    def _get_host_from_clipboard(self) -> Optional[str]:
        text = self.clipboard().text().strip()
        return text if is_valid_host(text) else None

    def _ask_host(self, title="Enter host") -> Optional[str]:
        host, ok = QtWidgets.QInputDialog.getText(None, title, "Host (IP or name):")
        if not ok:
            return None
        h = host.strip()
        return h if is_valid_host(h) else None

    # ---------------- Hotkey dispatcher ----------------
    def _on_hotkey(self, hk_id: int):
        if hk_id == 1:
            host = self._get_host_from_clipboard()
            if host: self._telnet_with_creds(host)
        elif hk_id == 2:
            host = self._get_host_from_clipboard()
            if host: self._ssh_putty(host, self.username, self.password)
        elif hk_id == 3:
            host = self._get_host_from_clipboard()
            if host: self._ping(host)
        elif hk_id == 4:
            host = self._get_host_from_clipboard()
            if host: self._ssh_putty(host, "duty", self.duty_password)
        elif hk_id == 5:
            host = self._ask_host("Telnet target")
            if host: self._telnet_with_creds(host)
        elif hk_id == 6:
            host = self._ask_host("SSH target")
            if host: self._ssh_putty(host, self.username, self.password)
        elif hk_id == 7:
            host = self._ask_host("Ping target")
            if host: self._ping(host)
        elif hk_id == 8:
            host = self._ask_host("SSH duty target")
            if host: self._ssh_putty(host, "duty", self.duty_password)

    # ---------------- Actions ----------------
    def _ssh_putty(self, host: str, user: str, pw: str):
        putty = os.path.join(os.path.dirname(sys.argv[0]), "putty.exe")
        if not os.path.exists(putty):
            QtWidgets.QMessageBox.critical(None, "SSH", f"putty.exe not found:\n{putty}")
            return
        if not user or not pw:
            QtWidgets.QMessageBox.warning(None, "SSH", "Login/password is empty (open Credentials).")
            return
        try:
            subprocess.Popen([putty, "-ssh", f"{user}@{host}", "-pw", pw])
        except Exception as e:
            QtWidgets.QMessageBox.critical(None, "SSH", str(e))

    def _telnet_with_creds(self, host: str):
        if not self.username or not self.password:
            QtWidgets.QMessageBox.warning(None, "Telnet", "Login/password is empty (open Credentials).")
            return
        self.telnet_auto.run(host, self.username, self.password)

    def _ping(self, host: str):
        try:
            subprocess.Popen(["cmd", "/c", "start", "", "cmd", "/k", f"ping -t {host}"])
        except Exception as e:
            QtWidgets.QMessageBox.critical(None, "Ping", str(e))

def main():
    app = autologinApp(sys.argv)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
