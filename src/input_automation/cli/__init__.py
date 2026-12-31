"""CLI entry point for input-automation."""

import contextlib
import json
import logging
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Annotated

import cv2
import typer

from input_automation import __version__
from input_automation.capture.base import CaptureError
from input_automation.capture.factory import BACKEND_NAMES, REAL_BACKENDS, grab_first_frame
from input_automation.devices.discovery import list_devices
from input_automation.devices.keys import resolve_evdev_code
from input_automation.devices.listener import DeviceListener
from input_automation.engine import ScanExecutor, WireGraph
from input_automation.io.bundle import IOBundle
from input_automation.io.capture import CaptureInputProvider
from input_automation.io.evdev import EvdevInputProvider
from input_automation.io.uinput import UinputOutputProvider
from input_automation.output.virtual import (
    RecordingBackend,
    VirtualDevice,
    uinput_available,
)
from input_automation.project import Project, load_project, save_project
from input_automation.project.runner import (
    ProjectRunError,
    check_project,
    run_project,
)
from input_automation.vision.primitives import (
    bar_fill_fraction,
    color_fraction,
    region_crop,
    template_match,
)

app = typer.Typer(help="Automate inputs on Linux (Wayland).")

project_app = typer.Typer(
    help="Create, inspect, validate, and run SPS project files (.yaml/.yml/.json)."
)
app.add_typer(project_app, name="project")


def _print_version(value: bool) -> None:
    if value:
        typer.echo(f"input-automation {__version__}")
        raise typer.Exit()


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    version: bool | None = typer.Option(
        None,
        "--version",
        callback=_print_version,
        is_eager=True,
        help="Show version and exit.",
    ),
    verbose: bool = typer.Option(
        False,
        "--verbose",
        help="Enable debug logging to console (stderr) for troubleshooting.",
    ),
) -> None:
    """Automate inputs on Linux (Wayland) with device- and vision-driven macros.

    Opens the GUI when no command is given.
    """
    if verbose:
        logging.basicConfig(
            level=logging.DEBUG,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
            stream=sys.stderr,
        )
    if ctx.invoked_subcommand is None:
        gui()


@app.command("list-devices")
def list_devices_cmd(
    json_output: bool = typer.Option(False, "--json", help="Output machine-readable JSON."),
) -> None:
    """List connected input devices (keyboard, mouse, touchpad, gamepad)."""
    skipped: list[tuple[str, str]] = []

    def record_error(path: Path, exc: Exception) -> None:
        skipped.append((str(path), str(exc)))

    devices = list_devices(on_error=record_error)
    if skipped:
        typer.echo(
            f"Warning: {len(skipped)} device(s) could not be opened "
            f"(first: {skipped[0][0]}: {skipped[0][1]}). "
            "Hint: add your user to the 'input' group or install the udev rule.",
            err=True,
        )
    if json_output:
        typer.echo(json.dumps([d.as_dict() for d in devices], indent=2))
        return
    if not devices:
        typer.echo("No input devices found.")
        return
    for dev in devices:
        kinds = ", ".join(sorted(dev.kinds))
        typer.echo(f"{dev.path}  {dev.name}  [{kinds}]")


@app.command()
def monitor(
    json_output: bool = typer.Option(False, "--json", help="Output machine-readable JSON events."),
    paths: Annotated[
        list[str] | None,
        typer.Argument(help="Device paths to watch (default: all discoverable devices)."),
    ] = None,
) -> None:
    """Watch input device events in real time. Press Ctrl+C to stop."""
    skipped: list[tuple[str, str]] = []

    def record_error(path: Path, exc: Exception) -> None:
        skipped.append((str(path), str(exc)))

    with DeviceListener(paths, on_error=record_error) as listener:
        if skipped:
            typer.echo(
                f"Warning: {len(skipped)} device(s) could not be opened "
                f"(first: {skipped[0][0]}: {skipped[0][1]}). "
                "Hint: add your user to the 'input' group or install the udev rule.",
                err=True,
            )
        with contextlib.suppress(KeyboardInterrupt):
            for event in listener:
                typer.echo(json.dumps(event.as_dict()) if json_output else event.describe())


