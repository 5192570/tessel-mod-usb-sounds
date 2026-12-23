#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A sound when a USB device is plugged in or out, and a notification with Open for drives.

udev tells of USB devices, UDisks of the drives among them. Tessel's file manager does not mount a
drive by itself, so Open mounts it first, as a click in the file manager's sidebar would.

    helper.py --options FILE    run until stopped
    helper.py --play KEY        play the sound of one setting, with the settings as JSON on standard input
    helper.py --clean           nothing to do: all it writes is in its own state folder
"""

import argparse
import contextlib
import json
import math
import os
import re
import signal
import struct
import subprocess
import sys
import wave
from pathlib import Path

import gi

gi.require_version("GUdev", "1.0")
gi.require_version("GLibUnix", "2.0")
from gi.repository import Gio, GLib, GLibUnix, GUdev  # noqa: E402

TOGETHER = 1.0  # seconds in which several devices count as one
FRESH = 5.0  # what appears behind a hub this soon came with it
CHANGING = 3.0  # a device that goes this soon after it came may only be changing its mode
BACK = 1.5  # and is back within this time
AT_START, AFTER_SLEEP = 3.0, 6.0  # seconds of silence
LONG = 3.0  # a sound that plays for longer ends when the next one starts
SETTLE = 1.0  # until all parts of a drive are known
BUTTONS = 3  # parts of a drive that get one
RATE = 48000
UDISKS, UDISKS_AT = "org.freedesktop.UDisks2", "/org/freedesktop/UDisks2"
NOTES, NOTES_AT = "org.freedesktop.Notifications", "/org/freedesktop/Notifications"


def tell(text):
    print(text, flush=True)


# Sounds: recipes instead of files. Notes are (start, pitch in Hz, loudness), a voice is its
# partials (multiple of the pitch, loudness, seconds until it has faded to a third) and its attack.

VOICES = {
    "soft": (((1, 1, .16), (2, .18, .09), (3, .05, .05)), .008),
    "wood": (((1, 1, .055), (3.9, .28, .02), (9.2, .08, .008)), .001),
    "glass": (((1, 1, .22), (2.76, .3, .12), (5.4, .12, .06)), .002),
}
TUNES = {
    "soft": {"plugged": ((0, 587.33, .8), (.11, 880, 1)), "unplugged": ((0, 880, .8), (.11, 587.33, 1))},
    "wood": {"plugged": ((0, 523.25, .8), (.09, 783.99, 1)), "unplugged": ((0, 783.99, .8), (.09, 523.25, 1))},
    "glass": {"plugged": ((0, 1046.5, .7), (.08, 1568, .9)), "unplugged": ((0, 1568, .7), (.08, 1046.5, .9))},
}
SYSTEM = {"plugged": "device-added", "unplugged": "device-removed"}


def tune(voice, notes):
    """The sound as 16-bit samples."""
    partials, attack = VOICES[voice]
    longest = max(fade for _, _, fade in partials)
    samples = [0.0] * int((max(start for start, _, _ in notes) + longest * 6) * RATE)
    for start, pitch, loud in notes:
        first = int(start * RATE)
        for i in range(first, len(samples)):
            t = (i - first) / RATE
            samples[i] += loud * min(1, t / attack) * sum(
                part * math.exp(-t / fade) * math.sin(2 * math.pi * pitch * ratio * t) for ratio, part, fade in partials if t < fade * 7)
    top = max(map(abs, samples))
    end = int(.02 * RATE)  # no click at the end
    return [round(s / top * 20000 * min(1, (len(samples) - i) / end)) for i, s in enumerate(samples)]


def state_folder():
    value = os.environ.get("XDG_STATE_HOME", "")
    return (Path(value) if value.startswith("/") else Path.home() / ".local/state") / "tessel-mods/usb-sounds"


def recipe_file(voice, key):
    """The file of one of our own sounds, made when it is first needed."""
    path = state_folder() / f"{voice}-{key}.wav"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        samples = tune(voice, TUNES[voice][key])
        part = path.with_suffix(f".{os.getpid()}")
        with wave.open(str(part), "wb") as file:
            file.setnchannels(1)
            file.setsampwidth(2)
            file.setframerate(RATE)
            file.writeframes(struct.pack(f"<{len(samples)}h", *samples))
        part.replace(path)
    return path


def sound_file(key, options):
    """The file to play, or None for no sound. A missing file of the user's gives way to our own."""
    chosen = options.get(key, "soft")
    if chosen == "none":
        return None
    if chosen == "system":
        path = Path(f"/usr/share/sounds/freedesktop/stereo/{SYSTEM[key]}.oga")
    else:
        path = Path(str(chosen))
    if chosen in VOICES or not path.is_file():
        return recipe_file(chosen if chosen in VOICES else "soft", key)
    return path


