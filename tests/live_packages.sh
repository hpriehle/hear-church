#!/usr/bin/env bash
# The Remove box and download bar with a real engine: downloads speech recognition, Chinese and Wolof (3 GB) into a
# throwaway folder, removes Chinese, and shows the texts and the disk use. About a minute; cleans up after itself.
#   tests/live_packages.sh     (Beelink: needs Docker, .venv, and the libraries archive in ~/dev/hear-church/mac/wolof-libs)
set -euo pipefail
W="$(cd "$(dirname "$0")/.." && pwd)"; L=~/dev/hear-church/mac/wolof-libs
D=$(mktemp -d); trap 'kill $(jobs -p) 2>/dev/null || true; sleep 2; rm -r "$D"' EXIT
mkdir $D/src $D/home $D/hf; git -C $W archive HEAD | tar x -C $D/src
port() { python3 -c "import socket;s=socket.socket();s.bind(('127.0.0.1',0));print(s.getsockname()[1])"; }
P=$(port); F=$(port); sed "s#https://hearchurch.com/download#http://127.0.0.1:$F#" $L/wolof-libs-7fbff2959944.json > $D/src/wolof_libs.json
python3 -m http.server $F --bind 127.0.0.1 --directory $L >/dev/null 2>&1 &
cd $D/src; HEARCHURCH_HOME=$D/home HF_HOME=$D/hf $W/.venv/bin/python -m app --no-browser --translator ollama --port $P > $D/log 2>&1 &
U="http://localhost:$P/api/packages"; curl -fs --retry 60 --retry-delay 1 --retry-connrefused $U >/dev/null
post() { curl -s -XPOST $U/$1 -H 'content-type: application/json' -d "$2" -o /dev/null; }
post download '{"languages":["zh","wo"]}'; $W/tests/swift_texts.sh "$U?languages=zh,wo" | grep LIVE
while curl -s "$U?languages=zh,wo" | grep -q '"downloading"'; do sleep 2; done
echo "both installed:"; $W/tests/swift_texts.sh "$U?languages=zh,wo" | grep LIVE; du -sbc $D/home $D/hf | tail -1
post remove '{"language":"zh"}'; echo "Chinese removed:"; $W/tests/swift_texts.sh "$U?languages=zh,wo" | grep LIVE; du -sbc $D/home $D/hf | tail -1
