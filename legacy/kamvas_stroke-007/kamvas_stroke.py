#!/usr/bin/env python3
from __future__ import annotations

import argparse
import asyncio
import socket

from stroke_bridge import run_stroke_server
from stroke_config import load_stroke_config
from stroke_storage import StrokeStorage


def send_control_datagram(socket_path: str, payload: str) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(payload.encode("utf-8"), socket_path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Kamvas Stroke - $1 Unistroke Recognizer")
    parser.add_argument("-c", "--config", default=None, help="Path to config.toml")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("serve", help="Run the background UNIX socket stroke recognizer daemon")

    rec_p = sub.add_parser("record", help="Arm the running daemon to record the next stylus stroke")
    rec_p.add_argument("name", help="Template name")
    rec_p.add_argument("command", help="Command, key combo (e.g. 'ctrl+z'), or text")
    rec_p.add_argument("--type", dest="action_type", choices=["command", "key", "text"], default="key")
    rec_p.add_argument("--profile", default="", help="Restrict gesture to a specific profile (empty = global)")
    rec_p.add_argument(
        "--replace",
        action="store_true",
        help="Replace an existing template with the same name and profile instead of adding a new example",
    )

    sub.add_parser("list", help="List all recorded gesture templates")

    del_p = sub.add_parser("delete", help="Delete a recorded gesture by ID or name")
    del_p.add_argument("identifier", help="Gesture ID or name")

    args = parser.parse_args()
    cfg = load_stroke_config(args.config)
    storage = StrokeStorage(cfg.gestures_file)

    if args.cmd == "serve":
        try:
            asyncio.run(run_stroke_server(cfg))
        except KeyboardInterrupt:
            print("\nKamvas Stroke stopped.")
    elif args.cmd == "record":
        prefix = "RECORD_REPLACE" if args.replace else "RECORD_ARM"
        payload = f"{prefix}:{args.name}|{args.action_type}|{args.profile}|{args.command}"
        send_control_datagram(cfg.socket_path, payload)
        action_desc = "replacing existing" if args.replace else "adding example for"
        print(f"Armed ({action_desc}) '{args.name}'. Hold your stylus button and draw the gesture now.")
    elif args.cmd == "list":
        templates = storage.load_all()
        if not templates:
            print("No recorded gestures.")
            return
        print(f"{'ID':<4} | {'Name':<18} | {'Profile':<14} | {'Type':<8} | {'Command':<28} | {'Pts':<5}")
        for g in templates:
            prof = g.profile or "global"
            print(f"{(g.id or 0):<4} | {g.name:<18} | {prof:<14} | {g.action_type:<8} | {g.command:<28} | {len(g.points):<5}")
    elif args.cmd == "delete":
        if storage.delete_gesture(args.identifier):
            print(f"Deleted '{args.identifier}'.")
        else:
            print(f"Gesture '{args.identifier}' not found.")


if __name__ == "__main__":
    main()
