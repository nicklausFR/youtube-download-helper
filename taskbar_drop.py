"""A temporary drop target for this executable's Windows taskbar button."""
import ctypes
from ctypes import wintypes
import logging
import os
from pathlib import Path
import sys
import threading
import time

from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QApplication, QWidget

from qt_window import youtube_link_from_mime


def automation_client():
    import comtypes.client as client
    import comtypes.gen

    # Generate the Windows type bindings in memory, including in the one-file EXE.
    if not comtypes.gen.__path__:
        comtypes.gen.__path__ = [os.path.dirname(comtypes.__file__)]
    client.gen_dir = None
    api = client.GetModule(os.path.join(os.environ['SystemRoot'], 'System32', 'UIAutomationCore.dll'))
    automation = client.CreateObject(api.CUIAutomation, interface=api.IUIAutomation)
    return api, automation


class TaskbarButtons:
    """Resolve our own button on each taskbar using its executable AppID."""
    def __init__(self, executable):
        self.api, self.automation = automation_client()
        self.condition = self.automation.CreatePropertyConditionEx(
            self.api.UIA_AutomationIdPropertyId, 'Appid: ' + str(Path(executable).resolve()),
            self.api.PropertyConditionFlags_IgnoreCase)
        self.user = ctypes.WinDLL('user32')
        self.user.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
        self.user.FindWindowExW.restype = wintypes.HWND
        self.user.WindowFromPoint.argtypes = [wintypes.POINT]
        self.user.WindowFromPoint.restype = wintypes.HWND
        self.user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        self.user.GetAncestor.restype = wintypes.HWND

    def taskbars(self):
        for name in ('Shell_TrayWnd', 'Shell_SecondaryTrayWnd'):
            handle = None
            while handle := self.user.FindWindowExW(None, handle, name, None):
                yield handle

    def bounds(self):
        for handle in self.taskbars():
            bar = self.automation.ElementFromHandle(handle)
            button = bar.FindFirst(self.api.TreeScope_Descendants, self.condition)
            if button and not button.CurrentIsOffscreen:
                rect = button.CurrentBoundingRectangle
                if rect.right > rect.left and rect.bottom > rect.top:
                    yield (rect.left, rect.top, rect.right, rect.bottom)

    def on_taskbar(self, point):
        root = self.user.GetAncestor(self.user.WindowFromPoint(point), 2)  # GA_ROOT
        return root in self.taskbars()


def nearby_button(rects, x, y):
    # Show the target just before the pointer enters it, so OLE sees a drop
    # window even during a quick drag. Never extend the target to adjacent apps.
    return next((rect for rect in rects
                 if rect[0] - 16 <= x < rect[2] + 16 and rect[1] - 32 <= y < rect[3] + 32), None)


def watch_taskbar(stop, changed):
    """Run UI Automation away from the Qt event loop. No clipboard access."""
    import comtypes
    comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    try:
        buttons = TaskbarButtons(sys.executable)
        user = buttons.user
        point = wintypes.POINT()
        origin = shown = None
        rects = ()
        refresh_at = 0
        while not stop.wait(0.025 if origin else 0.06):
            target = None
            if not user.GetAsyncKeyState(1) & 0x8000 or not user.GetCursorPos(ctypes.byref(point)):
                origin = None
            elif origin is None:
                # Leave normal clicks and reordering of taskbar buttons alone.
                origin = False if buttons.on_taskbar(point) else (point.x, point.y)
                refresh_at = 0
            elif origin and abs(point.x - origin[0]) + abs(point.y - origin[1]) >= 8:
                now = time.monotonic()
                if now >= refresh_at:
                    try:
                        rects = tuple(buttons.bounds())
                    except (comtypes.COMError, OSError, ValueError):
                        rects = ()  # Explorer can recreate the taskbar during a drag.
                    refresh_at = now + 0.5
                target = nearby_button(rects, point.x, point.y)
                if target and target != shown:
                    left, top, right, bottom = target
                    if not buttons.on_taskbar(wintypes.POINT((left + right) // 2, (top + bottom) // 2)):
                        target = None
            if target != shown and not stop.is_set():
                changed(target)
                shown = target
    except Exception:
        logging.getLogger(__name__).exception('Taskbar drop target unavailable')
    finally:
        comtypes.CoUninitialize()


class TaskbarDrop(QWidget):
    position_changed = Signal(object)
    link_dropped = Signal(str)

    def __init__(self, window):
        # An owned tool window would disappear when the main window is minimized.
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAcceptDrops(True)
        self.setWindowIcon(window.windowIcon())
        self.link_dropped.connect(window._url_link_submitted, Qt.ConnectionType.QueuedConnection)
        self.position_changed.connect(self.position_target)
        self.hide_timer = QTimer(self)
        self.hide_timer.setSingleShot(True)
        self.hide_timer.timeout.connect(self.hide)
        self.stop = threading.Event()
        QApplication.instance().aboutToQuit.connect(self.stop.set)

    def start(self):
        # comtypes initializes the importing thread as STA. Import it here so
        # the worker can create a separate MTA for Windows UI Automation.
        import comtypes
        threading.Thread(target=watch_taskbar, args=(self.stop, self.position_changed.emit),
                         daemon=True, name='TaskbarDrop').start()

    def position_target(self, rect):
        if not rect:
            # The mouse button can be released just before OLE delivers Drop.
            self.hide_timer.start(100)
            return
        self.hide_timer.stop()
        left, top, right, bottom = rect
        # UI Automation gives physical pixels, including on mixed-DPI displays.
        # Qt reapplies its own logical geometry during show(). Start close to
        # the button, then apply its physical bounds after the window is mapped.
        scale = self.devicePixelRatioF()
        self.setGeometry(round(left / scale), round(top / scale),
                         round((right - left) / scale), round((bottom - top) / scale))
        self.show()
        if not ctypes.windll.user32.SetWindowPos(
                wintypes.HWND(int(self.winId())), wintypes.HWND(-1),
                left, top, right - left, bottom - top, 0x0010):  # SWP_NOACTIVATE
            self.hide()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor('#204776'))
        painter.setPen(QPen(QColor('#91bfff'), 2))
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 6, 6)
        side = min(self.width(), self.height())
        size = round(side * 0.62)
        self.windowIcon().paint(painter, (self.width() - size) // 2, (self.height() - size) // 2, size, size)
        painter.setPen(QPen(QColor('white'), 2))
        painter.drawLine(self.width() - 13, 9, self.width() - 5, 9)
        painter.drawLine(self.width() - 9, 5, self.width() - 9, 13)
        painter.end()

    @staticmethod
    def accept_link(event):
        link = youtube_link_from_mime(event.mimeData())
        if link:
            for action in (Qt.DropAction.CopyAction, Qt.DropAction.LinkAction):
                if event.possibleActions() & action:
                    event.setDropAction(action)
                    event.accept()
                    return link
        event.ignore()

    def dragEnterEvent(self, event):
        self.accept_link(event)

    def dropEvent(self, event):
        if link := self.accept_link(event):
            self.link_dropped.emit(link)
        self.hide()


def show_downloader(window):
    window.show()
    if sys.platform == 'win32' and getattr(sys, 'frozen', False) and QApplication.platformName() == 'windows':
        window.taskbar_drop = TaskbarDrop(window)
        window.taskbar_drop.start()
