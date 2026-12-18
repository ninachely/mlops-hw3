#!/bin/sh
set -eu
test "$(uname -sm)" = "Darwin arm64" || { echo 'For other platforms use MODE=docker'; exit 1; }
if [ ! -x .local/llama/build/bin/llama-server ]; then
    curl -fsSL --retry 4 https://github.com/ggml-org/llama.cpp/releases/download/b6780/llama-b6780-bin-macos-arm64.zip -o .local/llama.zip
    echo "69cd822538e8d45eca3650d35ee2d544f415188a8832453aff06aa673e59b156  .local/llama.zip" | shasum -a 256 -c -
    unzip -qo .local/llama.zip -d .local/llama
fi
