#!/bin/zsh
cd -- "$(dirname -- "$0")" || exit 1
if curl --silent --fail http://127.0.0.1:8775/api/health >/dev/null; then
  open http://127.0.0.1:8775
else
  exec python3 server.py --open
fi
