"""Fit the initial Windows window to its monitor's usable desktop."""

import ctypes

from ..diagnostic_log import log_path, logger


def initial_window_size(width, height, dpi, area_width, area_height):
    scale = min(max(dpi, 96) / 96, area_width / width, area_height / height)
    return round(width * scale), round(height * scale)


def center_in_work_area(window):
    from System.Drawing import Size
    from System.Windows.Forms import FormStartPosition, Screen

    form = window.native
    area = Screen.FromControl(form).WorkingArea
    width, height = initial_window_size(
        window.initial_width, window.initial_height, form.DeviceDpi, area.Width, area.Height,
    )
    logger.info("window_layout width=%d height=%d dpi=%d", width, height, form.DeviceDpi)
    form.StartPosition = FormStartPosition.Manual
    form.MinimumSize = Size(0, 0)
    form.SetBounds(
        area.X + (area.Width - width) // 2,
        area.Y + (area.Height - height) // 2,
        width,
        height,
    )
    form.MinimumSize = Size(
        min(round(window.min_size[0] * form.DeviceDpi / 96), width),
        min(round(window.min_size[1] * form.DeviceDpi / 96), height),
    )


def toggle_maximize(window):
    from System.Windows.Forms import FormWindowState, MethodInvoker, Screen

    form = window.native

    def toggle():
        if form.WindowState == FormWindowState.Maximized:
            form.WindowState = FormWindowState.Normal
        else:
            form.MaximizedBounds = Screen.FromControl(form).WorkingArea
            form.WindowState = FormWindowState.Maximized

    form.Invoke(MethodInvoker(toggle))


def guard_window_move(window):
    from System.Windows.Forms import FormWindowState, MethodInvoker

    move = window.move

    def move_if_normal(x, y):
        form = window.native

        def apply_move():
            if form.WindowState == FormWindowState.Normal:
                move(x, y)

        if form and form.IsHandleCreated and not form.IsDisposed:
            form.Invoke(MethodInvoker(apply_move))

    window.move = move_if_normal


def require_webview2():
    from webview.platforms.winforms import renderer

    if renderer == "edgechromium":
        return
    logger.error("webview2_runtime_missing")
    ctypes.windll.user32.MessageBoxW(
        None,
        "Встроенный WebView2 недоступен. Распакуйте весь архив ОСЭК в новую папку."
        + (f"\n\nЖурнал для диагностики\n{log_path()}" if log_path() else ""),
        "ОСЭК-Remastered",
        0x10,
    )
    raise SystemExit(10)