def player(key, options):
    """The command that plays it, or None for no sound."""
    path = sound_file(key, options)
    if path is None:
        return None
    try:
        volume = min(100.0, max(0.0, float(options.get("volume", 60)))) / 100
    except (TypeError, ValueError):
        volume = .6
    # The ear hears steps of loudness, not of amplitude, so square it.
    return ["pw-play", "--media-role=Notification", f"--volume={volume ** 2:.4f}", str(path)]


# USB devices

class Plugs:
    """Decides which of the many events is worth a sound. No input or output here.

    A device's name is its place, like 1-4.2: port 2 of the hub in port 4 of bus 1.
    """

    def __init__(self, now):
        self.quiet_until = now + AT_START
        self.came = {}  # place: when
        self.leaving = {}  # place: when to believe that it left
        self.last = {"plugged": -math.inf, "unplugged": -math.inf}

    def once(self, key, now):
        """The key if this is not part of what was just heard."""
        part = now - self.last[key] < TOGETHER
        self.last[key] = now
        return None if part or now < self.quiet_until else key

    def added(self, place, now):
        parents = [place.rsplit(".", n)[0] for n in range(1, place.count(".") + 1)]
        with_hub = any(now - self.came.get(parent, -math.inf) < FRESH for parent in parents)
        self.came[place] = now
        if self.leaving.pop(place, None) is not None:
            return None  # it was only changing its mode
        if with_hub:
            self.last["plugged"] = now
            return None
        return self.once("plugged", now)

    def removed(self, place, now):
        came = self.came.pop(place, -math.inf)
        if now - came < CHANGING:
            self.leaving[place] = now + BACK
            return None
        return self.once("unplugged", now)

    def due(self, now):
        """To be called now and then while something is leaving."""
        gone = [place for place, when in self.leaving.items() if when <= now]
        for place in gone:
            del self.leaving[place]
        return self.once("unplugged", now) if gone else None


# Drives

def text_of(raw):
    return bytes(raw).split(b"\0")[0].decode("utf-8", "replace")


def part_of_drive(path, faces):
    """What is worth knowing of one block device that has something to open, or None."""
    block = faces.get(f"{UDISKS}.Block")
    if not block or block.get("HintIgnore") or block.get("HintSystem"):
        return None
    locked = f"{UDISKS}.Encrypted" in faces
    if not locked and f"{UDISKS}.Filesystem" not in faces:
        return None
    return {"path": path, "drive": block.get("Drive", "/"), "label": " ".join(block.get("IdLabel", "").split()),
            "size": block.get("Size", 0), "locked": locked}


def message(drive, parts):
    """Summary, body and buttons of the notification for a drive."""
    model = " ".join(f"{drive.get('Vendor', '')} {drive.get('Model', '')}".split()) or "USB drive"
    size = GLib.format_size(drive.get("Size") or max(part["size"] for part in parts))
    named = [part for part in parts if part["label"]]
    single = len(parts) == 1
    summary = named[0]["label"] if single and named else model
    about = size if summary == model else f"{model}, {size}"
    if all(part["locked"] for part in parts):
        return summary, f"{about}\nIt is locked. Open it from the file manager's sidebar with its password.", []
    if single:
        return summary, about, [("default", "Open", parts[0]["path"])]
    ready = [part for part in parts if not part["locked"]]
    buttons = [(f"open{n}", f"Open {part['label'] or GLib.format_size(part['size'])}", part["path"]) for n, part in enumerate(ready[:BUTTONS])]
    return summary, f"{about}, {len(parts)} parts", buttons


