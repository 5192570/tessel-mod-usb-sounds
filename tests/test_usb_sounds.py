#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""USB sounds: what makes a sound, without a desktop, then the notifications of a real tessel-notifications on a
hidden desktop, with pretended drives. Real devices and real sound are for your own hands and ears.

    TESSEL_MODS=/path/to/tessel-mods python3 tests/test_usb_sounds.py [folder for pictures]
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(Path(os.environ["TESSEL_MODS"]).resolve() / "tests"))
from hidden_desktop import REPO, Desktop, wait  # noqa: E402
from test_manager import load  # noqa: E402

helper = load("usb_sounds", HERE.parent / "helper.py")
manager = load("tessel_mods", "bin/tessel-mods")
IN, OUT = "plugged", "unplugged"
UD = "org.freedesktop.UDisks2"
AT = "/org/freedesktop/UDisks2"
OPEN = (773, 599)  # the button of the lowest notification on the 1280x720 test screen


class Sounds(unittest.TestCase):
    def setUp(self):
        self.plugs = helper.Plugs(0)

    def play(self, *events):
        heard = []
        for when, what, place in events:
            answer = self.plugs.due(when) if what == "due" else getattr(self.plugs, what)(place, when)
            if answer:
                heard.append((when, answer))
        return heard

    def test_in_and_out(self):
        self.assertEqual(self.play((10, "added", "1-4"), (20, "removed", "1-4")), [(10, IN), (20, OUT)])

    def test_two_devices_by_hand(self):
        self.assertEqual(self.play((10, "added", "1-4"), (12, "added", "1-5")), [(10, IN), (12, IN)])

    def test_hub_with_devices_is_one(self):
        self.assertEqual(self.play((10, "added", "1-4"), (10.3, "added", "2-4"), (11.6, "added", "1-4.1"), (13, "added", "1-4.2"), (15, "added", "1-4.2.3"),
                                   (30, "removed", "1-4.2.3"), (30.1, "removed", "1-4.2"), (30.1, "removed", "1-4.1"), (30.2, "removed", "1-4"),
                                   (30.4, "removed", "2-4")), [(10, IN), (30, OUT)])

    def test_device_into_a_hub_that_was_there(self):
        self.assertEqual(self.play((10, "added", "1-4"), (30, "added", "1-4.1"), (40, "removed", "1-4.1")), [(10, IN), (30, IN), (40, OUT)])

    def test_mode_change_is_one(self):
        self.assertEqual(self.play((10, "added", "1-4"), (10.6, "removed", "1-4"), (11.4, "added", "1-4"), (12.2, "due", ""), (30, "removed", "1-4")),
                         [(10, IN), (30, OUT)])

    def test_out_again_at_once(self):
        self.assertEqual(self.play((10, "added", "1-4"), (11, "removed", "1-4"), (12.6, "due", "")), [(10, IN), (12.6, OUT)])

    def test_silent_at_first_and_asleep(self):
        self.assertEqual(self.play((1, "added", "1-4")), [])
        self.plugs.quiet_until = 100
        self.assertEqual(self.play((90, "removed", "1-4"), (91, "added", "1-4"), (101, "added", "1-5")), [(101, IN)])

    def test_only_devices_count(self):
        with mock.patch.object(helper.GUdev, "Client"), mock.patch.object(helper, "now", side_effect=lambda: self.time):
            self.time = 0
            it = helper.Helper("/nonexistent")
            it.sound = mock.Mock()
            self.time = 10
            for kind, name in (("usb_interface", "1-4:1.0"), ("usb_device", "usb1"), ("usb_device", "1-4")):
                it.happened(None, "add", mock.Mock(get_devtype=lambda kind=kind: kind, get_name=lambda name=name: name))
            it.sound.assert_called_once_with(IN)

    def test_which_file(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict("os.environ", XDG_STATE_HOME=folder):
            own = Path(folder) / "my sound.wav"
            own.write_bytes(b"")
            name = lambda **options: (path := helper.sound_file(IN, options)) and path.name
            self.assertEqual(name(), "soft-plugged.wav")
            self.assertEqual(name(plugged="glass"), "glass-plugged.wav")
            self.assertEqual(name(plugged=str(own)), "my sound.wav")
            own.unlink()
            self.assertEqual(name(plugged=str(own)), "soft-plugged.wav")
            self.assertIsNone(helper.player(IN, {"plugged": "none"}))
            self.assertIn("--volume=0.2500", helper.player(IN, {"volume": "50"}))

    def test_own_sounds(self):
        for voice, tunes in helper.TUNES.items():
            for key, notes in tunes.items():
                samples = helper.tune(voice, notes)
                self.assertLessEqual(max(map(abs, samples)), 20000)
                self.assertLess(len(samples) / helper.RATE, 2)
                self.assertLess(max(map(abs, samples[:5])), 6000, "it begins with a click")
                self.assertLess(abs(samples[-1]), 50, "it ends with a click")

    def test_words(self):
        drive = {"Vendor": "Kingston", "Model": "DataTraveler 3.0", "Size": 32000000000}
        part = lambda label="", locked=False, n=1: {"path": f"/{n}", "label": label, "size": 10 ** 9, "locked": locked}
        self.assertEqual(helper.message(drive, [part("Work")]), ("Work", "Kingston DataTraveler 3.0, 32.0\xa0GB", [("default", "Open", "/1")]))
        self.assertEqual(helper.message(drive, [part()])[0], "Kingston DataTraveler 3.0")
        self.assertEqual(helper.message(drive, [part("X", True)])[2], [])
        self.assertEqual([b[1:] for b in helper.message(drive, [part("A"), part("B", True, 2), part("", n=3)])[2]], [("Open A", "/1"), ("Open 1.0\xa0GB", "/3")])


def drive(name, label, kind="usb", parts=1, face="Filesystem"):
    things = {f"{AT}/drives/{name}": {f"{UD}.Drive": {"Vendor": ["s", "Kingston"], "Model": ["s", "DataTraveler"], "Size": ["t", 32 * 10 ** 9], "ConnectionBus": ["s", kind]}}}
    for n in range(1, parts + 1):
        things[f"{AT}/block_devices/{name}{n}"] = {
            f"{UD}.Block": {"Drive": ["o", f"{AT}/drives/{name}"], "IdLabel": ["s", label if parts == 1 else f"{label} {n}"], "Size": ["t", 10 ** 9],
                            "HintIgnore": ["b", False], "HintSystem": ["b", False]},
            f"{UD}.{face}": {"MountPoints": ["aay", []]} if face == "Filesystem" else {}}
    return things


def whole(desktop, pictures):
    bin_, opened = desktop.at / "bin", desktop.at / "opened"
    bin_.mkdir()
    (bin_ / "systemd-run").write_text(f'#!/bin/sh\necho "$@" >> {opened}\n')  # the hidden desktop has no systemd
    (bin_ / "pw-play").write_text(f'#!/bin/sh\necho "$@" >> {desktop.at}/played\n')
    for path in bin_.iterdir():
        path.chmod(0o755)
    conf = desktop.at / "system.conf"
    conf.write_text((desktop.at / "bus.conf").read_text())
    bus = subprocess.Popen(["dbus-daemon", f"--config-file={conf}", "--nofork", "--print-address"], stdout=subprocess.PIPE, text=True, env=desktop.inner)
    desktop.helpers.append(bus)
    address = bus.stdout.readline().strip()
    assert str(desktop.at) in address
    desktop.inner |= {"DBUS_SYSTEM_BUS_ADDRESS": address, "PATH": f"{bin_}:/usr/bin", "FAKE_MOUNT": str(desktop.at / "stick folder"),
                      "TESSEL_MODS_SYSTEMCTL": str(REPO / "tests/fake_systemctl.py")}
    say = desktop.helper(HERE / "fake_udisks.py", "")
    order = lambda **what: say(json.dumps(what))
    log = open(desktop.at / "notes.log", "w")
    desktop.helpers.append(subprocess.Popen(["/usr/lib/tessel/tessel-notifications", "--daemon"], env=desktop.inner, stdout=log, stderr=log))
    watch = open(desktop.at / "calls", "w")
    time.sleep(2)
    desktop.helpers.append(subprocess.Popen(["dbus-monitor", "--session", "interface='org.freedesktop.Notifications'"], env=desktop.inner, stdout=watch))
    calls = lambda member: (desktop.at / "calls").read_text().count(f"member={member}")
    order(add=drive("old", "Old"))
    # Added and allowed as the manager does it after someone said yes.
    added, config = desktop.home / ".local/share/tessel-mods/mods/usb-sounds", desktop.home / ".config/tessel-mods/config.json"
    added.mkdir(parents=True)
    for name in ("mod.json", "helper.py"):
        shutil.copy(HERE.parent / name, added)
    assert desktop.mods("enable", "usb-sounds", "--force")[0] == 1, "its program was started without a yes"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"enabled": [], "settings": {}, "allowed": {"usb-sounds": manager.fingerprint(manager.load_mod(added))}}))
    done = desktop.mods("enable", "usb-sounds", "--force")
    assert done[0] == 0, done
    time.sleep(helper.AT_START + 1)

    def shot(name):
        path = desktop.shot(name)
        if pictures:
            shutil.copy(path, pictures)

    order(add=drive("inside", "Inside", kind="sata"))
    time.sleep(2)
    assert calls("Notify") == 0, "a drive that is no news was announced"
    order(add=drive("one", "Photos"))
    wait(lambda: calls("Notify") == 1, 5, "notification")
    time.sleep(1.5)
    shot("one")
    desktop.click(*OPEN)
    wait(opened.exists, 5, "opened folder")
    assert "stick%20folder" in opened.read_text() and "--scope" in opened.read_text(), opened.read_text()
    opened.unlink()
    order(remove=list(drive("one", "")))
    order(add=drive("bad", "broken"))
    wait(lambda: calls("Notify") == 2, 5, "notification for a broken drive")
    time.sleep(1.5)
    desktop.click(*OPEN)
    wait(lambda: calls("Notify") == 3, 5, "word that it cannot be opened")
    assert 'string "wrong fs type"' in (desktop.at / "calls").read_text() and not opened.exists()
    order(remove=list(drive("bad", "")))
    desktop.click(802, 555)  # closes the error
    order(add=drive("one", "Photos"))
    wait(lambda: calls("Notify") == 4, 5, "notification for a drive that came back")
    time.sleep(1)
    order(add=drive("two", "Installer", parts=2))
    wait(lambda: calls("Notify") == 5, 5, "second notification")
    time.sleep(1.5)
    shot("two")
    # The buttons, pressed by name: where they are drawn is Tessel's business.
    press = lambda number, key: desktop.run("gdbus", "emit", "--session", "--object-path", helper.NOTES_AT, "--signal",
                                            f"{helper.NOTES}.ActionInvoked", f"uint32 {number}", key)
    # A signal from someone else than the notification service does not count.
    for number in range(1, 9):
        press(number, "default")
    time.sleep(1)
    assert not opened.exists(), "a strange program could press the button"
    before = calls("CloseNotification")
    order(remove=list(drive("one", "")))
    wait(lambda: calls("CloseNotification") > before, 5, "withdrawn notification")
    order(sleep=True)
    time.sleep(.3)
    order(add=drive("three", "Night"))
    time.sleep(2)
    assert calls("Notify") == 5, "it spoke while asleep"
    order(sleep=False)
    time.sleep(helper.AFTER_SLEEP + .5)
    order(add=drive("four", "Locked", face="Encrypted"))
    wait(lambda: calls("Notify") == 6, 5, "notification for a locked drive")
    assert desktop.mods("set", "usb-sounds", "notify", "off")[0] == 0
    order(add=drive("five", "Quiet"))
    time.sleep(2)
    assert calls("Notify") == 6, "it ignored the switch"
    before = calls("CloseNotification")
    assert desktop.mods("disable", "usb-sounds")[0] == 0
    wait(lambda: calls("CloseNotification") > before, 5, "withdrawn notifications at the end")
    assert "Traceback" not in (desktop.home / "helper.log").read_text(), (desktop.home / "helper.log").read_text()


if __name__ == "__main__":
    pictures = sys.argv.pop(1) if len(sys.argv) > 1 else None
    good = unittest.main(exit=False).result.wasSuccessful()
    with tempfile.TemporaryDirectory(prefix="tm-") as folder:
        desktop = Desktop(folder)
        desktop.start()
        try:
            whole(desktop, pictures)
            print("ok   whole")
        except Exception:
            good = False
            traceback.print_exc()
            for name in ("home/helper.log", "calls", "notes.log"):
                path = desktop.at / name
                print(f"--- {name}\n{path.read_text()[-3000:] if path.exists() else 'missing'}")
        finally:
            desktop.stop()
    sys.exit(not good)
