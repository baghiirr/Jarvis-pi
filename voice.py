#!/usr/bin/env python3
"""
Voice front-end for JARVIS (thin client on Pi).

Pipeline:
  mic (arecord)
    -> openWakeWord "hey_jarvis" detection   (offline, neural)
    -> record the command until you stop      (energy-based silence detection)
    -> Groq Whisper transcription (default)   or vosk/mac via VOICE_STT
    -> main.respond(voice=True)               (the brain — cloud LLM)
    -> reply shown in the terminal            (Piper voice optional, off by default)

The brain, tools and personality live in main.py — this file only adds ears.

Run with:  ./venv/bin/python voice.py   (or: ./run.sh)
"""

import io
import json
import os
import re
import subprocess
import sys
import time
import wave
from collections import deque

import numpy as np
import openwakeword
import requests
from dotenv import load_dotenv
from openwakeword.model import Model as OWWModel

import main as brain  # JARVIS brain + the shared Groq client (brain.groq_client)
import voice_names

HERE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(HERE, ".env"))

# ----------------------------- CONFIG ---------------------------------
MIC_DEVICE = os.getenv("MIC_DEVICE", "plughw:3,0")  # USB mic. Override via .env or: arecord -l
SAMPLE_RATE = 16000              # 16 kHz mono — required by openWakeWord and Whisper.
VOSK_MODEL = os.path.join(HERE, "models", "vosk")

WAKE_PHRASE = "hey jarvis"
# openWakeWord expects 80 ms frames (1280 samples @ 16 kHz).
WAKE_FRAME_SAMPLES = 1280
WAKE_CHUNK_BYTES = WAKE_FRAME_SAMPLES * 2

# Wake word tuning — see https://github.com/dscripka/openWakeWord
WAKE_THRESHOLD = float(os.getenv("WAKE_THRESHOLD", "0.5"))
WAKE_VAD_THRESHOLD = float(os.getenv("WAKE_VAD_THRESHOLD", "0.3"))
WAKE_PATIENCE_FRAMES = int(os.getenv("WAKE_PATIENCE_FRAMES", "2"))

# Command STT (2 GB Pi = thin client; don't run heavy models locally):
#   whisper — Groq cloud (default; ~0.8 s on Pi, best accuracy)
#   vosk    — fully offline (~2–3 s on Pi ARM CPU; use only without internet)
#   mac     — send audio to Mac agent (fast if Mac has whisper installed)
STT_MODE = os.getenv("VOICE_STT", "whisper").lower()
WHISPER_MODEL = "whisper-large-v3-turbo"
VOICE_NAMES = []                 # filled at startup from Mac contacts + names.txt

TRANSLATE = False                # True: speak any language -> JARVIS hears English

# Mic sensitivity / "volume" of voice detection.
MIC_GAIN = float(os.getenv("MIC_GAIN", "3.0"))
WAKE_MIN_RMS = float(os.getenv("WAKE_MIN_RMS", "250"))
WAKE_COOLDOWN_MS = 2000

# Command capture after wake word:
#   1. Wait up to 6 s for the user to start speaking → back to idle if silent.
#   2. Once speech starts, wait 3 s after the last word → then transcribe.
SPEECH_THRESHOLD = 150
WAIT_FOR_SPEECH_MS = int(os.getenv("WAIT_FOR_SPEECH_MS", "6000"))
END_SILENCE_MS = int(os.getenv("END_SILENCE_MS", "3000"))
MAX_COMMAND_MS = int(os.getenv("MAX_COMMAND_MS", "30000"))  # safety cap after speech starts
COMMAND_CHUNK_BYTES = 2560         # 80 ms @ 16 kHz
PRE_ROLL_CHUNKS = 8                # ~640 ms kept before wake word (catches start of command)

TTS_ENABLED = False
PIPER_VOICE = os.path.join(HERE, "models", "piper", "en_GB-alan-medium.onnx")
PIPER_RATE = 22050
# ----------------------------------------------------------------------

