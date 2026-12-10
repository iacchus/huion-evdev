#!/usr/bin/env python3

import argparse
import asyncio

from directional_gestures import register_directional_gestures
from kamvas_config import load_toml_config
from kamvas_core import KamvasDaemon
from kamvas_handlers import register_handlers


def build_daemon(config_path: str | None = None) -> KamvasDaemon:
    cfg = load_toml_config(config_path)
    daemon = KamvasDaemon(
        name_keywords=cfg.name_keywords,
        uinput_name=cfg.uinput_name,
        state_file=cfg.state_file,
        notify_enabled=cfg.notify_enabled,
        rescan_interval=cfg.rescan_interval,
        btn_near_tip=cfg.pen_buttons.near_tip,
        btn_middle=cfg.pen_buttons.middle,
        btn_top=cfg.pen_buttons.top,
    )

    for name in cfg.profile_order:
        if name in cfg.profiles:
            daemon.register_profile(cfg.profiles[name], default=(name == cfg.default_profile))
    for name, prof in cfg.profiles.items():
        if name not in daemon.profiles:
            daemon.register_profile(prof, default=(name == cfg.default_profile))

    register_handlers(daemon, cfg)
    register_directional_gestures(daemon, cfg.directional_gestures)
    return daemon


def main() -> None:
    parser = argparse.ArgumentParser(description="Kamvas 13 (Gen 3) Async Event & Profile Daemon")
    parser.add_argument("-c", "--config", help="Path to config.toml", default=None)
    args = parser.parse_args()

    try:
        asyncio.run(build_daemon(args.config).run())
    except KeyboardInterrupt:
        print("\nDaemon stopped.")


if __name__ == "__main__":
    main()
