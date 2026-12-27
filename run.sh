#!/bin/bash
# Starts everything. Each part restarts on its own, so one crash doesn't take down the rest.
cd "$(dirname "$0")"
export DISPLAY=:99 LIBGL_ALWAYS_SOFTWARE=1 QT_QPA_PLATFORM=xcb
keep() { while true; do "$@"; sleep 3; done & }
rm -f /tmp/.X99-lock
# the overlay browser refuses to start over a lock left by a previous container
rm -f "$HOME"/.config/obs-studio/plugin_config/obs-browser/Singleton*
keep Xvfb :99 -screen 0 1280x720x24 -nolisten tcp
sleep 2
keep ./bin/mediamtx mediamtx.yml
keep obs --disable-shutdown-check --multi
command -v x11vnc >/dev/null && keep x11vnc -display :99 -localhost -forever -shared -quiet -nopw
command -v websockify >/dev/null && keep websockify --web /usr/share/novnc 0.0.0.0:6080 127.0.0.1:5900
keep python3 toolkit.py
sleep 10
(cd noalbs && keep ../bin/noalbs; wait) &
wait
