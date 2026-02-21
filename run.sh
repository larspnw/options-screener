#!/bin/bash
# Wrapper script to run screener with venv
cd "$(dirname "$0")"
./venv/bin/python3 screener.py "$@"
