#!/usr/bin/env zsh

kamvas-gui \
  --minimized \
  --config        ~/git-stuff/huion-evdev/local/config_stroke.toml \
  --daemon-config ~/git-stuff/huion-evdev/local/config_daemon.toml \
  --gestures-file ~/git-stuff/huion-evdev/local/gestures.json \
  --history-file  ~/git-stuff/huion-evdev/local/history.json \
  --state-file    ~/git-stuff/huion-evdev/local/kamvas_daemon_state.json


  # --config        ~/git-stuff/huion-evdev/local/config_stroke.toml \
  # --daemon-config ~/git-stuff/huion-evdev/local/config_daemon.toml \
  # --gestures-file ~/git-stuff/huion-evdev/local/gestures.json \
  # --history-file  ~/git-stuff/huion-evdev/local/history.json \
  # --state-file    ~/git-stuff/huion-evdev/local/kamvas_daemon_state.json
