"""Start GTK compositor-driven moves from real button events."""

from webview.platforms.gtk import BrowserView, glib

_press = {}


def track_press(uid):
    view = BrowserView.instances.get(uid)
    if view is None:
        return

    def remember(widget, event):
        if event.button == 1:
            _press[uid] = (event.button, int(event.x_root), int(event.y_root), event.time)
        return False

    def release(widget, event):
        _press.pop(uid, None)
        return False

    view.webview.connect("button-press-event", remember)
    view.webview.connect("button-release-event", release)
    view.window.connect("destroy", lambda _: _press.pop(uid, None))


def begin_drag(uid):
    def move():
        event = _press.pop(uid, None)
        view = BrowserView.instances.get(uid)
        if event and view is not None:
            view.window.begin_move_drag(*event)

    glib.idle_add(move)
