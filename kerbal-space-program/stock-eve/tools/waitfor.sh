#!/bin/sh
# Wait until a regex appears in kOS output written after this script starts, then show the screen.
# Usage: waitfor.sh 'regex' [timeout_s]
RUNDIR="${RUNDIR:-run}"
LOG="$(dirname "$0")/../$RUNDIR/kos_out.log"
SCR="$(dirname "$0")/../$RUNDIR/screen.txt"
start=$(stat -c %s "$LOG")
limit=${2:-600}
t=0
until tail -c +"$((start + 1))" "$LOG" | grep -qE "$1|Error|error|ERROR|Program aborted"; do
  sleep 2; t=$((t + 2))
  [ "$t" -ge "$limit" ] && { echo "TIMEOUT waiting for: $1"; break; }
done
grep -v '^$' "$SCR" | tail -15
