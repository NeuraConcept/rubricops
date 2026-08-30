#!/usr/bin/env bash
set -euo pipefail

mkdir -p output

ffmpeg -hide_banner -loglevel error -y -f lavfi -i "flite=textfile=docs/demo-narration.txt:voice=slt" \
  -af atempo=0.7 -ar 48000 -ac 1 output/narration.wav

ffmpeg -hide_banner -loglevel error -y \
  -loop 1 -t 80 -i architecture.png \
  -loop 1 -t 100 -i rubricops-ambiguous-trace.png \
  -loop 1 -t 75 -i architecture.png \
  -i output/narration.wav \
  -filter_complex "[0:v]scale=1280:720,setsar=1[v0];[1:v]scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,setsar=1[v1];[2:v]scale=1280:720,setsar=1[v2];[v0][v1][v2]concat=n=3:v=1:a=0[v]" \
  -map "[v]" -map 3:a -shortest -r 15 -pix_fmt yuv420p \
  -c:v libx264 -preset ultrafast -crf 24 -c:a aac -b:a 128k \
  output/rubricops-demo.mp4
