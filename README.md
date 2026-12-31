# input-automation

Automate inputs on Linux (Wayland) the way a PLC is programmed: drag function
blocks onto a canvas, wire their pins, press Run. Blocks read keys, buttons,
axes and the screen; logic, timers and counters combine them; virtual keyboards
and mice carry out the result.

A pure-Python engine runs the diagram in a fixed cycle, like a Siemens S7:
read inputs → evaluate blocks in dependency order → write outputs. The same
engine runs in the GUI and headless from the command line.

GNOME on Wayland is the primary target; wlroots-based compositors are
best-effort. Linux only.

## Install

Fedora/RHEL:

```bash
git clone https://github.com/SebastianDeOliveiraSpitz/input-automate
cd input-automate
sudo ./install/system-setup.sh   # build and capture packages, uinput udev rule, 'input' group
# log out and back in so the group change applies
pipx install --system-site-packages .
```

`--system-site-packages` is needed for screen capture: PyGObject (`gi`) and
GStreamer come from the system, not from PyPI. Everything else works without
it. For development use `pipx install --system-site-packages -e .`.

To update, run this in the project folder:

```bash
git pull
pipx uninstall input-automation && pipx install --system-site-packages .
```

`system-setup.sh` can be run repeatedly. It adds your user to the `input`
group, which lets **every program you run** read all input devices.

## The editor

```bash
input-automation                      # open the editor
input-automation gui [project.yaml]   # open it with a project
```

![The editor with a running project](docs/editor.png)

- **Add a block:** drag it from the list on the left, or double-click it. The
  search field (Ctrl+F) also finds PLC names such as `TON`.
- **Wire:** drag from an output pin (right) to an input pin (left), or click one
  after the other. Pins that fit light up. An output can feed many inputs; an
  input takes one wire. Loops are refused.
- **Move a wire:** click it, then click the pin it should go to instead.
- **Delete:** select blocks or a wire and press Del.
- **Undo and redo:** Ctrl+Z and Ctrl+Shift+Z, up to 200 steps.
- **Copy:** Ctrl+C, Ctrl+X, Ctrl+V and Ctrl+D (duplicate) work on the selected
  blocks and the wires between them, also between two windows. The clipboard
  holds a project file as text, so the examples below can be pasted directly.
  Drag a box to select several blocks; right-click for a menu.
- **Look around:** scroll, or drag with the middle mouse button. Ctrl + scroll
  zooms, Ctrl+9 shows everything.
- **Set values:** select a block and use the panel on the right, where you can
  also rename it. *Record Key…* fills in the next key you press; *Select…* and
  *Pick Pixel…* let you choose on a picture of your screen.
- **Run (F5):** starts the engine, 20 cycles per second. Signals that are on turn
  green, and the status bar names missing devices. Changing the diagram stops the
  engine; moving blocks does not.

The editor follows the desktop's light/dark setting and accent color; the ≡ menu
can fix it to light or dark. It also lists all keyboard shortcuts.

Projects are YAML files, by default in `~/.config/input-automate/projects/`.

The program only listens: a key that triggers something still reaches the
focused application too.

## Command line

```bash
input-automation list-devices               # connected input devices
input-automation monitor                    # show live events (Ctrl+C stops)
input-automation test-output                # move the mouse and tap a key virtually
input-automation capture -o shot.png        # save one picture of the screen
input-automation analyze shot.png --color 0,0,255 --region 100,100,200,150 [--bar]
input-automation analyze shot.png --template icon.png
input-automation project new|open|validate file.yaml
input-automation project run file.yaml [--cycles N | --forever] [--evdev] [--uinput] [--screen]
```

`project run` is a harmless simulation by default: inputs keep their defaults
and outputs go nowhere. `--evdev` reads real devices, `--uinput` creates virtual
ones, `--screen` looks at the real screen. For unattended operation:

```bash
input-automation project run examples/volume-down.yaml --forever --evdev --uinput
```

## Blocks

Pins have a type: bool, int, float or string. Only equal types can be wired,
except that an int output also fits a float input. A pin without a wire uses the
constant from the Properties panel.

### Logic

| Block | Inputs | Outputs | Behavior |
|---|---|---|---|
| `AND`, `OR`, `XOR` | IN1, IN2 (bool) | Q (bool) | logical combination |
| `NOT` | IN (bool) | Q (bool) | inverse of IN |
| `SR` | S, R (bool) | Q (bool) | S sets, R resets, R wins |
| `TOGGLE` | IN (bool) | Q (bool) | each press flips Q |
| `EQ`, `NE`, `LT`, `GT` | IN1, IN2 (float) | Q (bool) | IN1 =, ≠, <, > IN2 |
| `THRESHOLD` | IN, LIMIT (float) | Q (bool) | IN ≥ LIMIT |
| `MUX` | SEL (bool), IN1, IN2 (float) | Q (float) | IN2 while SEL is true, else IN1 |
| `PASS` | IN (float) | Q (float) | IN unchanged |

The editor shows readable names: `TON` is "On Delay", its pin `PT` is "Time". Point
at a block to see the short names, which project files use.

A comparison without a value on one of its inputs is false.

### Timers and counters

