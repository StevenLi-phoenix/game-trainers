#!/bin/sh
# usage: goldbot/sweep.sh NAME 'JSONCFG' [N]
cd "$(dirname "$0")/.." && mkdir -p "${OUT_DIR:-runs}" && .venv/Scripts/python.exe -m goldbot.simrun --n ${3:-96} --cfg "$2" --out "${OUT_DIR:-runs}/sw_$1.jsonl" 2>&1 | head -2 | sed "s/^/$1: /"
