#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Stands in for UDisks and logind on a private system bus. Reads one JSON command per line:

    {"add": {path: {interface: {property: [type, value]}}}}, {"remove": [paths]}, {"sleep": true}

Mount answers with the folder in $FAKE_MOUNT, or with an error if the block's label is "broken".
"""

import json
import os

from gi.repository import Gio, GLib

BASE = "/org/freedesktop/UDisks2"
FACES = """<node>
<interface name="org.freedesktop.DBus.ObjectManager"><method name="GetManagedObjects"><arg type="a{oa{sa{sv}}}" direction="out"/></method></interface>
<interface name="org.freedesktop.UDisks2.Filesystem"><method name="Mount"><arg type="a{sv}" direction="in"/><arg type="s" direction="out"/></method></interface>
</node>"""

bus = Gio.DBusConnection.new_for_address_sync(
    os.environ["DBUS_SYSTEM_BUS_ADDRESS"], Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION)
manager_face, mount_face = Gio.DBusNodeInfo.new_for_xml(FACES).interfaces
things, registered, unread = {}, {}, b""


def faces(described):
    return {face: {name: GLib.Variant(kind, value) for name, (kind, value) in properties.items()} for face, properties in described.items()}


def called(_bus, _sender, path, _face, method, _values, call):
    if method == "GetManagedObjects":
        call.return_value(GLib.Variant("(a{oa{sa{sv}}})", ({name: faces(thing) for name, thing in things.items()},)))
    elif things[path]["org.freedesktop.UDisks2.Block"]["IdLabel"][1] == "broken":
        call.return_dbus_error("org.freedesktop.UDisks2.Error.Failed", "wrong fs type")
    else:
        print(f"mounted {path}", flush=True)
        call.return_value(GLib.Variant("(s)", (os.environ["FAKE_MOUNT"],)))


def command(_source, _condition):
    global unread
    new = os.read(0, 65536)
    if not new:
        loop.quit()
        return False
    *lines, unread = (unread + new).split(b"\n")
    for line in filter(None, lines):
        obey(json.loads(line))
    return True


def obey(order):
    for path, thing in order.get("add", {}).items():
        things[path] = thing
        if "org.freedesktop.UDisks2.Filesystem" in thing:
            registered[path] = bus.register_object(path, mount_face, called, None, None)
        bus.emit_signal(None, BASE, manager_face.name, "InterfacesAdded", GLib.Variant("(oa{sa{sv}})", (path, faces(thing))))
    for path in order.get("remove", []):
        if path in registered:
            bus.unregister_object(registered.pop(path))
        bus.emit_signal(None, BASE, manager_face.name, "InterfacesRemoved", GLib.Variant("(oas)", (path, list(things.pop(path)))))
    if "sleep" in order:
        bus.emit_signal(None, "/org/freedesktop/login1", "org.freedesktop.login1.Manager", "PrepareForSleep", GLib.Variant("(b)", (order["sleep"],)))


bus.register_object(BASE, manager_face, called, None, None)
loop = GLib.MainLoop()
for name in ("org.freedesktop.login1", "org.freedesktop.UDisks2"):
    Gio.bus_own_name_on_connection(bus, name, Gio.BusNameOwnerFlags.NONE, None, None)
GLib.io_add_watch(0, GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN | GLib.IOCondition.HUP, command)
loop.run()
