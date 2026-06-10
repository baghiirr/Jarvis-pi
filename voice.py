#!/usr/bin/env python3
"""
Voice front-end for JARVIS (Whisper hybrid).

Pipeline:
  mic (arecord)
    -> Vosk wake-word detection            (offline, always-on, cheap)
    -> record the command until you stop   (energy-based silence detection)
    -> Groq Whisper transcription          (accurate; translation optional)
    -> main.respond()                      (the brain)
    -> reply shown in the terminal         (Piper voice optional, off by default)

The brain, tools and personality live in main.py — this file only adds ears.

Run with:  ./venv/bin/python voice.py   (or: ./run.sh)
"""

import io
import json
import os
import subprocess
import sys
import time
import wave

import numpy as np
from vosk import Model, KaldiRecognizer, SetLogLevel

import main as brain  # JARVIS brain + the shared Groq client (brain.groq_client)

HERE = os.path.dirname(os.path.abspath(__file__))

# ----------------------------- CONFIG ---------------------------------
MIC_DEVICE = "plughw:3,0"        # USB mic (card 3). Run `arecord -l` to confirm.
SAMPLE_RATE = 16000              # 16 kHz mono for both Vosk and Whisper.
VOSK_MODEL = os.path.join(HERE, "models", "vosk")

WAKE_WORDS = ["jarvis", "hey jarvis"]

# Whisper (Groq) — transcription of your command after the wake word.
WHISPER_MODEL = "whisper-large-v3-turbo"   # fast + accurate
TRANSLATE = False                # True: speak any language -> JARVIS hears English
                                 # (uses whisper-large-v3 translate endpoint)

# Energy-based endpointing (no fixed wait — cuts off when you stop talking).
SPEECH_THRESHOLD = 250           # int16 RMS above this counts as speech. Lower = more sensitive.
END_SILENCE_MS = 800             # stop this long after you go quiet.
NO_SPEECH_TIMEOUT_MS = 6000      # if you never start talking, give up.
MAX_COMMAND_MS = 15000           # hard cap on a single command.
CHUNK_BYTES = 4000               # ~125 ms of audio per read.

# No speaker yet -> replies are shown in the terminal only.
# Set True once a speaker is connected to hear the Piper voice.
TTS_ENABLED = False
PIPER_VOICE = os.path.join(HERE, "models", "piper", "en_GB-alan-medium.onnx")
PIPER_RATE = 22050
# ----------------------------------------------------------------------

SetLogLevel(-1)  # silence Vosk's verbose logging
CHUNK_MS = int(CHUNK_BYTES / (SAMPLE_RATE * 2) * 1000)  # bytes -> ms