WAKE_CHUNK_MS = int(WAKE_CHUNK_BYTES / (SAMPLE_RATE * 2) * 1000)
COMMAND_CHUNK_MS = int(COMMAND_CHUNK_BYTES / (SAMPLE_RATE * 2) * 1000)
DEBUG_WAKE = os.getenv("VOICE_DEBUG", "").lower() in ("1", "true", "yes")


def load_wake_model():
    """Load openWakeWord with only the hey_jarvis model."""
    model_path = openwakeword.models["hey_jarvis"]["model_path"]
    if not os.path.isfile(model_path):
        sys.exit(
            f"hey_jarvis model not found at {model_path}\n"
            "Run: ./venv/bin/pip install -r requirements.txt"
        )
    model = OWWModel(
        wakeword_model_paths=[model_path],
        vad_threshold=WAKE_VAD_THRESHOLD,
    )
    model_key = os.path.basename(model_path).replace(".onnx", "")
    return model, model_key


def wake_detected(scores, model_key):
    """True when openWakeWord score crosses threshold (with patience if set)."""
    score = float(scores.get(model_key, 0))
    return score >= WAKE_THRESHOLD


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
def detect_mic_device():
    """Return the first USB audio capture device found by arecord -l, or None."""
    try:
        out = subprocess.run(
            ["arecord", "-l"], capture_output=True, text=True, timeout=5
        ).stdout
        for line in out.splitlines():
            m = re.search(r"card (\d+).*usb", line, re.IGNORECASE)
            if m:
                return f"plughw:{m.group(1)},0"
    except Exception:
        pass
    return None


def open_mic_stream(device=None):
    """Start arecord; its stdout is raw 16-bit PCM."""
    device = device or MIC_DEVICE
    return subprocess.Popen(
        ["arecord", "-D", device, "-f", "S16_LE", "-r", str(SAMPLE_RATE),
         "-c", "1", "-t", "raw", "-q"],
        stdout=subprocess.PIPE,
    )


def strip_wake_from_command(text):
    """Remove a leading wake phrase if it leaked into the command transcript."""
    t = text.strip()
    lower = t.lower()
    for phrase in ("hey jarvis,", "hey jarvis", "jarvis,"):
        if lower.startswith(phrase):
            return t[len(phrase):].strip()
    if lower.startswith("jarvis "):
        return t[7:].strip()
    return t


def amplify(chunk, gain):
    """Boost a raw 16-bit PCM chunk's volume, clipping to avoid overflow."""
    if gain == 1.0 or not chunk:
        return chunk
    a = np.frombuffer(chunk, dtype=np.int16).astype(np.float32) * gain
    np.clip(a, -32768, 32767, out=a)
    return a.astype(np.int16).tobytes()


def rms(chunk):
    """Root-mean-square loudness of a raw 16-bit PCM chunk."""
    a = np.frombuffer(chunk, dtype=np.int16)
    if a.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(a.astype(np.float32) ** 2)))


def normalize_for_whisper(pcm_bytes):
    """Peak-normalize command audio so Whisper gets a consistent level."""
    if not pcm_bytes:
        return pcm_bytes
    a = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32)
    peak = float(np.max(np.abs(a)))
    if peak < 500:
        return pcm_bytes
    a *= 22000.0 / peak
    np.clip(a, -32768, 32767, out=a)
    return a.astype(np.int16).tobytes()


def trim_silence(pcm_bytes):
    """Strip leading/trailing silence so Whisper gets a shorter clip (faster upload)."""
    if len(pcm_bytes) <= COMMAND_CHUNK_BYTES:
        return pcm_bytes
    chunks = [
        pcm_bytes[i : i + COMMAND_CHUNK_BYTES]
        for i in range(0, len(pcm_bytes), COMMAND_CHUNK_BYTES)
    ]
    loud = [i for i, c in enumerate(chunks) if rms(c) > SPEECH_THRESHOLD]
    if not loud:
        return pcm_bytes
    return b"".join(chunks[loud[0] : loud[-1] + 1])