| Block | Inputs | Outputs | Behavior |
|---|---|---|---|
| `TON` | IN (bool), PT (s) | Q (bool), ET (s) | on-delay: Q once IN was true for PT |
| `TOF` | IN (bool), PT (s) | Q (bool), ET (s) | off-delay: Q stays on for PT after IN |
| `TP` | IN (bool), PT (s) | Q (bool), ET (s) | pulse: Q for exactly PT after a press |
| `CLK` | IN (bool), PERIOD, ON (s) | Q (bool), ET (s) | Q for the first ON seconds of each PERIOD |
| `CTU` | CU, R (bool), PV (int) | Q (bool), CV (int) | counts presses of CU; Q while CV ≥ PV; R resets |

Timers also have a `DT` pin: the seconds per cycle. Leave it at 0 and they
follow the real clock.

### Inputs and outputs

| Block | Inputs | Outputs | Behavior |
|---|---|---|---|
| `INPUT` | DEVICE, CODE | Q (bool), VALUE (int) | Q while the key or button CODE is down |
| `OUTPUT` | DEVICE, CODE, Q (bool), VALUE (int) | – | holds CODE down while Q is true |
| `CAPTURE` | REGION, UNIT, MODE, COLOR, TOLERANCE, LIMIT, TEMPLATE | VALUE (0..1), Q (bool) | measures a part of the screen; Q while VALUE ≥ LIMIT |
| `PIXEL_COLOR` | X, Y, COLOR, TOLERANCE | VALUE (0 or 1), Q (bool) | Q while the pixel has the color |
| `REGION_COMPARE` | REGION, MODE, REFERENCE, TOLERANCE | VALUE (0..1), Q (bool) | compares a part of the screen; Q while VALUE ≥ TOLERANCE |

- **CODE** is a Linux name such as `KEY_Q`, `BTN_LEFT` or `ABS_X`. For an axis,
  VALUE is its position (or the movement since the last cycle for `REL_…`).
- **DEVICE** of an `INPUT` is a device name, a path like `/dev/input/event3`, or
  empty for any device. Prefer names: paths change between reboots.
- **DEVICE** of an `OUTPUT` names the virtual device to create; empty means
  `virtual-keyboard`. If several outputs share a key, it is down while any of
  them is on. `REL_…` axes move by VALUE **in every cycle** while Q is true.
- **REGION** is `x,y,width,height` in pixels of the screen, or in percent with
  UNIT `percent`; empty means the whole screen.
- **COLOR** is `blue,green,red`, each 0..255.
- **MODE** of `CAPTURE`: `color` (share of matching pixels), `bar` (fill level
  of a horizontal bar), `threshold` (brightness), `template` (best match of the
  image file TEMPLATE).
- **MODE** of `REGION_COMPARE`: `diff` (share of pixels changed since the last
  frame), `shape` (similarity to the last frame, ignoring color), `template`
  (match with the image file REFERENCE).

## Project files

The editor writes them, but they are easy to write by hand: list the blocks,
the parameters that differ from the defaults, and the wires. `position` is
optional. Check a file with `input-automation project validate file.yaml`.

**Remap with a delay** – hold Q for two seconds to press F12:

```yaml
name: hold-q
blocks:
  - { id: q, type: INPUT, parameters: { CODE: KEY_Q } }
  - { id: delay, type: TON, parameters: { PT: 2.0 } }
  - { id: f12, type: OUTPUT, parameters: { CODE: KEY_F12 } }
wires:
  - { src_block: q, src_pin: Q, dst_block: delay, dst_pin: IN }
  - { src_block: delay, src_pin: Q, dst_block: f12, dst_pin: Q }
```

**React to the screen** – press H while less than 30 % of a red bar is left:

```yaml
name: low-health
blocks:
  - id: health
    type: CAPTURE
    parameters: { MODE: bar, REGION: "100,100,200,20", COLOR: "0,0,255" }
  - { id: low, type: LT, parameters: { IN2: 0.3 } }
  - { id: h, type: OUTPUT, parameters: { CODE: KEY_H } }
wires:
  - { src_block: health, src_pin: VALUE, dst_block: low, dst_pin: IN1 }
  - { src_block: low, src_pin: Q, dst_block: h, dst_pin: Q }
```

[`examples/volume-down.yaml`](examples/volume-down.yaml) taps a key three times
per press, using a pulse and a clock. YAML 1.1 reads a bare `ON` as "true", so
write the `CLK` pin as `"ON"` in quotes.

## Troubleshooting

- **No devices, or "cannot read"**: you are not in the `input` group yet. Run
  `system-setup.sh`, then log out and in again.
- **`/dev/uinput` is not writable**: run `system-setup.sh` again; it installs the
  udev rule and loads the `uinput` module.
- **Screen capture fails**: it needs a desktop session with PipeWire, and an
  install with `--system-site-packages`. On GNOME it works without asking; other
  desktops show their screen-sharing dialog.
- **Something else**: `input-automation --verbose …` logs details.

## Development

```bash
pip install -e ".[dev]"
ruff check . && mypy src && pytest
```

The tests need no display, devices or privileges. The layers are `engine/`
(blocks, wires, scan cycle; no GUI or IO), `project/` (files and headless runs),
`io/`, `devices/`, `output/` and `capture/` (hardware), and `gui/`. `io/mock.py`
has stand-ins for the devices. See `AGENTS.md` for the architecture and rules.

## License

Apache-2.0 — see [LICENSE](LICENSE).
