"""Serve GTK's X11 clipboard selection until a manager or another app takes it."""

import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk


def main() -> int:
    text = sys.stdin.read()
    if not text or not Gtk.init_check()[0]:
        return 1
    display = Gdk.Display.get_default()
    clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    clipboard.set_text(text, -1)
    clipboard.set_can_store([])
    owner = Gdk.selection_owner_get_for_display(display, Gdk.SELECTION_CLIPBOARD)
    if owner is None:
        return 1
    clipboard.store()

    def check_owner():
        if Gdk.selection_owner_get_for_display(display, Gdk.SELECTION_CLIPBOARD) == owner:
            return GLib.SOURCE_CONTINUE
        Gtk.main_quit()
        return GLib.SOURCE_REMOVE

    GLib.timeout_add(400, check_owner)
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