def prepare_command_audio(pcm_bytes):
    return normalize_for_whisper(trim_silence(pcm_bytes))


def speech_level_threshold(ambient_rms):
    """Adaptive threshold — fixed 150 triggers on amplified background noise."""
    return max(SPEECH_THRESHOLD, ambient_rms * 2.5 + 60)


def is_speech(level, ambient_rms):
    return level > speech_level_threshold(ambient_rms)


def record_command(stream, pre_roll=b""):
    """Wait for speech (6 s), then record until 3 s of silence after the last word."""
    frames = []
    started = False
    silence_ms = 0
    wait_ms = 0
    total_ms = 0
    ambient_rms = 80.0

    while total_ms < MAX_COMMAND_MS:
        data = stream.stdout.read(COMMAND_CHUNK_BYTES)
        if not data:
            break
        data = amplify(data, MIC_GAIN)
        level = rms(data)
        total_ms += COMMAND_CHUNK_MS

        if not started:
            ambient_rms = ambient_rms * 0.85 + level * 0.15
        elif not is_speech(level, ambient_rms):
            ambient_rms = ambient_rms * 0.92 + level * 0.08

        loud = is_speech(level, ambient_rms)

        if loud:
            if not started:
                started = True
                if pre_roll:
                    frames.append(pre_roll)
            silence_ms = 0
            frames.append(data)
        elif started:
            frames.append(data)
            silence_ms += COMMAND_CHUNK_MS
            if silence_ms >= END_SILENCE_MS:
                break
        else:
            wait_ms += COMMAND_CHUNK_MS
            if wait_ms >= WAIT_FOR_SPEECH_MS:
                return b""

    if not frames:
        return b""
    return prepare_command_audio(b"".join(frames))


def prewarm_stt():
    """Open a connection to Groq before the first command (saves ~100–200 ms)."""
    if STT_MODE != "whisper":
        return
    try:
        brain.groq_client.models.list()
    except Exception:
        pass


