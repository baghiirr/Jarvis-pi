#!/usr/bin/env python3
"""
Jarvis — offline voice assistant for Raspberry Pi.

Flow:
  1. Continuously listen (mic -> Vosk speech-to-text).
  2. Wait until you say a wake word ("jarvis" / "hey jarvis").
  3. Acknowledge, then listen for a command.
  4. When you stop talking for SILENCE_TIMEOUT seconds, run the command.
  5. Speak/print the result, then go back to waiting for the wake word.

Audio is captured by piping `arecord` into Vosk, so no PyAudio/PortAudio
is needed. Speech is turned to audio by `espeak-ng`.

Edit commands in commands.py — not here.
"""

import json
import os
import subprocess
import sys
import time

from vosk import Model, KaldiRecognizer, SetLogLevel

from commands import COMMANDS, UNKNOWN_REPLY

# ----------------------------- CONFIG ---------------------------------
MIC_DEVICE = "plughw:3,0"   # USB mic (card 3). Run `arecord -l` to confirm.
SAMPLE_RATE = 16000          # Vosk small model expects 16 kHz mono.
MODEL_PATH = os.path.join(os.path.dirname(__file__), "model")

WAKE_WORDS = ["jarvis", "hey jarvis"]

SILENCE_TIMEOUT = 5.0   # seconds of quiet (after you've spoken) -> run command
NO_SPEECH_TIMEOUT = 8.0  # if you say nothing after the wake word, give up
ACK_PHRASE = "Yes?"      # spoken when the wake word is heard

TTS_ENABLED = True       # set False to disable spoken replies (print only)
# ----------------------------------------------------------------------

SetLogLevel(-1)  # silence Vosk's verbose logging


def speak(text):
    """Print text and, if available, say it aloud via espeak-ng."""
    if not text:
        return
    print(f"  🔊 {text}")
    if TTS_ENABLED:
        try:
            subprocess.run(
                ["espeak-ng", "-s", "150", text],
                check=False,
                stderr=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            # espeak-ng not installed yet — text was still printed above.
            pass


def open_mic_stream():
    """Start arecord and return the process; its stdout is raw 16-bit PCM."""
    return subprocess.Popen(
        [
            "arecord",
            "-D", MIC_DEVICE,
            "-f", "S16_LE",
            "-r", str(SAMPLE_RATE),
            "-c", "1",
            "-t", "raw",
            "-q",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )


def contains_wake_word(text):
    return any(w in text for w in WAKE_WORDS)


def run_command(text):
    """Match recognized text against COMMANDS and act on the first hit."""
    text = text.strip().lower()
    if not text:
        speak("I didn't catch that.")
        return

    print(f"  📝 Command: \"{text}\"")

    for cmd in COMMANDS:
        if any(phrase in text for phrase in cmd["phrases"]):
            if cmd.get("reply"):
                speak(cmd["reply"])
            shell = cmd.get("shell")
            if shell:
                try:
                    out = subprocess.run(
                        shell, shell=True, capture_output=True, text=True, timeout=30
                    )
                    output = (out.stdout or out.stderr).strip()
                    print(f"  💻 {shell!r} -> {output!r}")
                    if cmd.get("speak_output") and output:
                        speak(output)
                except subprocess.TimeoutExpired:
                    speak("That command took too long.")
            return

    speak(UNKNOWN_REPLY)


def listen_for_command(stream, rec):
    """After the wake word: collect speech until SILENCE_TIMEOUT of quiet."""
    rec.Reset()
    parts = []
    got_speech = False
    last_voice = time.time()
    start = time.time()

    while True:
        data = stream.stdout.read(4000)
        if not data:
            break

        if rec.AcceptWaveform(data):
            chunk = json.loads(rec.Result()).get("text", "")
            if chunk:
                parts.append(chunk)
                got_speech = True
                last_voice = time.time()
        else:
            partial = json.loads(rec.PartialResult()).get("partial", "")
            if partial:
                got_speech = True
                last_voice = time.time()

        if got_speech and (time.time() - last_voice) > SILENCE_TIMEOUT:
            tail = json.loads(rec.FinalResult()).get("text", "")
            if tail:
                parts.append(tail)
            break

        if not got_speech and (time.time() - start) > NO_SPEECH_TIMEOUT:
            break

    return " ".join(parts).strip()


def main():
    if not os.path.isdir(MODEL_PATH):
        sys.exit(f"Model not found at {MODEL_PATH}")

    print("Loading speech model...")
    model = Model(MODEL_PATH)
    rec = KaldiRecognizer(model, SAMPLE_RATE)

    stream = open_mic_stream()
    print(f"✅ Jarvis is listening. Say one of: {WAKE_WORDS}")
    print("   (Ctrl+C to quit)\n")

    try:
        while True:
            # ---- wait for the wake word ----
            data = stream.stdout.read(4000)
            if not data:
                continue

            heard = ""
            if rec.AcceptWaveform(data):
                heard = json.loads(rec.Result()).get("text", "")
            else:
                heard = json.loads(rec.PartialResult()).get("partial", "")

            if contains_wake_word(heard):
                print(f"\n👂 Wake word heard ({heard!r})")
                rec.Reset()  # clear the wake word from the buffer
                speak(ACK_PHRASE)
                command = listen_for_command(stream, rec)
                run_command(command)
                rec.Reset()
                print(f"\n✅ Listening again. Say one of: {WAKE_WORDS}\n")
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        stream.terminate()


if __name__ == "__main__":
    main()
