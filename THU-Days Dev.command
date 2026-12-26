#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ -x .thu-days/venv/bin/python ]; then
    exec .thu-days/venv/bin/python -B run.py --dev
fi
exec sh start.sh --dev
