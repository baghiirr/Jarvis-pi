#!/usr/bin/env bash
# Launch voice JARVIS (speak to it; replies show in the terminal).
cd "$(dirname "$0")"
exec ./venv/bin/python voice.py

#   ~/Desktop/jarvis/run.sh --- running this file will start the voice assistant