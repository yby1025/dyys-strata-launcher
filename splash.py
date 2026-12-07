# -*- coding: utf-8 -*-
"""启动 splash：屏幕居中逐像素透明小窗，游隼徽章淡入 -> 停留 3s -> 渐隐消失。

路线：Win32 分层窗（UpdateLayeredWindow + ULW_ALPHA）+ PIL 实时渲染。
不用 WebView2/pywebview：其 Windows "透明窗" 只是 WebView2 背景透明，WinForms
窗体底色仍是不透明浅灰，外圈会露灰方块；分层窗才是真逐像素 alpha，渐隐也成立。
附带收益：无 WebView2 初始化，BAT 拉起后约 0.4s 徽章即出现。

由 launcher.py 在单实例前提通过后 spawn；固定时间线自毁。零磁盘写入、不抢焦点、
点击穿透、不进任务栏。
"""
import ctypes
import os
import time
from ctypes import wintypes

from PIL import Image, ImageChops

BASE = os.path.dirname(os.path.abspath(__file__))
ASSET = os.path.join(BASE, "web", "splash.png")

FADE_IN = 0.35     # 淡入
HOLD = 3.0         # 完整停留
FADE_OUT = 0.9     # 渐隐
END = FADE_IN + HOLD + FADE_OUT
FPS = 30

u = ctypes.windll.user32
g = ctypes.windll.gdi32

WS_EX_LAYERED = 0x00080000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000
WS_POPUP = 0x80000000
SW_SHOWNOACTIVATE = 4
ULW_ALPHA = 2
AC_SRC_OVER = 0
AC_SRC_ALPHA = 1
BI_RGB = 0
DIB_RGB_COLORS = 0


class RECT(ctypes.Structure):
    _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long),
                ("r", ctypes.c_long), ("b", ctypes.c_long)]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_byte), ("BlendFlags", ctypes.c_byte),
                ("SourceConstantAlpha", ctypes.c_byte), ("AlphaFormat", ctypes.c_byte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
                ("biClrImportant", ctypes.c_uint32)]


u.CreateWindowExW.restype = wintypes.HWND
u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                              wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, wintypes.HWND,
                              wintypes.HANDLE, wintypes.HANDLE, wintypes.LPVOID]
u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
u.DestroyWindow.argtypes = [wintypes.HWND]
u.GetDC.restype = wintypes.HDC
u.GetDC.argtypes = [wintypes.HWND]
u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
u.UpdateLayeredWindow.restype = wintypes.BOOL
u.UpdateLayeredWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.POINTER(POINT),
                                  ctypes.POINTER(SIZE), wintypes.HDC,
                                  ctypes.POINTER(POINT), wintypes.DWORD,
                                  ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD]
u.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                           ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]
g.CreateCompatibleDC.restype = wintypes.HDC
g.CreateCompatibleDC.argtypes = [wintypes.HDC]
g.CreateDIBSection.restype = wintypes.HANDLE
g.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, ctypes.c_uint,
                               ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE,
                               wintypes.DWORD]
g.SelectObject.restype = wintypes.HANDLE
g.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]


def _dpi_aware():
    try:
        if u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return True
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return True
    except Exception:
        pass
    try:
        return bool(u.SetProcessDPIAware())
    except Exception:
        return False


def _geometry():
    aware = _dpi_aware()
    rc = RECT()
    u.SystemParametersInfoW(0x0030, 0, ctypes.byref(rc), 0)  # SPI_GETWORKAREA
    w, h = rc.r - rc.l, rc.b - rc.t
    if not aware:
        scale = 1.0
        try:
            scale = u.GetDpiForSystem() / 96.0
        except Exception:
            pass
        w, h = int(w * scale), int(h * scale)
    side = max(320, min(720, int(min(w, h) * 0.36)))
    x = rc.l + (w - side) // 2
    y = rc.t + (h - side) // 2
    return side, x, y


def _ease(t):
    t = 0.0 if t < 0 else 1.0 if t > 1 else t
    return t * t * (3 - 2 * t)


def main():
    side, x, y = _geometry()
    badge = Image.open(ASSET).convert("RGBA")
    if badge.size != (side, side):
        badge = badge.resize((side, side), Image.LANCZOS)

    ex = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
    hwnd = u.CreateWindowExW(ex, "Static", "strata-splash", WS_POPUP,
                             x, y, side, side, None, None, None, None)
    if not hwnd:
        return
    u.ShowWindow(hwnd, SW_SHOWNOACTIVATE)

    hdc_screen = u.GetDC(None)
    hdc_mem = g.CreateCompatibleDC(hdc_screen)
    bmi = BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.biWidth = side
    bmi.biHeight = -side  # top-down
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    bmi.biCompression = BI_RGB
    bits = ctypes.c_void_p()
    hbmp = g.CreateDIBSection(hdc_mem, ctypes.byref(bmi), DIB_RGB_COLORS,
                              ctypes.byref(bits), None, 0)
    old = g.SelectObject(hdc_mem, hbmp)

    blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
    pt_dst = POINT(x, y)
    pt_src = POINT(0, 0)
    sz = SIZE(side, side)
    nbytes = side * side * 4
    buf = (ctypes.c_char * nbytes)()

    msg = wintypes.MSG()
    t0 = time.perf_counter()
    while True:
        while u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):  # PM_REMOVE
            u.TranslateMessage(ctypes.byref(msg))
            u.DispatchMessageW(ctypes.byref(msg))
        t = time.perf_counter() - t0
        if t >= END:
            break
        if t < FADE_IN:
            a = _ease(t / FADE_IN)
            sc = 0.94 + 0.06 * _ease(t / FADE_IN)
        elif t > FADE_IN + HOLD:
            a = 1 - _ease((t - FADE_IN - HOLD) / FADE_OUT)
            sc = 1.0
        else:
            a, sc = 1.0, 1.0
        if a <= 0:
            frame = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        else:
            src = badge
            if sc < 1.0:
                s = max(2, int(side * sc))
                src = badge.resize((s, s), Image.BILINEAR)
            frame = Image.new("RGBA", (side, side), (0, 0, 0, 0))
            off = (side - src.size[0]) // 2
            frame.paste(src, (off, off))
            if a < 1.0:
                r, gg, b, al = frame.split()
                al = al.point([int(i * a) for i in range(256)])
                frame = Image.merge("RGBA", (r, gg, b, al))
        # 预乘 alpha 并换序成 BGRA（DIB 口径）
        r, gg, b, al = frame.split()
        prem = Image.merge("RGBA", (ImageChops.multiply(b, al),
                                    ImageChops.multiply(gg, al),
                                    ImageChops.multiply(r, al), al))
        buf.raw = prem.tobytes()
        ctypes.memmove(bits, buf, nbytes)
        u.UpdateLayeredWindow(hwnd, hdc_screen, ctypes.byref(pt_dst), ctypes.byref(sz),
                              hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), ULW_ALPHA)
        time.sleep(max(0.0, 1.0 / FPS - (time.perf_counter() - t0 - t)))

    g.SelectObject(hdc_mem, old)
    g.DeleteObject(hbmp)
    g.DeleteDC(hdc_mem)
    u.ReleaseDC(None, hdc_screen)
    u.DestroyWindow(hwnd)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass