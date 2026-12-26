# CaseGlow

Makes the lights in an NZXT case, and WiZ bulbs in the room, follow what you are doing on Windows:

- **Video or game:** the lights follow the colours on screen, and bass adds a small pulse. In games, spells and explosions flash in their own colour.
- **Music or other sound:** the lights move with the beat.
- **Nothing playing:** a slow, dim colour drift.

It runs as an icon by the clock with Settings, Pause and Quit.

> This is an independent project. It is not made, approved or supported by NZXT, WiZ, Philips or Signify. Use it at your own risk.

> **Flashing lights:** beats, spells and explosions make the lights flash. If anyone is sensitive to that, turn on [Normal white light](#normal-white-light), or set "Bass pulse" and "Ability flash" to 0.

## What it works with

| Controller | USB ID | State |
|---|---|---|
| Smart Device V1 | `1E71:1714` | Tested on one H710i with two 10-LED strips, firmware 1.7 |
| Smart Device V2 | `1E71:2006`, `200D`, `200F` | Written from other projects' protocol notes, **not tested** |
| HUE 2, HUE 2 Ambient, RGB & Fan Controller | `1E71:2001`, `2002`, `2009`, `200E`, `2010` | Same, **not tested** |

Windows 10 or 11 and Python 3.11 or newer. Tested with Python 3.14 on Windows 11.

## Start it

1. Quit NZXT CAM from its icon by the clock. Two programs cannot control the lights at once; while CAM is open, CaseGlow waits.
2. Double-click `start.cmd`. The first start installs what it needs into this folder.
3. Click the icon by the clock for the settings.

**Fans:** CaseGlow never sends fan commands. If CAM runs fan curves for you, they stop reacting to temperature while CAM is closed. Check your temperatures before you leave CAM closed for long.

## Settings

Use the settings window, or edit `settings.toml`, which the first start creates. Changes apply within a second. You can set brightness, colour strength, speed, bass pulse and ability flash for videos, for all games, and for single games.

- Full-screen programs other than browsers and video players count as games.
- A video in a normal window counts when its title contains a name from your list, such as `youtube`.
- Some streaming services show a black picture to screen capture. The lights then follow the sound.

## Normal white light

Tick "Normal white light" in the settings window, or right-click the icon by the clock, to turn off all colours, sound and flashes at once. The case turns steady white and each WiZ bulb goes back to its normal setting. It stays that way, also after a restart, until you untick it. Your other settings are kept.

## WiZ lights

Tick "WiZ lights follow videos and games" in the settings window and the WiZ bulbs on your home network join in. Tick "and music" to let other sound move them too. Tested with one colour bulb.

- Each bulb shows one colour, blended from the whole picture. All WiZ colour bulbs found on the network follow.
- "Bass pulse" under "WiZ lights" sets how strongly sound moves the bulbs. 0 turns that off for videos and games.
- When nothing is playing, or you pause or quit, each bulb goes back to its normal setting. A bulb that is off stays off.
- It talks to the bulbs directly, with no account. "Allow local communication" must be on in the WiZ app.

Fast scenes can make a room light flicker. Lower "Bass pulse" for the WiZ lights, or untick them, if anyone is sensitive to flashing lights.

## Privacy

The screen and sound are read in memory to work out colours. Nothing leaves your home network; only colours are sent, to your case and WiZ bulbs. Pictures are saved only if you run `case_lights.py --details` for troubleshooting, in the `snapshots` folder and only for games listed in your settings.

## For developers

`case_lights.py` has the lights, screen, sound and colour code and also runs alone (`--test`, `--simulate`). `app.py` has the icon and window. `wiz.py` talks to WiZ bulbs. Tests need no hardware:

```
.venv\Scripts\python.exe -m unittest discover tests
```

## How it was made

The code was written with AI help, including Claude by Anthropic. The project's owner directed it and checked the lights on a real case and a real bulb. Please read the code before you rely on it, and report anything odd.

## Thanks

The controller commands were worked out by the [liquidctl](https://github.com/liquidctl/liquidctl) and [OpenRGB](https://gitlab.com/CalcProgrammer1/OpenRGB) projects.

## Licence

[GNU General Public License v3.0](LICENSE). You may use, change and share it; if you share a changed version, share its code under the same licence. There is no warranty.
