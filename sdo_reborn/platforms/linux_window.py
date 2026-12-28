"""Start GTK compositor-driven moves from real button events."""

from webview.platforms.gtk import BrowserView, glib, webkit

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

    def block_file_drop(widget, decision, decision_type):
        if type(decision) is not webkit.NavigationPolicyDecision:
            return False
        uri = decision.get_navigation_action().get_request().get_uri() or ""
        if not uri.startswith("file://"):
            return False
        current = widget.get_uri() or ""
        if current and uri.split("#", 1)[0].split("?", 1)[0] != current.split("#", 1)[0].split("?", 1)[0]:
            decision.ignore()
            return True
        return False

    view.webview.connect("button-press-event", remember)
    view.webview.connect("button-release-event", release)
    view.webview.connect("decide-policy", block_file_drop)
    view.window.connect("destroy", lambda _: _press.pop(uid, None))


def begin_drag(uid):
    def move():
        event = _press.pop(uid, None)
        view = BrowserView.instances.get(uid)
        if event and view is not None:
            view.window.begin_move_drag(*event)

    glib.idle_add(move)