class Drives:
    """Watches UDisks and shows a notification for each new USB drive."""

    def __init__(self, options, quiet):
        self.options, self.quiet = options, quiet  # two functions
        self.waiting, self.shown, self.buttons = {}, {}, {}
        self.session = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.session.signal_subscribe(NOTES, NOTES, None, NOTES_AT, None, Gio.DBusSignalFlags.NONE, self.answered)
        self.udisks = Gio.DBusObjectManagerClient.new_for_bus_sync(
            Gio.BusType.SYSTEM, Gio.DBusObjectManagerClientFlags.NONE, UDISKS, UDISKS_AT, None, None, None)
        # What is there already needs no notification.
        self.known = {part["drive"] for part in self.parts()}
        self.udisks.connect("object-added", lambda _, thing: self.changed(thing))
        self.udisks.connect("interface-added", lambda _, thing, _face: self.changed(thing))
        self.udisks.connect("object-removed", lambda *_: self.gone())
        self.udisks.connect("interface-removed", lambda *_: self.gone())

    @staticmethod
    def faces(thing):
        found = {}
        for face in thing.get_interfaces():
            names = face.get_cached_property_names() or []
            found[face.get_interface_name()] = {name: face.get_cached_property(name).unpack() for name in names}
        return found

    def parts(self):
        found = [part_of_drive(thing.get_object_path(), self.faces(thing)) for thing in self.udisks.get_objects()]
        return sorted((part for part in found if part), key=lambda part: part["path"])

    def drive(self, path):
        thing = self.udisks.get_object(path)
        return self.faces(thing).get(f"{UDISKS}.Drive") if thing else None

    def changed(self, thing):
        part = part_of_drive(thing.get_object_path(), self.faces(thing))
        if not part or part["drive"] in self.known:
            return
        drive = self.drive(part["drive"])
        if drive and drive.get("ConnectionBus") not in ("usb", "sdio"):
            return
        if part["drive"] in self.waiting:
            GLib.source_remove(self.waiting[part["drive"]])
        self.waiting[part["drive"]] = GLib.timeout_add(int(SETTLE * 1000), self.settled, part["drive"])

    def settled(self, path):
        del self.waiting[path]
        drive, parts = self.drive(path), [part for part in self.parts() if part["drive"] == path]
        if drive and parts and drive.get("ConnectionBus") in ("usb", "sdio"):
            self.known.add(path)
            if self.options().get("notify", True) and not self.quiet():
                summary, body, buttons = message(drive, parts)
                if number := self.notify(summary, body, [(key, label) for key, label, _ in buttons]):
                    self.shown[path] = number
                    self.buttons[number] = {key: (block, summary) for key, _, block in buttons}
        return GLib.SOURCE_REMOVE

    def gone(self):
        """Take back the notifications of drives that are not there any more, or whose card was taken out."""
        here = {part["drive"] for part in self.parts()}
        for path in self.known - here:
            self.known.discard(path)
            if number := self.shown.pop(path, None):
                self.close(number)

    def notify(self, summary, body, buttons=(), icon="drive-removable-media-usb"):
        actions = [text for button in buttons for text in button]
        try:
            return self.session.call_sync(NOTES, NOTES_AT, NOTES, "Notify", GLib.Variant("(susssasa{sv}i)", (
                "USB drives", 0, icon, summary, body, actions, {"category": GLib.Variant("s", "device.added")}, -1)),
                None, Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]
        except GLib.Error as error:
            tell(f"No notification: {error.message}")
            return None

    def close(self, number):
        self.buttons.pop(number, None)
        with contextlib.suppress(GLib.Error):
            self.session.call_sync(NOTES, NOTES_AT, NOTES, "CloseNotification", GLib.Variant("(u)", (number,)), None, Gio.DBusCallFlags.NONE, 1000, None)

    def close_all(self):
        for number in self.shown.values():
            self.close(number)

    def answered(self, _bus, _sender, _path, _face, name, values):
        if name == "ActionInvoked" and values.get_type_string() == "(us)":
            number, key = values.unpack()
            if block := self.buttons.get(number, {}).get(key):
                self.open(*block)
        # NotificationClosed changes nothing: Tessel keeps the buttons in its list of past notifications.

    def open(self, block, name):
        """Mount it if nobody has, then show it in the file manager."""
        def failed(text):
            tell(f"{block}: {text}")
            self.notify(f"{name} could not be opened", text, icon="dialog-warning")

        def mounted(bus, result):
            try:
                show(bus.call_finish(result).unpack()[0])
            except GLib.Error as error:
                failed(re.sub(r"^GDBus\.Error:[\w.]+: ", "", error.message))

        def show(folder):
            # In a scope of its own, or the file manager would end together with this program.
            try:
                subprocess.Popen(["systemd-run", "--user", "--scope", "--quiet", "--collect", "--slice=app.slice",
                                  "gio", "open", GLib.filename_to_uri(folder)], stdin=subprocess.DEVNULL)
            except (OSError, GLib.Error) as error:
                failed(str(error))

        thing = self.udisks.get_object(block)
        places = self.faces(thing).get(f"{UDISKS}.Filesystem", {}).get("MountPoints") if thing else None
        if thing is None:
            failed("It is not connected any more.")
        elif places:
            show(text_of(places[0]))
        else:
            self.udisks.get_property("connection").call(
                UDISKS, block, f"{UDISKS}.Filesystem", "Mount", GLib.Variant("(a{sv})", ({},)), GLib.VariantType("(s)"),
                Gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION, 120000, None, mounted)


