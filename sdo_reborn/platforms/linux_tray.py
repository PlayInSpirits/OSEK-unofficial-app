"""StatusNotifier tray for the GTK desktop window."""

import gi

gi.require_version("AyatanaAppIndicator3", "0.1")
gi.require_version("Gtk", "3.0")
from gi.repository import AyatanaAppIndicator3, Gio, GLib, Gtk


class LinuxTray:
    def __init__(self, icon, show, quit_app):
        self._bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self._indicator = AyatanaAppIndicator3.Indicator.new(
            "osek-remastered", str(icon), AyatanaAppIndicator3.IndicatorCategory.APPLICATION_STATUS,
        )
        menu = Gtk.Menu()
        for label, action in (("Открыть ОСЭК-Remastered", show), ("Выход", quit_app)):
            item = Gtk.MenuItem.new_with_label(label)
            item.connect("activate", lambda _, callback=action: callback())
            menu.append(item)
        menu.show_all()
        self._indicator.set_menu(menu)
        self._indicator.set_title("ОСЭК-Remastered")
        self._indicator.set_status(AyatanaAppIndicator3.IndicatorStatus.ACTIVE)

    @property
    def visible(self):
        try:
            result = self._bus.call_sync(
                "org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher",
                "org.freedesktop.DBus.Properties", "Get",
                GLib.Variant("(ss)", ("org.kde.StatusNotifierWatcher", "IsStatusNotifierHostRegistered")),
                GLib.VariantType.new("(v)"), Gio.DBusCallFlags.NO_AUTO_START, 350, None,
            )
        except GLib.Error:
            return False
        return result.unpack()[0] is True

    def stop(self):
        GLib.idle_add(self._indicator.set_status, AyatanaAppIndicator3.IndicatorStatus.PASSIVE)
