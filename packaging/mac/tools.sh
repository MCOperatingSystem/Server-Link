#!/bin/bash
# Puts the programs that come with Server Link for Mac in the folder "tools": ffmpeg (from PyPI's
# imageio-ffmpeg: H.264, Opus, avfoundation, audiotoolbox) and whisper.cpp's whisper-cli (speech to
# text; its model is downloaded the first time it's used), built here so that it runs on every Mac.
set -euo pipefail
mkdir -p tools
python -m pip install --disable-pip-version-check -q imageio-ffmpeg
cp "$(python -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')" tools/ffmpeg
chmod +x tools/ffmpeg
tools/ffmpeg -hide_banner -version | head -1

folder=$(mktemp -d)
git clone -q --depth 1 --branch "$WHISPER" https://github.com/ggml-org/whisper.cpp "$folder/whisper"
cmake -S "$folder/whisper" -B "$folder/build" -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
  -DCMAKE_OSX_DEPLOYMENT_TARGET=14.0 -DGGML_NATIVE=OFF -DGGML_METAL_EMBED_LIBRARY=ON \
  -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_SERVER=OFF >/dev/null
cmake --build "$folder/build" --target whisper-cli -j 4 >"$folder/log" || { tail -40 "$folder/log"; exit 1; }
cp "$folder/build/bin/whisper-cli" tools/
tools/whisper-cli --help 2>&1 | head -3