# Running

def load(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def now():
    return GLib.get_monotonic_time() / 1e6


class Helper:
    def __init__(self, options_file):
        self.options_file = options_file
        self.plugs, self.loop, self.playing = Plugs(now()), GLib.MainLoop(), []
        self.client = GUdev.Client(subsystems=["usb"])
        self.client.connect("uevent", self.happened)
        self.drives = None

    def options(self):
        return load(self.options_file)

    def happened(self, _client, action, device):
        place = device.get_name()
        if device.get_devtype() != "usb_device" or place.startswith("usb"):  # its parts, and the PC's own ports
            return
        if action == "add":
            self.sound(self.plugs.added(place, now()))
        elif action == "remove":
            self.sound(self.plugs.removed(place, now()))
            if self.plugs.leaving:
                GLib.timeout_add(int(BACK * 1000) + 50, self.check_leaving)

    def check_leaving(self):
        self.sound(self.plugs.due(now()))
        return GLib.SOURCE_REMOVE

    def sound(self, key):
        self.playing = [(process, since) for process, since in self.playing if process.poll() is None]
        if not key:
            return
        for process, since in self.playing:  # a long file of the user's; short sounds may ring out
            if now() - since > LONG:
                process.terminate()
        try:
            if command := player(key, self.options()):
                self.playing.append((subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL), now()))
        except OSError as error:
            tell(f"No sound: {error}")

    def sleeping(self, _bus, _sender, _path, _face, _name, values):
        begins = values.unpack()[0]
        self.plugs.quiet_until = math.inf if begins else now() + AFTER_SLEEP

    def run(self):
        for number in (signal.SIGTERM, signal.SIGINT):
            GLibUnix.signal_add(GLib.PRIORITY_HIGH, number, self.loop.quit)
        for old in state_folder().glob("*-*plugged.wav"):  # the recipes may be newer
            old.unlink(missing_ok=True)
        for key in SYSTEM:  # so that the first one comes without a delay
            sound_file(key, self.options())
        try:
            system = Gio.bus_get_sync(Gio.BusType.SYSTEM)
            system.signal_subscribe("org.freedesktop.login1", "org.freedesktop.login1.Manager", "PrepareForSleep",
                                    "/org/freedesktop/login1", None, Gio.DBusSignalFlags.NONE, self.sleeping)
            self.drives = Drives(self.options, lambda: now() < self.plugs.quiet_until)
        except GLib.Error as error:
            tell(f"No notifications for drives: {error.message}")
        tell("Watching")
        self.loop.run()
        if self.drives:
            self.drives.close_all()
        return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--options")
    what.add_argument("--play", choices=list(SYSTEM))
    what.add_argument("--clean", action="store_true")
    args = parser.parse_args()
    if args.clean:
        return 0
    if args.play:
        options = json.loads(sys.stdin.read() or "{}")
        if command := player(args.play, options if isinstance(options, dict) else {}):
            os.execvp(command[0], command)  # so that whoever started this can stop the sound
        return 0
    return Helper(args.options).run()


if __name__ == "__main__":
    sys.exit(main())
