#!/usr/bin/env bash
# build.sh <webgpu checkout>: builds app.wasm. Needs wasixcc. See README.md.
set -euo pipefail
webgpu=$(cd "${1:?usage: build.sh <webgpu checkout>}" && pwd)
cd "$(dirname "${BASH_SOURCE[0]}")"
bash "$webgpu/guest/build.sh"  # libwebgpu.a, if it isn't up to date
wasixcc --target=wasm32-wasix -O2 -Wall -Wextra -Werror -I"$webgpu/include" src/main.c \
  -L"$webgpu/lib/wasm32-wasix" -lwebgpu -o app.wasm
