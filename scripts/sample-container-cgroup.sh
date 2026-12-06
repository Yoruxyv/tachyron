#!/bin/sh
# Sample the service's own cgroup v2 during its existing health check.
set -eu
directory=$1
group=/sys/fs/cgroup
usage=$(awk '$1 == "usage_usec" {print $2}' "$group/cpu.stat")
memory=$(cat "$group/memory.current")
memory_limit=$(cat "$group/memory.max")
read -r quota period < "$group/cpu.max"
start=$(awk '{sub(/^.*\) /, ""); print $20}' /proc/1/stat)
uptime=$(awk '{printf "%.0f", $1 * 1000000}' /proc/uptime)
utc=$(date +%s)
boot=$(cat /proc/sys/kernel/random/boot_id)
read -r container < /proc/sys/kernel/hostname
umask 022
printf '%s %s %s %s %s %s %s %s %s %s\n' \
  "$boot" "$start" "$uptime" "$utc" "$usage" "$memory" "$memory_limit" "$quota" "$period" "$container" \
  > "$directory/next"
if [ -f "$directory/current" ]; then
  cp "$directory/current" "$directory/previous-next"
  mv "$directory/previous-next" "$directory/previous"
fi
mv "$directory/next" "$directory/current"