def to_wav(pcm_bytes):
    """Wrap raw PCM in a WAV container (in memory) for the Whisper API."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm_bytes)
    return buf.getvalue()


def transcribe_vosk(pcm_bytes, vosk_model):
    """Local Vosk transcription — slow on Pi; offline fallback only."""
    from vosk import KaldiRecognizer

    if len(pcm_bytes) < SAMPLE_RATE // 2:
        return ""
    rec = KaldiRecognizer(vosk_model, SAMPLE_RATE)
    for i in range(0, len(pcm_bytes), COMMAND_CHUNK_BYTES):
        rec.AcceptWaveform(pcm_bytes[i : i + COMMAND_CHUNK_BYTES])
    text = json.loads(rec.FinalResult()).get("text", "").strip()
    return strip_wake_from_command(voice_names.fix_names(text, VOICE_NAMES))


def transcribe_mac(pcm_bytes):
    """Offload STT to the Mac (Apple Silicon whisper is much faster than Pi CPU)."""
    if len(pcm_bytes) < SAMPLE_RATE:
        return ""
    wav = to_wav(pcm_bytes)
    mac_ip = os.getenv("MAC_IP")
    mac_secret = os.getenv("MAC_SECRET")
    if not mac_ip or not mac_secret:
        print("  [mac STT: MAC_IP/MAC_SECRET not set, falling back to Groq]")
        return transcribe_whisper(pcm_bytes)
    try:
        r = requests.post(
            f"http://{mac_ip}:5001/transcribe",
            files={"audio": ("command.wav", wav, "audio/wav")},
            headers={"X-Secret": mac_secret},
            timeout=20,
        )
        body = r.json()
        text = (body.get("text") or "").strip()
        if not text and body.get("error"):
            print(f"  [mac STT: {body['error']}, falling back to Groq]")
            return transcribe_whisper(pcm_bytes)
        return strip_wake_from_command(voice_names.fix_names(text, VOICE_NAMES))
    except Exception as e:
        print(f"  [mac STT: {e}, falling back to Groq]")
        return transcribe_whisper(pcm_bytes)


def transcribe_whisper(pcm_bytes):
    """Groq Whisper on cloud GPUs — faster than local Vosk on a 2 GB Pi."""
    if len(pcm_bytes) < SAMPLE_RATE // 2:
        return ""
    wav = to_wav(pcm_bytes)
    hint = voice_names.whisper_hint(VOICE_NAMES) if VOICE_NAMES else "Voice command."
    try:
        if TRANSLATE:
            r = brain.groq_client.audio.translations.create(
                file=("command.wav", wav), model="whisper-large-v3", temperature=0)
        else:
            r = brain.groq_client.audio.transcriptions.create(
                file=("command.wav", wav), model=WHISPER_MODEL, language="en",
                prompt=hint, temperature=0)
        return strip_wake_from_command(
            voice_names.fix_names((r.text or "").strip(), VOICE_NAMES))
    except Exception as e:
        print(f"  [transcription error: {e}]")
        return ""


def transcribe(pcm_bytes, vosk_model):
    if STT_MODE == "mac":
        return transcribe_mac(pcm_bytes)
    if STT_MODE == "vosk":
        return transcribe_vosk(pcm_bytes, vosk_model)
    return transcribe_whisper(pcm_bytes)


# ============================ MAIN LOOP ============================
def main():
    print("Loading contact names...")
    global VOICE_NAMES
    VOICE_NAMES, name_sources = voice_names.load_voice_names()
    if VOICE_NAMES:
        src = ", ".join(f"{n} ({c})" for n, c in name_sources.items())
        print(f"  {len(VOICE_NAMES)} names loaded — {src}")
    else:
        print("  No names loaded. Add names.txt or connect your Mac agent.")

    print("Loading openWakeWord (hey_jarvis)...")
    wake_model, wake_key = load_wake_model()

    vosk_model = None
    if STT_MODE == "vosk":
        if not os.path.isdir(VOSK_MODEL):
            sys.exit(f"Vosk model not found at {VOSK_MODEL}")
        from vosk import Model, SetLogLevel
        SetLogLevel(-1)
        print("Loading Vosk STT model...")
        vosk_model = Model(VOSK_MODEL)

    conversation = [{"role": "system", "content": brain.SYSTEM_PROMPT}]
    prewarm_stt()

    mic_device = MIC_DEVICE
    if not os.getenv("MIC_DEVICE"):
        detected = detect_mic_device()
        if detected:
            mic_device = detected
            print(f"  Auto-detected mic: {mic_device}")
        else:
            cards = subprocess.run(
                ["arecord", "-l"], capture_output=True, text=True
            ).stdout.strip()
            print(
                f"\n[ERROR] No USB audio capture device found.\n"
                f"  Available devices:\n{cards or '  (none — is the mic plugged in?)'}\n"
                "  Plug in a USB mic, or set MIC_DEVICE= in jarvis/.env"
            )
            sys.exit(1)

    stream = open_mic_stream(mic_device)
    _test = stream.stdout.read(WAKE_CHUNK_BYTES * 3)
    if len(_test) < WAKE_CHUNK_BYTES:
        stream.terminate()
        print(
            f"\n[ERROR] arecord produced no audio from '{mic_device}'.\n"
            "  Check available devices:  arecord -l\n"
            "  Then add MIC_DEVICE=plughw:X,0 to jarvis/.env (where X is your card number)."
        )
        sys.exit(1)

    wake_predict = {
        "threshold": {wake_key: WAKE_THRESHOLD},
        "patience": {wake_key: max(1, WAKE_PATIENCE_FRAMES)},
    }

    stt_labels = {
        "whisper": f"Groq {WHISPER_MODEL} (cloud)",
        "vosk": "Vosk (local/offline, slow on Pi)",
        "mac": "Mac agent (offloaded)",
    }
    stt_label = stt_labels.get(STT_MODE, stt_labels["whisper"])
    print(f"\n✅ JARVIS is listening. Say: \"{WAKE_PHRASE}\"")
    print(f"   Wake word: openWakeWord hey_jarvis (threshold={WAKE_THRESHOLD}, vad={WAKE_VAD_THRESHOLD})")
    print(f"   Transcription: {stt_label}")
    print(f"   Mic gain: {MIC_GAIN}x  |  {len(VOICE_NAMES)} contact names for STT")
    print("   Pi role: mic + wake word only. STT/LLM run in the cloud (or on Mac).")
    print("   Replies appear here in the terminal. Ctrl+C to quit.\n")

    last_wake_at = 0.0
    recent_loudness = []
    audio_ring = deque(maxlen=PRE_ROLL_CHUNKS)
    try:
        while True:
            data = stream.stdout.read(WAKE_CHUNK_BYTES)
            if len(data) < WAKE_CHUNK_BYTES:
                if stream.poll() is not None:
                    print(f"\n[ERROR] arecord died (exit {stream.returncode}). Restarting mic...")
                    stream = open_mic_stream(mic_device)
                    audio_ring.clear()
                continue

            data = amplify(data, MIC_GAIN)
            audio_ring.append(data)
            level = rms(data)
            recent_loudness.append(level)
            if len(recent_loudness) > 12:
                recent_loudness.pop(0)

            audio = np.frombuffer(data, dtype=np.int16)
            scores = wake_model.predict(audio, **wake_predict)

            peak_level = max(recent_loudness) if recent_loudness else level
            score = float(scores.get(wake_key, 0))
            if DEBUG_WAKE and score > 0.05:
                print(f"  [wake debug: score={score:.3f}  peak_rms={peak_level:.0f}]")

            if not wake_detected(scores, wake_key):
                continue
            if peak_level < WAKE_MIN_RMS:
                if DEBUG_WAKE:
                    print(f"  [wake rejected: too quiet, peak_rms={peak_level:.0f}]")
                continue

            now = time.time()
            if (now - last_wake_at) * 1000 < WAKE_COOLDOWN_MS:
                continue

            last_wake_at = now
            print(f"\n👂 Wake word heard (score={score:.2f}) — go ahead, sir...")
            wake_model.reset()

            t_record = time.time()
            pre_roll = b"".join(audio_ring)
            pcm = record_command(stream, pre_roll=pre_roll)
            record_ms = int((time.time() - t_record) * 1000)
            if not pcm:
                print(f"  (no command in {WAIT_FOR_SPEECH_MS // 1000}s — back to idle)\n")
                wake_model.reset()
                continue

            t0 = time.time()
            text = transcribe(pcm, vosk_model)
            stt_ms = int((time.time() - t0) * 1000)
            if not text:
                print("  (couldn't transcribe that)\n")
                wake_model.reset()
                continue

            audio_s = len(pcm) / (SAMPLE_RATE * 2)
            print(
                f"  🎤 You said: {text}   "
                f"[record {record_ms}ms + STT {stt_ms}ms = {record_ms + stt_ms}ms, "
                f"{audio_s:.1f}s audio]"
            )
            reply = brain.respond(conversation, text, voice=True)
            show_reply(reply)

            if len(conversation) > 21:
                conversation[:] = [conversation[0]] + conversation[-20:]
            wake_model.reset()
            print(f"✅ Listening again. Say: \"{WAKE_PHRASE}\"\n")
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        stream.terminate()


if __name__ == "__main__":
    main()
