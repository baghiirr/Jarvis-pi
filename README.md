# JARVIS

A voice assistant for the Raspberry Pi.

**Pipeline:** mic → Vosk (speech-to-text) → Groq Llama-3.3 brain → reply.
Replies show in the terminal; with a speaker connected they're spoken aloud
with a neural Piper voice.

## Layout

| Path                | What it is                                                    |
|---------------------|---------------------------------------------------------------|
| `main.py`           | The brain — personality, tools, and reply logic. Run it for a **text** chat. |
| `voice.py`          | **Speak** to JARVIS; the reply prints in the terminal. Imports `main.py`. |
| `.env`              | API keys (`GROQ_API_KEY`, optional `BRAVE_API_KEY`, etc.).     |
| `run.sh`            | Launches `voice.py`.                                           |
| `requirements.txt`  | Python dependencies.                                           |
| `venv/`             | The virtual environment (the only one).                        |
| `models/vosk/`      | Vosk speech-to-text model.                                     |
| `models/piper/`     | Piper voice (`en_GB-alan-medium`).                             |
| `mac/mac_agent.py`  | Flask server that runs **on your Mac** for Mac-control tools.  |
| `legacy/`           | The old offline version, kept as backup.                       |

## Run

Voice (speak, reply in terminal):

```bash
./run.sh
# or:  ./venv/bin/python voice.py
```

Say **"Jarvis"**, then your request.

Text-only chat:

```bash
./venv/bin/python main.py
```

## Config

Put your keys in `.env`:

```
GROQ_API_KEY=gsk_...        # required — https://console.groq.com/keys
BRAVE_API_KEY=...           # optional — enables web search
```

## Notes

- **No speaker?** `voice.py` has `TTS_ENABLED = False`, so replies are
  terminal-only. Set it to `True` once a speaker is connected.
- **Mac tools** (iMessage, Mail, Calendar, Contacts, run command) only work
  when `mac/mac_agent.py` is running on your Mac and it's reachable on the
  network. Otherwise those specific requests will error; normal conversation,
  weather, web and wikipedia still work.
- Wrong mic? Run `arecord -l` and update `MIC_DEVICE` in `voice.py`.