@app.command("test-output")
def test_output_cmd(
    key: str = typer.Option("KEY_A", help="Key name to tap (evdev ecodes name, e.g. KEY_A)."),
    move: bool = typer.Option(True, help="Move the mouse in a small square."),
    click: str = typer.Option("", help="Mouse button to click: left, right or middle."),
    dry_run: bool = typer.Option(False, help="Record events instead of sending them."),
) -> None:
    """Send test events through a virtual device (move / click / keys)."""
    code = resolve_evdev_code(key)
    if code is None or key.startswith(("ABS_", "REL_", "BTN_")):
        typer.echo(f"error: unknown key name {key!r}", err=True)
        raise typer.Exit(2)

    if click and click not in ("left", "right", "middle"):
        typer.echo(f"error: unknown button {click!r} (use left/right/middle)", err=True)
        raise typer.Exit(2)

    if not dry_run:
        ok, hint = uinput_available()
        if not ok:
            typer.echo(f"error: {hint}", err=True)
            raise typer.Exit(1)

    backend = RecordingBackend() if dry_run else None
    with VirtualDevice(backend) as device:
        if move:
            for dx, dy in ((40, 0), (0, 40), (-40, 0), (0, -40)):
                device.mouse_move(dx, dy)
                time.sleep(0.05)
        device.key_tap(code)
        if click:
            device.mouse_click(click)

    if isinstance(backend, RecordingBackend):
        typer.echo(f"dry-run: recorded {len(backend.events)} emissions: {backend.describe()}")
    typer.echo("test-output done")


_DEFAULT_SCREENSHOT = Path("screenshot.png")
AUTO_BACKEND = "auto"


