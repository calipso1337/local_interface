#!/bin/bash
# fit12.sh in.mp4 out.mp4 — сжать до ~12 МБ (для склада)
in="$1"; out="$2"; tmp=$(mktemp -d)
dur=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$in")
vb=$(python3 -c "print(int(11.6*8*1000/$dur - 128))")
cd "$tmp"
ffmpeg -nostdin -loglevel error -y -i "$in" -c:v libx264 -preset slow -b:v ${vb}k -pass 1 -an -f mp4 /dev/null && \
ffmpeg -nostdin -loglevel error -y -i "$in" -c:v libx264 -preset slow -b:v ${vb}k -maxrate $((vb*2))k -bufsize $((vb*4))k -pass 2 \
  -profile:v high -pix_fmt yuv420p -c:a aac -b:a 128k -movflags +faststart "$out"
rm -rf "$tmp"
