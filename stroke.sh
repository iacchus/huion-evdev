#!/usr/bin/env zsh

kamvas_stroke \
  --config ~/git-stuff/huion-evdev/local/config_stroke.toml \
  --gestures-file ~/git-stuff/huion-evdev/local/gestures.json \
  --history-file ~/git-stuff/huion-evdev/local/history.json \
  serve


  # --config ~/git-stuff/huion-evdev/local/config_stroke.toml \
  # --daemon-config ~/git-stuff/huion-evdev/local/gestures.json/config_daemon.toml \
  # --gestures-file ~/git-stuff/huion-evdev/local/gestures.json \
  # --history-file ~/git-stuff/huion-evdev/local/history.json \
  # --state-file ~/git-stuff/huion-evdev/local/kamvas_daemon_state.json
