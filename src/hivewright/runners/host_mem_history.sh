#!/bin/bash
# Per-minute host memory history (coordinator 2026-11-24): MemAvailable, MemFree, swap, top RSS processes of this container
B="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$(python3 "$B/hw_config.py" state_dir)/host_mem_history.csv"
[ -s "$OUT" ] || echo "utc,mem_avail_gb,mem_free_gb,swap_free_gb,load1,container_rss_gb,top3" > "$OUT"
while true; do
  read ma mf sf < <(awk '/MemAvailable/{a=$2}/MemFree/{f=$2}/SwapFree/{s=$2}END{printf "%.1f %.1f %.2f", a/1048576, f/1048576, s/1048576}' /proc/meminfo)
  l=$(cut -d' ' -f1 /proc/loadavg)
  rss=$(ps -eo rss --no-headers | awk '{s+=$1}END{printf "%.1f", s/1048576}')
  top=$(ps -eo rss,comm --sort=-rss --no-headers | head -3 | awk '{printf "%s:%.0fG ", $2, $1/1048576}')
  echo "$(date -u +%FT%TZ),$ma,$mf,$sf,$l,$rss,$top" >> "$OUT"
  sleep 60
done
