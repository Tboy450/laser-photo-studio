#!/usr/bin/env bash
# Background control for Laser Photo Studio (dev18 or later), from Git Bash. No mouse, no window comes forward.
#   studio-press.sh status | connect | disconnect | keep_zero | run_camera_check --bed-clear | stop_check
#   studio-press.sh set_zero --head-on-mark
#   studio-press.sh start_burn --approved --name "<open jig's file name>"     only when the user has said to run it now
# --pid N picks a window when more than one Studio is open.
set -u
pid=""; cmd=""; clear=false; mark=false; approved=false; open_name=""
while [ $# -gt 0 ]; do
  case "$1" in
    --pid) pid="$2"; shift;;
    --name) open_name="$2"; shift;;
    --bed-clear) clear=true;;
    --head-on-mark) mark=true;;
    --approved) approved=true;;
    *) cmd="$1";;
  esac
  shift
done
case "$cmd" in
  status|connect|disconnect|keep_zero|set_zero|run_camera_check|stop_check|start_burn) ;;
  *) echo "Which button? See the top of this file."; exit 2;;
esac
if [ -z "$pid" ]; then
  mapfile -t found < <(tasklist //FI "IMAGENAME eq Laser Photo Studio.exe" //FO CSV //NH | tr -d '\r' | awk -F'","' '/^"Laser/{print $2}')
  [ ${#found[@]} -eq 1 ] || { echo "Studio programs open: ${#found[@]} (${found[*]:-none}). Pick one with --pid."; exit 3; }
  pid="${found[0]}"
fi
dir="$(cygpath -u "${LASER_PHOTO_STUDIO_DATA_DIR:-$LOCALAPPDATA/Laser Photo Studio}")/Remote"
[ -d "$dir" ] || { echo "This Studio doesn't have background control yet."; exit 4; }
file="$dir/$pid-$(date +%s%N)"
quoted="$(printf '%s' "$open_name" | sed 's/[\\"]/\\&/g')"
printf '{"command": "%s", "at": %s, "bed_clear": %s, "head_on_mark": %s, "approved": %s, "name": "%s"}' \
  "$cmd" "$(date +%s.%N)" "$clear" "$mark" "$approved" "$quoted" > "$file.tmp"
mv "$file.tmp" "$file.json"
for _ in $(seq 300); do
  if [ -f "$file.reply" ]; then
    cat "$file.reply"; echo
    grep -q '^ "ok": true' "$file.reply"; ok=$?
    rm -f "${file:?}.reply"
    exit $ok
  fi
  sleep .2
done
if [ -f "$file.json" ]; then
  rm -f "${file:?}.json"       # taken back, so it can't be done later
  echo "Studio didn't answer in a minute. The request was taken back and nothing was done."
else
  echo "Studio took the request but hasn't answered. It may have been done: check status and look at the laser."
fi
exit 5
