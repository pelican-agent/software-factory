#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
# Every hook of the plugin comes through here, in every project. Starting Python takes over 100 ms, so do it
# only for what can concern the factory: its command, engine, agents and files, and sessions that ran it.
event=$1
input=$(cat)
concerns=
case $event in command) concerns=yes ;; esac
case $input in *factory.py* | *factory:* | *.factory/*) concerns=yes ;; esac
for note in "$CLAUDE_PLUGIN_DATA"/sessions/*; do
  case $input in *"${note##*/}"*) concerns=yes ;; esac
done
[ -n "$concerns" ] || exit 0
if [ "$event" = prompt ]; then # a broken engine must never stop the user from writing
  printf '%s' "$input" | python3 "$CLAUDE_PLUGIN_ROOT/plugin/factory.py" hook prompt 2>/dev/null || exit 0
else
  printf '%s' "$input" | python3 "$CLAUDE_PLUGIN_ROOT/plugin/factory.py" hook "$event"
fi
