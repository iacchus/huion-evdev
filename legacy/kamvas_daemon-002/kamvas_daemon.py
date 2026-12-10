#!/usr/bin/env python3

import asyncio

from directional_gestures import register_directional_gestures
from kamvas_core import KamvasDaemon
from kamvas_handlers import register_handlers
from kamvas_profiles import PROFILE_ORDER, PROFILES


def build_daemon() -> KamvasDaemon:
    daemon = KamvasDaemon(notify_enabled=True)
    for name in PROFILE_ORDER:
        daemon.register_profile(PROFILES[name], default=(name == PROFILE_ORDER[0]))
    register_handlers(daemon)
    register_directional_gestures(daemon)
    return daemon


if __name__ == "__main__":
    try:
        asyncio.run(build_daemon().run())
    except KeyboardInterrupt:
        print("\nDaemon encerrado.")
