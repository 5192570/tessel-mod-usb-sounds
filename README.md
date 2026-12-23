# USB sounds

A mod for the [Tessel](https://github.com/GloriousEggroll/tessel-desktop) desktop, for use with tessel-mods. It plays a
sound when a USB device is plugged in or out, and shows a notification with an Open button for drives. Its options:

- **Sound for plugging in** and **Sound for unplugging**: Soft, Wood, Glass, the standard Linux sound, no sound, or a sound
  file of yours.
- **Volume of these sounds, in percent**
- **Show a notification for drives**: Open mounts the drive and shows it in the file manager.

A hub and everything behind it make one sound. It stays silent just after you sign in and after a sleep.

## This mod runs a program

Unlike a mod that only changes how things look, this one is a small program, [helper.py](helper.py). It runs in the background
with your rights while the mod is on, so tessel-mods shows it to you and asks before you add it. The program

- listens to udev and UDisks for USB devices and drives,
- plays sounds with `pw-play` and shows notifications,
- mounts a drive only when you press Open, and then opens its folder,
- writes only its own sounds, in `~/.local/state/tessel-mods/usb-sounds`, and
- does not use the internet.

## The sounds

Soft, Wood and Glass were made for this mod. They are recipes in `helper.py`, turned into sound files on your computer, and
have the same licence as the rest. "Linux standard" plays the sounds of the freedesktop sound theme if your system has them. They
are not part of this repository.

## Needs

tessel-mods 0.2.0 or newer, PipeWire's `pw-play`, UDisks and python3-gobject with GUdev. Tested with tessel-notifications
0.1.0-7. A drive without a readable file system gets a sound but no notification.

Not made or endorsed by the Tessel project. Licence: GPL 3 or later.

## Test

With a copy of tessel-mods whose loader is built:

    TESSEL_MODS=/path/to/tessel-mods python3 tests/test_usb_sounds.py
