from __future__ import annotations

# ADR-0052: the thin Win32 UI layer of the tray, plain ctypes like relocate.py (no pystray, no
# pywin32, no Pillow: none is a runtime dependency of this app, and a ctypes tray adds no wheel to
# bundle and no import weight). One hidden top-level window owns the notification-area icon, a
# 5-minute WM_TIMER and the popup menu. Top-level, not message-only: Explorer announces a new
# taskbar with a broadcast, and a message-only window never receives broadcasts. The process
# sleeps in GetMessageW between events: no thread, no polling loop, no file watcher.
#
# Everything in here is a mechanical translation of the pure `TrayView` (icon state, tooltip,
# menu items) to Win32 calls. No decision lives here. Window-class and mutex names are
# product-neutral on purpose (the product is being renamed). `run` refuses under pytest: tests
# drive the window procedure with stand-ins for the Win32 calls, or inject a fake `TrayUi`.
import ctypes
import logging
from ctypes import wintypes
from typing import TYPE_CHECKING

from reclaim.identity import CURRENT
from reclaim.safety_env import refuse_real_side_effect_under_pytest
from reclaim.tray_icons import ICON_SIZE, render_icon_bgra
from reclaim.tray_state import IconState, MenuItem, TrayView

if TYPE_CHECKING:
    from reclaim.tray import TrayController

logger = logging.getLogger(__name__)

WINDOW_CLASS = CURRENT.tray_window_class
MUTEX_NAME = CURRENT.tray_mutex

_LRESULT = ctypes.c_ssize_t
_WNDPROC = ctypes.WINFUNCTYPE(
    _LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)

_WM_DESTROY = 0x0002
_WM_CLOSE = 0x0010
_WM_TIMER = 0x0113
_WM_NULL = 0x0000
_WM_LBUTTONUP = 0x0202
_WM_RBUTTONUP = 0x0205
_WM_CONTEXTMENU = 0x007B
_WM_APP = 0x8000
_WM_TRAY = _WM_APP + 1  # the notification icon's callback message

_NIM_ADD, _NIM_MODIFY, _NIM_DELETE = 0, 1, 2
_NIF_MESSAGE, _NIF_ICON, _NIF_TIP, _NIF_INFO = 0x1, 0x2, 0x4, 0x10
_NIIF_WARNING = 0x2
_MF_STRING, _MF_GRAYED = 0x0, 0x1
_TPM_RIGHTBUTTON, _TPM_BOTTOMALIGN, _TPM_RETURNCMD = 0x2, 0x20, 0x100
_SM_CXSMICON = 49
_ERROR_ALREADY_EXISTS = 183
_WS_EX_TOOLWINDOW = 0x80  # never in the taskbar or Alt+Tab, were it ever shown
_TIMER_ID = 1
_RETRY_TIMER_ID = 2
# At sign-in this process can start before the taskbar exists; the icon is then refused.
_ADD_RETRY_MS = 10_000
_FIRST_COMMAND_ID = 1


class _NotifyIconData(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uTimeout", wintypes.UINT),  # union with uVersion
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


class _WndClass(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class _IconInfo(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_shell32 = ctypes.WinDLL("shell32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.DefWindowProcW.restype = _LRESULT
_user32.RegisterClassW.argtypes = [ctypes.POINTER(_WndClass)]
_user32.RegisterClassW.restype = wintypes.ATOM
_user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
]
_user32.CreateWindowExW.restype = wintypes.HWND
_user32.DestroyWindow.argtypes = [wintypes.HWND]
_user32.DestroyWindow.restype = wintypes.BOOL
_user32.GetMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
]
_user32.GetMessageW.restype = wintypes.BOOL
_user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
_user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
_user32.DispatchMessageW.restype = _LRESULT
_user32.PostQuitMessage.argtypes = [ctypes.c_int]
_user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.PostMessageW.restype = wintypes.BOOL
_user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, wintypes.LPVOID]
_user32.SetTimer.restype = ctypes.c_size_t
_user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
_user32.KillTimer.restype = wintypes.BOOL
_user32.CreatePopupMenu.restype = wintypes.HMENU
_user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
_user32.AppendMenuW.restype = wintypes.BOOL
_user32.TrackPopupMenuEx.argtypes = [
    wintypes.HMENU,
    wintypes.UINT,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.LPVOID,
]
_user32.TrackPopupMenuEx.restype = wintypes.UINT  # the command id with TPM_RETURNCMD, 0 = none
_user32.DestroyMenu.argtypes = [wintypes.HMENU]
_user32.DestroyMenu.restype = wintypes.BOOL
_user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
_user32.GetCursorPos.restype = wintypes.BOOL
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.SetForegroundWindow.restype = wintypes.BOOL
_user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
_user32.RegisterWindowMessageW.restype = wintypes.UINT
_user32.CreateIconIndirect.argtypes = [ctypes.POINTER(_IconInfo)]
_user32.CreateIconIndirect.restype = wintypes.HICON
_user32.DestroyIcon.argtypes = [wintypes.HICON]
_user32.DestroyIcon.restype = wintypes.BOOL
_user32.GetSystemMetrics.argtypes = [ctypes.c_int]
_user32.GetSystemMetrics.restype = ctypes.c_int
_shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(_NotifyIconData)]
_shell32.Shell_NotifyIconW.restype = wintypes.BOOL
_gdi32.CreateBitmap.argtypes = [
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
    wintypes.UINT,
    wintypes.LPCVOID,
]
_gdi32.CreateBitmap.restype = wintypes.HBITMAP
_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi32.DeleteObject.restype = wintypes.BOOL
_kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
_kernel32.GetModuleHandleW.restype = wintypes.HMODULE
_kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateMutexW.restype = wintypes.HANDLE


