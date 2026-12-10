#!/bin/bash
# ExoProfiler bridge control.
#
# The bridge binds every interface in LAN mode, so the dashboard is reachable from
# any machine on the network. The address to use is the Bonjour name
# (http://<this-mac>.local:9091/), which follows the Mac when the WiFi changes —
# the raw IP does not.
#
#   ./profiler.sh install    install the launch agent (starts at login, restarts on crash)
#   ./profiler.sh start      start the bridge now (foreground of this command's life)
#   ./profiler.sh stop       stop the bridge
#   ./profiler.sh restart    restart the bridge
#   ./profiler.sh status     show whether it is running and print the URLs
#   ./profiler.sh uninstall  remove the launch agent
#
# Environment:
#   EXOPROFILER_PORT       WebSocket port (HTTP is always this + 1). Default 9090.
#   EXOPROFILER_DEVICE     adb serial to tail logcat from. Default: auto (first device).
#   EXOPROFILER_ALLOW_LAN  1 (default) binds every interface; 0 binds localhost only.

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${EXOPROFILER_PORT:-9090}"
HTTP_PORT=$((PORT + 1))
LABEL="com.exoprofiler.bridge"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG_DIR="$HOME/Library/Logs/ExoProfiler"
PID_FILE="$HOME/.exoprofiler-bridge.pid"

mac_host() { scutil --get LocalHostName 2>/dev/null || hostname; }
lan_ip() {
  ipconfig getifaddr en0 2>/dev/null || \
  ipconfig getifaddr en1 2>/dev/null || \
  (ipconfig getifaddr en2 2>/dev/null || echo "")
}

bridge_pids() { pgrep -f "bridge/bridge.py" 2>/dev/null; }

is_running() { [ -n "$(bridge_pids)" ]; }

wait_for_port() {
  local port="$1" tries=40
  while [ $tries -gt 0 ]; do
    if nc -z 127.0.0.1 "$port" >/dev/null 2>&1; then return 0; fi
    sleep 0.25; tries=$((tries - 1))
  done
  return 1
}

print_urls() {
  local host ip
  host="$(mac_host)"
  ip="$(lan_ip)"
  echo ""
  echo "  ExoProfiler bridge is running."
  echo "  ---------------------------------------------------------------"
  echo "  Dashboard (this Mac):  http://localhost:${HTTP_PORT}/"
  echo "  Dashboard (LAN name):  http://${host}.local:${HTTP_PORT}/    <- use this from another device"
  [ -n "$ip" ] && echo "  Dashboard (LAN IP):    http://${ip}:${HTTP_PORT}/    (changes with WiFi)"
  echo "  Live ingest (WS):      ws://${host}.local:${PORT}/"
  echo "  ---------------------------------------------------------------"
  echo "  Sessions: http://localhost:${HTTP_PORT}/uploaded-files"
  echo ""
}

start_foreground() {
  mkdir -p "$LOG_DIR"
  cd "$HERE" || exit 1
  export EXOPROFILER_ALLOW_LAN="${EXOPROFILER_ALLOW_LAN:-1}"
  unset EXOPROFILER_UPLOAD_TOKEN
  unset EXOPROFILER_LIVE_TOKEN
  echo "▶ starting bridge on WS ${PORT} / HTTP ${HTTP_PORT} (LAN=${EXOPROFILER_ALLOW_LAN})"
  python3 -u bridge/bridge.py "" "$PORT" 2>&1 | tee -a "$LOG_DIR/bridge.log"
}

stop_bridge() {
  local pids
  pids="$(bridge_pids)"
  if [ -n "$pids" ]; then
    echo "■ stopping bridge (pids: $(echo "$pids" | tr '\n' ' '))"
    kill $pids 2>/dev/null
    sleep 1
    pids="$(bridge_pids)"
    [ -n "$pids" ] && kill -9 $pids 2>/dev/null
  fi
  rm -f "$PID_FILE"
}

install_agent() {
  mkdir -p "$HOME/Library/LaunchAgents" "$LOG_DIR"
  local python_bin
  python_bin="$(command -v python3)"
  cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$python_bin</string>
    <string>-u</string>
    <string>$HERE/bridge/bridge.py</string>
    <string></string>
    <string>$PORT</string>
  </array>
  <key>WorkingDirectory</key><string>$HERE</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>EXOPROFILER_ALLOW_LAN</key><string>${EXOPROFILER_ALLOW_LAN:-1}</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$LOG_DIR/bridge.log</string>
  <key>StandardErrorPath</key><string>$LOG_DIR/bridge.err.log</string>
</dict>
</plist>
PLISTEOF
  launchctl unload "$PLIST" 2>/dev/null
  launchctl load "$PLIST"
  sleep 2
  echo "✓ launch agent installed: $PLIST"
  echo "  The bridge now starts at login and restarts itself if it dies."
}

uninstall_agent() {
  launchctl unload "$PLIST" 2>/dev/null
  rm -f "$PLIST"
  echo "✓ launch agent removed"
}

case "${1:-status}" in
  install)
    install_agent
    print_urls
    ;;
  uninstall)
    uninstall_agent
    stop_bridge
    ;;
  start)
    stop_bridge
    start_foreground
    ;;
  stop)
    stop_bridge
    echo "✓ stopped"
    ;;
  restart)
    stop_bridge
    if [ -f "$PLIST" ]; then
      launchctl kickstart -k "gui/$(id -u)/$LABEL" 2>/dev/null
      sleep 2
    else
      start_foreground &
      sleep 2
    fi
    wait_for_port "$HTTP_PORT" && print_urls || echo "⚠ bridge did not come up — see $LOG_DIR/bridge.err.log"
    ;;
  status)
    if is_running; then
      echo "✓ bridge running (pids: $(bridge_pids | tr '\n' ' '))"
      wait_for_port "$HTTP_PORT" && print_urls
    else
      echo "✗ bridge not running. Start it with: ./profiler.sh start"
      exit 1
    fi
    ;;
  *)
    echo "usage: $0 {install|uninstall|start|stop|restart|status}" >&2
    exit 2
    ;;
esac
