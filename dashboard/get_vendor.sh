#!/bin/sh
# Download the two browser libraries the dashboard needs (pinned versions, MIT licensed).
# Run once from anywhere: sh dashboard/get_vendor.sh
set -e
cd "$(dirname "$0")/vendor"
THREE=0.160.0
MQTT=5.10.1
fetch() {
  if command -v curl >/dev/null 2>&1; then curl -fsSL "$1" -o "$2"; else wget -q "$1" -O "$2"; fi
  echo "  $2"
}
echo "Downloading into dashboard/vendor/"
fetch "https://cdn.jsdelivr.net/npm/three@${THREE}/build/three.module.js" three.module.js
fetch "https://cdn.jsdelivr.net/npm/three@${THREE}/examples/jsm/controls/OrbitControls.js" OrbitControls.js
fetch "https://cdn.jsdelivr.net/npm/mqtt@${MQTT}/dist/mqtt.min.js" mqtt.min.js
echo "Done."
