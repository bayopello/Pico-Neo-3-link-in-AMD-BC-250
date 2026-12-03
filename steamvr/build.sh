#!/bin/bash
# Compila driver_picodp.so (g++ del host basta; no hace falta cmake).
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p picodp/bin/linux64
g++ -std=c++17 -O2 -fPIC -shared -fvisibility=hidden -Wall -Wextra -Wno-unused-parameter \
    -Ithird_party/openvr -o picodp/bin/linux64/driver_picodp.so src/driver_picodp.cpp -lpthread
echo "OK: $(pwd)/picodp/bin/linux64/driver_picodp.so"