@project_app.command("new")
def project_new(
    path: Annotated[
        Path,
        typer.Argument(help="Project file to create (.yaml/.yml/.json)."),
    ],
    name: Annotated[
        str | None,
        typer.Option("--name", help="Project name (default: derived from the file name)."),
    ] = None,
) -> None:
    """Create a new empty project file."""
    project_name = name or path.stem
    try:
        project = Project(name=project_name)
    except ValueError as exc:
        typer.echo(
            f"error: invalid project name {project_name!r}: {exc}", err=True
        )
        raise typer.Exit(2) from None
    if path.exists():
        typer.echo(f"error: {path} already exists", err=True)
        raise typer.Exit(1)
    try:
        save_project(project, path)
    except (OSError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    typer.echo(f"created {path} (project {project_name!r})")


@project_app.command("open")
def project_open(
    path: Annotated[Path, typer.Argument(help="Project file to open.")],
) -> None:
    """Load a project file and print a summary of blocks and wires."""
    try:
        project = load_project(path)
    except (OSError, ValueError) as exc:
        typer.echo(f"error: {path}: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"{path}: project {project.name!r} (v{project.version})")
    typer.echo(f"  blocks: {len(project.blocks)}")
    for block in project.blocks:
        pins = ", ".join(
            f"{pin.name}:{pin.dtype.value} ({pin.direction.value})"
            for pin in block.pins
        ) or "-"
        typer.echo(f"  - {block.id} ({block.type}): {pins}")
    typer.echo(f"  wires: {len(project.wires)}")
    for wire in project.wires:
        typer.echo(
            f"  - {wire.src_block}.{wire.src_pin} -> "
            f"{wire.dst_block}.{wire.dst_pin}"
        )


@project_app.command("validate")
def project_validate(
    path: Annotated[Path, typer.Argument(help="Project file to validate.")],
) -> None:
    """Check that a project file is well-formed and can run."""
    try:
        project = load_project(path)
        check_project(project)
    except ProjectRunError as exc:
        typer.echo(f"{path}: invalid project: {exc.message}", err=True)
        raise typer.Exit(1) from None
    except (OSError, ValueError) as exc:
        typer.echo(f"{path}: invalid project: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(
        f"{path}: ok ({project.name}, "
        f"{len(project.blocks)} blocks, {len(project.wires)} wires)"
    )


@project_app.command("run")
def project_run(
    path: Annotated[Path, typer.Argument(help="Project file to run headless.")],
    cycles: Annotated[
        int,
        typer.Option(
            "--cycles",
            min=1,
            help="Number of scan cycles to execute before exiting. "
            "Ignored when --forever is given.",
        ),
    ] = 1,
    forever: Annotated[
        bool,
        typer.Option(
            "--forever",
            "-f",
            help="Run as a background scan engine: repeat cycles at the fixed "
            "cycle time until interrupted (Ctrl+C). With --evdev/--uinput the "
            "engine reads real devices and writes to virtual uinput devices.",
        ),
    ] = False,
    evdev: Annotated[
        bool,
        typer.Option(
            "--evdev",
            help="Read INPUT block state from real evdev devices "
            "(DEVICE/CODE pins of each INPUT block).",
        ),
    ] = False,
    uinput: Annotated[
        bool,
        typer.Option(
            "--uinput",
            help="Write OUTPUT blocks to real uinput virtual devices "
            "(DEVICE/CODE pins of each OUTPUT block).",
        ),
    ] = False,
    screen: Annotated[
        bool,
        typer.Option(
            "--screen",
            help="Let CAPTURE, PIXEL_COLOR and REGION_COMPARE blocks see the real screen.",
        ),
    ] = False,
) -> None:
    """Headless run: load the project and execute it through the scan engine.

    By default the run is one-shot: execute ``--cycles`` scan cycles (default 1)
    and exit, printing resulting output pin values. Without --evdev, --uinput and
    --screen the run is a simulation (inputs keep defaults, outputs are
    discarded, timers advance by the cycle time), safe on any box.

    With --forever the engine runs as a background scan engine: cycles repeat at
    the fixed cycle time until interrupted, using the real devices and screen
    when those flags are given. Use --verbose to log every cycle.
    """
    try:
        project = load_project(path)
    except (OSError, ValueError) as exc:
        typer.echo(f"error: {path}: {exc}", err=True)
        raise typer.Exit(1) from None
    if forever and cycles != 1:
        typer.echo(
            "error: --forever and --cycles are mutually exclusive", err=True
        )
        raise typer.Exit(1)
    inputs = [EvdevInputProvider()] if evdev else []
    io = IOBundle(
        [*inputs, CaptureInputProvider()] if screen else inputs,
        [UinputOutputProvider()] if uinput else [],
    )
    try:
        if forever:
            _run_forever(project, io)
            return
        results = run_project(
            project,
            cycles=cycles,
            read_inputs=io.read,
            write_outputs=io.write,
            paced=evdev or uinput or screen,
        )
        _report_problems(io, set())
    except ProjectRunError as exc:
        typer.echo(f"error: {exc.message}", err=True)
        raise typer.Exit(1) from None
    finally:
        io.close()
    typer.echo(
        f"project {project.name!r}: {len(project.blocks)} blocks, "
        f"{len(project.wires)} wires — ran {cycles} cycle(s)"
    )
    for block_id in sorted(results):
        outputs = results[block_id]
        if not outputs:
            continue
        pin_values = ", ".join(f"{name}={value!r}" for name, value in outputs.items())
        typer.echo(f"  {block_id}: {pin_values}")


def _report_problems(io: IOBundle, known: set[str]) -> None:
    """Print problems not in ``known`` yet and add them to it."""
    for problem in io.problems:
        if problem not in known:
            known.add(problem)
            typer.echo(f"warning: {problem}", err=True)


def _run_forever(project: Project, io: IOBundle) -> None:
    """Run ``project`` as a background scan engine until interrupted.

    Ctrl+C and SIGTERM (e.g. ``systemctl stop``) end it gracefully, so that no
    key stays pressed. Every cycle is logged at DEBUG level (--verbose).
    """
    graph = check_project(project)
    known: set[str] = set()

    def write(graph: WireGraph) -> None:
        io.write(graph)
        _report_problems(io, known)

    executor = ScanExecutor(graph, read_inputs=io.read, write_outputs=write)
    stop_event = threading.Event()
    io.open(graph)
    typer.echo(f"project {project.name!r}: background scan engine running (Ctrl+C to stop)...")
    previous = signal.signal(signal.SIGTERM, lambda *_args: stop_event.set())
    try:
        executor.run_forever(stop_event)
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGTERM, previous)
    typer.echo(
        f"project {project.name!r}: scan engine stopped after {executor.cycle_count} cycle(s)"
    )


def _parse_color(spec: str) -> tuple[int, int, int]:
    """Parse a ``B,G,R`` color string into a BGR triple."""
    parts = [p.strip() for p in spec.split(",")]
    if len(parts) != 3 or not all(p.lstrip("-").isdigit() for p in parts):
        raise ValueError(f"color must be B,G,R integers, got {spec!r}")
    values = tuple(int(p) for p in parts)
    if not all(0 <= v <= 255 for v in values):
        raise ValueError(f"color channels must be 0-255, got {spec!r}")
    return values[0], values[1], values[2]


def _bgr_range(
    bgr: tuple[int, int, int], tolerance: int
) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Clamp a BGR color +/- per-channel tolerance into an inclusive range."""
    lower = (
        max(0, bgr[0] - tolerance),
        max(0, bgr[1] - tolerance),
        max(0, bgr[2] - tolerance),
    )
    upper = (
        min(255, bgr[0] + tolerance),
        min(255, bgr[1] + tolerance),
        min(255, bgr[2] + tolerance),
    )
    return lower, upper


def _parse_region(spec: str) -> tuple[int, int, int, int] | None:
    """Parse an ``x,y,w,h`` region string; empty means the whole image."""
    if not spec.strip():
        return None
    parts = [p.strip() for p in spec.split(",")]
    if len(parts) != 4 or not all(p.lstrip("-").isdigit() for p in parts):
        raise ValueError(f"region must be x,y,w,h integers, got {spec!r}")
    return (int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3]))


@app.command()
def analyze(
    image: Annotated[Path, typer.Argument(help="Image file to analyze (BGR).")],
    region: str = typer.Option("", help="Restrict analysis to x,y,w,h."),
    color: str = typer.Option("", help="BGR color to measure (B,G,R)."),
    tolerance: int = typer.Option(
        25, min=0, help="Per-channel tolerance around --color."
    ),
    bar: bool = typer.Option(
        False,
        help="With --color: report a horizontal bar's fill fraction"
        " instead of the pixel fraction.",
    ),
    template: Annotated[
        Path | None,
        typer.Option(help="Locate this template image instead of measuring a color."),
    ] = None,
    json_output: bool = typer.Option(False, "--json", help="Output machine-readable JSON."),
) -> None:
    """Analyze an image: color fraction, bar fill, or template location."""
    if color and template is not None:
        typer.echo("error: --color and --template are mutually exclusive", err=True)
        raise typer.Exit(2)
    if not color and template is None:
        typer.echo("error: give --color or --template", err=True)
        raise typer.Exit(2)
    try:
        region_box = _parse_region(region)
        lower_upper: tuple[tuple[int, int, int], tuple[int, int, int]] | None = None
        if color:
            lower_upper = _bgr_range(_parse_color(color), tolerance)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    source = cv2.imread(str(image), cv2.IMREAD_COLOR)
    if source is None:
        typer.echo(f"error: could not read {image}", err=True)
        raise typer.Exit(1)

    result: dict[str, object]
    target = source
    if region_box is not None:
        try:
            target = region_crop(source, *region_box)
        except ValueError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
    if lower_upper is not None:
        value = (
            bar_fill_fraction(target, *lower_upper)
            if bar
            else color_fraction(target, *lower_upper)
        )
        mode = "bar" if bar else "color"
        result = {
            "mode": mode,
            "fraction": round(value, 4),
            "color": color,
            "region": list(region_box) if region_box else None,
        }
        typer.echo(json.dumps(result) if json_output else f"{mode}: {value:.4f}")
        return
    assert template is not None
    needle = cv2.imread(str(template), cv2.IMREAD_COLOR)
    if needle is None:
        typer.echo(f"error: could not read template {template}", err=True)
        raise typer.Exit(1)
    try:
        match = template_match(target, needle)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    left, top = region_box[:2] if region_box is not None else (0, 0)
    x, y = left + match.x, top + match.y  # relative to the whole image
    result = {"mode": "template", "x": x, "y": y, "score": round(match.score, 4)}
    typer.echo(
        json.dumps(result) if json_output else f"template: ({x}, {y}) score={match.score:.4f}"
    )


@app.command()
def gui(
    path: Annotated[Path | None, typer.Argument(help="Project file to open.")] = None,
) -> None:
    """Open the SPS/PLC visual programming GUI (drag-and-drop canvas)."""
    from input_automation.gui.window import run

    run(path)


def _capture_one_frame(backend_name: str, output: Path, json_output: bool) -> None:
    """Grab a single frame from a capture backend and write it as PNG."""
    names = REAL_BACKENDS if backend_name == AUTO_BACKEND else (backend_name,)
    if not set(names) <= set(BACKEND_NAMES):
        choices = ", ".join((AUTO_BACKEND, *BACKEND_NAMES))
        typer.echo(
            f"error: unknown capture backend {backend_name!r} (available: {choices})", err=True
        )
        raise typer.Exit(2)
    try:
        frame = grab_first_frame(names)
    except CaptureError as exc:
        # mutter/portal need a desktop session + system GStreamer/PyGObject
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    try:
        written = cv2.imwrite(str(output), frame.image)
    except cv2.error:  # unknown file extension
        written = False
    if not written:
        typer.echo(f"error: could not write {output}", err=True)
        raise typer.Exit(1)
    if json_output:
        info = {"path": str(output), "width": frame.width, "height": frame.height}
        typer.echo(json.dumps({**info, "backend": backend_name}))
    else:
        typer.echo(f"saved {output} ({frame.width}x{frame.height})")


@app.command("capture")
@app.command("screenshot", hidden=True)
def capture(
    output: Annotated[
        Path,
        typer.Option("--output", "-o", help="PNG file to write."),
    ] = _DEFAULT_SCREENSHOT,
    backend: Annotated[
        str,
        typer.Option(
            "--backend",
            help=f"Capture backend ({', '.join(BACKEND_NAMES)}). '{AUTO_BACKEND}' takes the "
            "first that can see the real screen; 'mock' is a test image.",
        ),
    ] = AUTO_BACKEND,
    json_output: bool = typer.Option(False, "--json", help="Print metadata as JSON."),
) -> None:
    """Capture one frame and save it as PNG."""
    _capture_one_frame(backend, output, json_output)
