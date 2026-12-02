#!/usr/bin/env python3
"""Pide posición a GeoClue (fuerza el arranque del motor GNSS) y la imprime."""
import sys
import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

BUS = "org.freedesktop.GeoClue2"
MGR = "/org/freedesktop/GeoClue2/Manager"
DESKTOP_ID = "fmradio-rtk"
DUR = int(sys.argv[1]) if len(sys.argv) > 1 else 40


def main():
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    mgr = Gio.DBusProxy.new_sync(bus, Gio.DBusProxyFlags.NONE, None, BUS, MGR,
                                 "org.freedesktop.GeoClue2.Manager", None)
    res = mgr.call_sync("CreateClient", None, Gio.DBusCallFlags.NONE, -1, None)
    path = res.unpack()[0]
    print("client:", path, flush=True)

    client = Gio.DBusProxy.new_sync(bus, Gio.DBusProxyFlags.NONE, None, BUS, path,
                                    "org.freedesktop.GeoClue2.Client", None)
    def setprop(name, value):
        client.call_sync("org.freedesktop.DBus.Properties.Set",
                         GLib.Variant("(ssv)", ("org.freedesktop.GeoClue2.Client",
                                                name, value)),
                         Gio.DBusCallFlags.NONE, -1, None)

    setprop("DesktopId", GLib.Variant("s", DESKTOP_ID))
    setprop("RequestedAccuracyLevel", GLib.Variant("u", 8))

    loop = GLib.MainLoop()

    def on_signal(_proxy, _sender, signal, params):
        if signal == "LocationUpdated":
            old, new = params.unpack()
            loc = Gio.DBusProxy.new_sync(bus, Gio.DBusProxyFlags.NONE, None, BUS,
                                         new, "org.freedesktop.GeoClue2.Location", None)
            lat = loc.get_cached_property("Latitude").unpack()
            lon = loc.get_cached_property("Longitude").unpack()
            acc = loc.get_cached_property("Accuracy").unpack()
            print(f"{lat:.7f},{lon:.7f} acc={acc:.1f} m", flush=True)

    bus.signal_subscribe(BUS, "org.freedesktop.GeoClue2.Client", "LocationUpdated",
                         path, None, Gio.DBusSignalFlags.NONE, on_signal)
    client.call_sync("Start", None, Gio.DBusCallFlags.NONE, -1, None)
    print("start ok, esperando", DUR, "s", flush=True)
    GLib.timeout_add_seconds(DUR, loop.quit)
    loop.run()
    client.call_sync("Stop", None, Gio.DBusCallFlags.NONE, -1, None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
