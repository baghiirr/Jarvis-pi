#!/usr/bin/env python3
"""Benchmark JARVIS voice pipeline stages (run on the Pi)."""

import io
import os
import subprocess
import sys
import time
import wave

import numpy as np
import requests
from dotenv import load_dotenv

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
load_dotenv(os.path.join(HERE, ".env"))

import main as brain

SAMPLE_RATE = 16000


def make_pcm(seconds, tone_hz=0):
    n = int(SAMPLE_RATE * seconds)
    if tone_hz:
        t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
        a = (np.sin(2 * np.pi * tone_hz * t) * 8000).astype(np.int16)
    else:
        a = np.zeros(n, dtype=np.int16)
    return a.tobytes()


def to_wav(pcm):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def bench(name, fn, runs=3):
    times = []
    result = None
    for _ in range(runs):
        t0 = time.perf_counter()
        result = fn()
        times.append((time.perf_counter() - t0) * 1000)
    avg = sum(times) / len(times)
    print(f"  {name:40s}  avg={avg:7.0f}ms  (min={min(times):.0f} max={max(times):.0f})")
    return avg, result


def main():
    print("=" * 60)
    print("JARVIS VOICE PIPELINE BENCHMARK")
    print("=" * 60)

    print("\n--- Where things run ---")
    print("  Wake word (openWakeWord)     → Pi (local CPU)")
    print("  Mic recording                → Pi (arecord)")
    print("  Transcription (Whisper)      → Groq CLOUD (api.groq.com)")
    print("  Brain / reply (Llama)        → Groq CLOUD (api.groq.com)")
    print(f"  STT_MODE env                 → {os.getenv('VOICE_STT', 'whisper')}")

    print("\n--- Network ---")
    try:
        r = subprocess.run(
            ["ping", "-c", "3", "-W", "2", "api.groq.com"],
            capture_output=True, text=True, timeout=15,
        )
        for line in r.stdout.splitlines():
            if "min/avg/max" in line or "rtt" in line.lower():
                print(f"  ping api.groq.com: {line.strip()}")
    except Exception as e:
        print(f"  ping failed: {e}")

    print("\n--- Local prep (Pi CPU) ---")

    def encode_wav():
        return to_wav(make_pcm(3.0, tone_hz=440))

    bench("WAV encode (3s audio)", encode_wav)

    def rms_sim():
        pcm = make_pcm(30.0, tone_hz=440)
        chunks = [pcm[i:i+2560] for i in range(0, len(pcm), 2560)]
        return sum(
            float(np.sqrt(np.mean(np.frombuffer(c, np.int16).astype(np.float32) ** 2)))
            for c in chunks
        )

    bench("RMS on 30s audio (375 chunks)", rms_sim)

    print("\n--- Groq Whisper STT (cloud) ---")
    model = "whisper-large-v3-turbo"
    for secs in (0.5, 1.0, 3.0, 10.0, 30.0):
        pcm = make_pcm(secs, tone_hz=440)
        wav = to_wav(pcm)
        kb = len(wav) / 1024

        def call_whisper(wav=wav):
            return brain.groq_client.audio.transcriptions.create(
                file=("bench.wav", wav), model=model, language="en",
                prompt="Voice command.", temperature=0,
            )

        avg, resp = bench(f"Whisper {secs:4.1f}s ({kb:5.0f} KB)", call_whisper, runs=2)
        if resp:
            print(f"    → text: {(resp.text or '')[:60]!r}")

    print("\n--- Groq LLM brain (cloud) ---")

    def call_llm():
        return brain.groq_client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            messages=[
                {"role": "system", "content": "You are JARVIS. One short sentence."},
                {"role": "user", "content": "what's up?"},
            ],
            max_tokens=50, temperature=0.5,
        )

    bench("Llama 3.3 70B reply", call_llm, runs=2)

    def call_llm_8b():
        return brain.groq_client.chat.completions.create(
            model="llama-3.1-8b-instant",
            messages=[
                {"role": "system", "content": "You are JARVIS. One short sentence."},
                {"role": "user", "content": "what's up?"},
            ],
            max_tokens=50, temperature=0.5,
        )

    bench("Llama 3.1 8B reply", call_llm_8b, runs=2)

    mac_ip = os.getenv("MAC_IP")
    if mac_ip:
        print("\n--- Mac agent (optional) ---")
        try:
            t0 = time.perf_counter()
            r = requests.get(f"http://{mac_ip}:5001/ping", timeout=3)
            print(f"  Mac ping: {(time.perf_counter()-t0)*1000:.0f}ms  status={r.status_code}")
        except Exception as e:
            print(f"  Mac ping failed: {e}")

    print("\n--- Config that affects perceived speed ---")
    from voice import (
        END_SILENCE_MS, WAIT_FOR_SPEECH_MS, MAX_COMMAND_MS,
        SPEECH_THRESHOLD, MIC_GAIN,
    )
    print(f"  WAIT_FOR_SPEECH_MS = {WAIT_FOR_SPEECH_MS}  (idle if no speech)")
    print(f"  END_SILENCE_MS     = {END_SILENCE_MS}  (wait after last word)")
    print(f"  MAX_COMMAND_MS     = {MAX_COMMAND_MS}  (hard cap — your logs hit this!)")
    print(f"  SPEECH_THRESHOLD   = {SPEECH_THRESHOLD}  (mic noise may block silence detect)")
    print(f"  MIC_GAIN           = {MIC_GAIN}x")

    print("\n" + "=" * 60)
    print("DONE")
    print("=" * 60)


if __name__ == "__main__":
    main()