# ============================ OUTPUT ================================
def show_reply(text):
    """Display JARVIS's reply in the terminal (and speak it if TTS is on)."""
    print("\n┌─ JARVIS ──────────────────────────────────────")
    for line in (text or "(no reply)").splitlines() or ["(no reply)"]:
        print(f"│ {line}")
    print("└───────────────────────────────────────────────\n")
    if not TTS_ENABLED:
        return
    try:
        piper = subprocess.Popen(
            [sys.executable, "-m", "piper", "-m", PIPER_VOICE, "--output-raw"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        aplay = subprocess.Popen(
            ["aplay", "-r", str(PIPER_RATE), "-f", "S16_LE", "-c", "1", "-t", "raw", "-q"],
            stdin=piper.stdout, stderr=subprocess.DEVNULL,
        )
        piper.stdout.close()
        piper.stdin.write(text.encode())
        piper.stdin.close()
        aplay.wait()
        piper.wait()
    except FileNotFoundError:
        pass


# ============================ MIC =================================
def open_mic_stream():
    """Start arecord; its stdout is raw 16-bit PCM."""
    return subprocess.Popen(
        ["arecord", "-D", MIC_DEVICE, "-f", "S16_LE", "-r", str(SAMPLE_RATE),
         "-c", "1", "-t", "raw", "-q"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )


def contains_wake_word(text):
    return any(w in text for w in WAKE_WORDS)


def rms(chunk):
    """Root-mean-square loudness of a raw 16-bit PCM chunk."""
    a = np.frombuffer(chunk, dtype=np.int16)
    if a.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(a.astype(np.float32) ** 2)))


def record_command(stream):
    """Record from the mic until the user stops talking. Returns raw PCM bytes."""
    frames = []
    started = False
    silence_ms = 0
    total_ms = 0
    while total_ms < MAX_COMMAND_MS:
        data = stream.stdout.read(CHUNK_BYTES)
        if not data:
            break
        total_ms += CHUNK_MS
        loud = rms(data) > SPEECH_THRESHOLD
        if loud:
            started = True
            silence_ms = 0
            frames.append(data)
        elif started:
            frames.append(data)          # keep a little trailing audio
            silence_ms += CHUNK_MS
            if silence_ms >= END_SILENCE_MS:
                break
        elif total_ms >= NO_SPEECH_TIMEOUT_MS:
            return b""                    # never started talking
    return b"".join(frames)


def to_wav(pcm_bytes):
    """Wrap raw PCM in a WAV container (in memory) for the Whisper API."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm_bytes)
    return buf.getvalue()


def transcribe(pcm_bytes):
    """Send recorded audio to Groq Whisper and return the text."""
    if len(pcm_bytes) < SAMPLE_RATE:   # < ~0.5 s -> too short to bother
        return ""
    wav = to_wav(pcm_bytes)
    try:
        if TRANSLATE:
            r = brain.groq_client.audio.translations.create(
                file=("command.wav", wav), model="whisper-large-v3")
        else:
            r = brain.groq_client.audio.transcriptions.create(
                file=("command.wav", wav), model=WHISPER_MODEL, language="en")
        return (r.text or "").strip()
    except Exception as e:
        print(f"  [transcription error: {e}]")
        return ""


# ============================ MAIN LOOP ============================
def main():
    if not os.path.isdir(VOSK_MODEL):
        sys.exit(f"Vosk model not found at {VOSK_MODEL}")

    print("Loading wake-word model...")
    model = Model(VOSK_MODEL)
    rec = KaldiRecognizer(model, SAMPLE_RATE)
    conversation = [{"role": "system", "content": brain.SYSTEM_PROMPT}]

    stream = open_mic_stream()
    print(f"\n✅ JARVIS is listening. Say one of: {WAKE_WORDS}")
    print(f"   Transcription: Groq {WHISPER_MODEL}"
          + ("  (translate->English ON)" if TRANSLATE else ""))
    print("   Replies appear here in the terminal. Ctrl+C to quit.\n")

    try:
        while True:
            data = stream.stdout.read(CHUNK_BYTES)
            if not data:
                continue
            if rec.AcceptWaveform(data):
                heard = json.loads(rec.Result()).get("text", "")
            else:
                heard = json.loads(rec.PartialResult()).get("partial", "")

            if contains_wake_word(heard):
                print(f"\n👂 Wake word heard — go ahead, sir...")
                rec.Reset()

                pcm = record_command(stream)
                if not pcm:
                    print("  (didn't catch anything)\n")
                    rec.Reset()
                    continue

                t0 = time.time()
                text = transcribe(pcm)
                stt_ms = int((time.time() - t0) * 1000)
                if not text:
                    print("  (couldn't transcribe that)\n")
                    rec.Reset()
                    continue

                print(f"  🎤 You said: {text}   [transcribed in {stt_ms} ms]")
                reply = brain.respond(conversation, text)
                show_reply(reply)

                if len(conversation) > 21:        # cap history growth
                    conversation[:] = [conversation[0]] + conversation[-20:]
                rec.Reset()
                print(f"✅ Listening again. Say one of: {WAKE_WORDS}\n")
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        stream.terminate()


if __name__ == "__main__":
    main()