class Win32TrayUi:
    """Implements `reclaim.tray.TrayUi`."""

    def __init__(self, *, refresh_interval_ms: int) -> None:
        self._interval_ms = refresh_interval_ms
        self._hwnd: int | None = None
        self._icons: dict[IconState, int] = {}
        self._current: IconState = "unknown"
        self._tip = ""
        self._controller: TrayController | None = None
        self._wndproc = _WNDPROC(self._window_proc)  # held: a GC'd callback crashes the process
        self._taskbar_created = _user32.RegisterWindowMessageW("TaskbarCreated")
        self._mutex: int | None = None
        self._added = False

    # -- single instance -------------------------------------------------------------------
    def acquire_single_instance(self) -> bool:
        """False when another tray of this user session is already running."""
        handle = _kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if not handle:
            return True  # cannot tell: a duplicate icon is better than no tray
        self._mutex = handle
        return ctypes.get_last_error() != _ERROR_ALREADY_EXISTS

    # -- icons -------------------------------------------------------------------------------
    def _icon_handle(self, state: IconState) -> int:
        cached = self._icons.get(state)
        if cached:
            return cached
        size = _user32.GetSystemMetrics(_SM_CXSMICON) or ICON_SIZE
        pixels = render_icon_bgra(state, size)
        colour = _gdi32.CreateBitmap(size, size, 1, 32, pixels)
        # Monochrome mask, rows padded to 16 bits; all zero because the colour bitmap carries
        # its own alpha channel.
        mask_bits = bytes(((size + 15) // 16) * 2 * size)
        mask = _gdi32.CreateBitmap(size, size, 1, 1, mask_bits)
        info = _IconInfo(True, 0, 0, mask, colour)
        handle = _user32.CreateIconIndirect(ctypes.byref(info))
        _gdi32.DeleteObject(colour)
        _gdi32.DeleteObject(mask)
        if handle:
            self._icons[state] = handle
        return int(handle or 0)

    def _notify(self, message: int, info: tuple[str, str] | None = None) -> bool:
        data = _NotifyIconData()
        data.cbSize = ctypes.sizeof(_NotifyIconData)
        data.hWnd = self._hwnd
        data.uID = 1
        data.uFlags = _NIF_MESSAGE | _NIF_ICON | _NIF_TIP
        data.uCallbackMessage = _WM_TRAY
        data.hIcon = self._icon_handle(self._current)
        data.szTip = self._tip[:127]
        if info is not None:
            data.uFlags |= _NIF_INFO
            data.szInfoTitle, data.szInfo = info[0][:63], info[1][:255]
            data.dwInfoFlags = _NIIF_WARNING
        return bool(_shell32.Shell_NotifyIconW(message, ctypes.byref(data)))

    def _place_icon(self) -> None:
        """Puts the icon in place or updates it. When Windows refuses (no taskbar yet, or it was
        replaced without the announcement), try again soon instead of never."""
        if self._hwnd is None:
            return
        if self._added and self._notify(_NIM_MODIFY):
            return
        self._added = self._notify(_NIM_ADD)
        if self._added:
            _user32.KillTimer(self._hwnd, _RETRY_TIMER_ID)
        else:
            _user32.SetTimer(self._hwnd, _RETRY_TIMER_ID, _ADD_RETRY_MS, None)

    # -- TrayUi ------------------------------------------------------------------------------
    def show(self, view: TrayView) -> None:
        self._current = view.icon
        self._tip = view.tooltip
        self._place_icon()

    def message(self, title: str, text: str) -> None:
        if self._hwnd is not None:
            self._notify(_NIM_MODIFY, (title, text))

    def quit(self) -> None:
        if self._hwnd is not None:
            _user32.PostMessageW(self._hwnd, _WM_CLOSE, 0, 0)

    def run(self, controller: TrayController) -> None:
        refuse_real_side_effect_under_pytest("put a real icon in the notification area")
        self._controller = controller
        instance = _kernel32.GetModuleHandleW(None)
        wndclass = _WndClass()
        wndclass.lpfnWndProc = self._wndproc
        wndclass.hInstance = instance
        wndclass.lpszClassName = WINDOW_CLASS
        if not _user32.RegisterClassW(ctypes.byref(wndclass)):
            raise ctypes.WinError(ctypes.get_last_error())
        hwnd = _user32.CreateWindowExW(
            _WS_EX_TOOLWINDOW, WINDOW_CLASS, "", 0, 0, 0, 0, 0, None, None, instance, None
        )
        if not hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self._hwnd = hwnd
        self._place_icon()
        _user32.SetTimer(hwnd, _TIMER_ID, self._interval_ms, None)
        controller.refresh()
        msg = wintypes.MSG()
        while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            _user32.TranslateMessage(ctypes.byref(msg))
            _user32.DispatchMessageW(ctypes.byref(msg))
        for handle in self._icons.values():
            _user32.DestroyIcon(handle)
        self._icons.clear()

    # -- window procedure --------------------------------------------------------------------
    def _window_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        try:
            if msg == _WM_TIMER and self._controller is not None:
                if wparam != _RETRY_TIMER_ID:
                    self._controller.refresh()
                self._place_icon()  # `refresh` only touches the icon when the state changed
                return 0
            if msg == _WM_TRAY:
                self._on_tray_event(int(lparam) & 0xFFFF)
                return 0
            if msg == self._taskbar_created:
                self._added = False  # Explorer restarted: its notification area is empty again
                self._place_icon()
                return 0
            if msg == _WM_CLOSE:
                _user32.DestroyWindow(hwnd)
                return 0
            if msg == _WM_DESTROY:
                _user32.KillTimer(hwnd, _TIMER_ID)
                _user32.KillTimer(hwnd, _RETRY_TIMER_ID)
                self._notify(_NIM_DELETE)
                self._added = False
                self._hwnd = None
                _user32.PostQuitMessage(0)
                return 0
        except Exception:  # deliberately broad: an exception must not unwind through Win32
            logger.warning("tray.window_proc_failed", exc_info=True)
        return int(_user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    def _on_tray_event(self, event: int) -> None:
        controller = self._controller
        if controller is None:
            return
        # One click opens the menu. No double-click action: its first click already opened the menu,
        # and the second then either closed it or started a second dashboard.
        if event in (_WM_LBUTTONUP, _WM_RBUTTONUP, _WM_CONTEXTMENU):
            self._popup(controller)

    def _popup(self, controller: TrayController) -> None:
        items = controller.menu_for_popup()
        menu = _user32.CreatePopupMenu()
        if not menu:
            return
        try:
            self._fill(menu, items)
            point = wintypes.POINT()
            _user32.GetCursorPos(ctypes.byref(point))
            _user32.SetForegroundWindow(self._hwnd)  # else the menu never closes on outside click
            flags = _TPM_RIGHTBUTTON | _TPM_BOTTOMALIGN | _TPM_RETURNCMD
            chosen = _user32.TrackPopupMenuEx(menu, flags, point.x, point.y, self._hwnd, None)
            _user32.PostMessageW(self._hwnd, _WM_NULL, 0, 0)
        finally:
            _user32.DestroyMenu(menu)
        if chosen:
            controller.on_command(items[chosen - _FIRST_COMMAND_ID].item_id)

    @staticmethod
    def _fill(menu: int, items: tuple[MenuItem, ...]) -> None:
        for index, item in enumerate(items):
            flags = _MF_STRING | (0 if item.enabled else _MF_GRAYED)
            _user32.AppendMenuW(menu, flags, index + _FIRST_COMMAND_ID, item.label)
