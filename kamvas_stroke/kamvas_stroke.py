#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path

import click

from .stroke_bridge import run_stroke_server
from .stroke_config import StrokeConfig, load_stroke_config
from .stroke_storage import StrokeStorage


def send_control_datagram(socket_path: str, payload: str) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(payload.encode("utf-8"), socket_path)


def _load_effective_config(
    config: Path | None,
    gestures_file: Path | None,
    history_file: Path | None,
) -> StrokeConfig:
    cfg = load_stroke_config(config)
    if gestures_file is not None:
        cfg.gestures_file = gestures_file.expanduser()
    if history_file is not None:
        cfg.history_file = history_file.expanduser()
    return cfg


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "-c",
    "--config",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Path to config.toml.",
)
@click.option(
    "-g",
    "--gestures-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Override gestures JSON file path (e.g. gestures_file.json).",
)
@click.option(
    "-H",
    "--history-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Override history JSON file path (e.g. history_file.json).",
)
@click.option(
    "-v",
    "--verbose",
    is_flag=True,
    default=False,
    help="Enable detailed stroke recognition logging.",
)
@click.pass_context
def cli(
    ctx: click.Context,
    config: Path | None,
    gestures_file: Path | None,
    history_file: Path | None,
    verbose: bool,
) -> None:
    """Kamvas Stroke - $1 Unistroke Recognizer."""
    cfg = _load_effective_config(config, gestures_file, history_file)
    if verbose:
        cfg.verbose = True
    ctx.obj = cfg


@cli.command("serve")
@click.pass_obj
def cmd_serve(cfg: StrokeConfig) -> None:
    """Run the background UNIX socket stroke recognizer daemon."""
    try:
        asyncio.run(run_stroke_server(cfg))
    except KeyboardInterrupt:
        click.echo("\nKamvas Stroke stopped.")


@cli.command("record")
@click.argument("name")
@click.argument("command")
@click.option(
    "--type",
    "action_type",
    type=click.Choice(["command", "key", "text"]),
    default="key",
    show_default=True,
    help="Action type to trigger when recognized.",
)
@click.option(
    "--profile",
    default="",
    help="Restrict gesture to a specific profile (empty = global).",
)
@click.option(
    "--button",
    default="",
    help="Restrict gesture to a specific button (e.g. BTN_LEFT, BTN_RIGHT, BTN_STYLUS).",
)
@click.option(
    "--replace",
    is_flag=True,
    help="Replace an existing template with the same name and profile instead of adding a new example.",
)
@click.pass_obj
def cmd_record(
    cfg: StrokeConfig,
    name: str,
    command: str,
    action_type: str,
    profile: str,
    button: str,
    replace: bool,
) -> None:
    """Arm the running daemon to record the next stroke."""
    prefix = "RECORD_REPLACE" if replace else "RECORD_ARM"
    if button:
        payload = f"{prefix}:{name}|{action_type}|{profile}|{command}||{button}"
    else:
        payload = f"{prefix}:{name}|{action_type}|{profile}|{command}"
    send_control_datagram(cfg.socket_path, payload)
    action_desc = "replacing existing" if replace else "adding example for"
    click.echo(
        f"Armed ({action_desc}) '{name}'. Draw the gesture with your stylus, mouse, or touchpad now."
    )


@cli.command("list")
@click.pass_obj
def cmd_list(cfg: StrokeConfig) -> None:
    """List all recorded gesture templates."""
    storage = StrokeStorage(cfg.gestures_file)
    templates = storage.load_all()
    if not templates:
        click.echo("No recorded gestures.")
        return
    click.echo(
        f"{'ID':<4} | {'Name':<18} | {'Profile':<14} | {'Button':<12} | {'Type':<8} | {'Command':<28} | {'Pts':<5}"
    )
    for g in templates:
        prof = g.profile or "global"
        btn = getattr(g, "button", None) or "Any"
        click.echo(
            f"{(g.id or 0):<4} | {g.name:<18} | {prof:<14} | {btn:<12} | "
            f"{g.action_type:<8} | {g.command:<28} | {len(g.points):<5}"
        )


@cli.command("history")
@click.option("-n", "--limit", type=int, default=15, show_default=True, help="Number of entries to show.")
@click.pass_obj
def cmd_history(cfg: StrokeConfig, limit: int) -> None:
    """Show recent stroke recognition history."""
    if not cfg.history_file.exists():
        click.echo("No history recorded yet.")
        return
    try:
        items = json.loads(cfg.history_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        click.echo("Could not read history file.")
        return
    if not items:
        click.echo("No history recorded yet.")
        return
    click.echo(f"{'Time':<19} | {'Profile':<12} | {'Matched':<18} | {'Score':<6} | {'Pts':<4} | {'Command'}")
    for item in items[: max(1, limit)]:
        click.echo(
            f"{str(item.get('timestamp', '')):<19} | "
            f"{str(item.get('profile', '')):<12} | "
            f"{str(item.get('matched', '')):<18} | "
            f"{float(item.get('score', 0.0)):<6.3f} | "
            f"{int(item.get('raw_points', 0)):<4} | "
            f"{str(item.get('command', ''))}"
        )


@cli.command("delete")
@click.argument("identifier")
@click.pass_obj
def cmd_delete(cfg: StrokeConfig, identifier: str) -> None:
    """Delete a recorded gesture by ID or name."""
    storage = StrokeStorage(cfg.gestures_file)
    if storage.delete_gesture(identifier):
        click.echo(f"Deleted '{identifier}'.")
    else:
        click.echo(f"Gesture '{identifier}' not found.")


def main() -> None:
    cli()


if __name__ == "__main__":
    main()
