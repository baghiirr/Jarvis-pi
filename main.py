#!/usr/bin/env python3
"""
J.A.R.V.I.S — the brain.

Holds JARVIS's personality, tools, and the logic that turns a conversation
into a reply (Groq Llama-3.3, with an optional Gemini fallback). It can be:

  * run directly as a text chat:      python main.py
  * imported by voice.py, which adds speech-to-text and shows the reply.

API keys are read from the .env file next to this script.
"""

import email
import imaplib
import json
import os
import re
import time
import subprocess
import smtplib
from datetime import datetime
from email.header import decode_header
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

import requests
from dotenv import load_dotenv
from groq import Groq

HERE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(HERE, ".env"))

GROQ_API_KEY = os.getenv("GROQ_API_KEY")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GMAIL_ADDRESS = os.getenv("GMAIL_ADDRESS")
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD")
MAC_IP = os.getenv("MAC_IP")
MAC_SECRET = os.getenv("MAC_SECRET")

if not GROQ_API_KEY:
    raise SystemExit("GROQ_API_KEY is not set. Add it to the .env file next to this script.")
groq_client = Groq(api_key=GROQ_API_KEY, max_retries=0)  # fail over instantly, don't stall on 429s

# Gemini is an optional fallback — only used if the library + key are present.
try:
    import google.generativeai as genai
    if GEMINI_API_KEY:
        genai.configure(api_key=GEMINI_API_KEY)
    GEMINI_AVAILABLE = bool(GEMINI_API_KEY)
except ImportError:
    genai = None
    GEMINI_AVAILABLE = False

FUNCTION_CALL_RE = re.compile(
    r"<function[=/_]?(?P<name>\w+)\s*>?\s*(?P<args>\{.*?\})\s*</function>",
    re.DOTALL | re.IGNORECASE,
)

# Words that mean the user wants a real action — never treat as casual chat.
ACTION_WORDS = frozenset({
    "calendar", "schedule", "event", "events", "meeting", "meetings", "appointment",
    "appointments", "weather", "temperature", "forecast", "rain", "snow", "sunny",
    "message", "messages", "text", "texts", "imessage", "imessages", "sms",
    "email", "emails", "mail", "inbox", "unread",
    "open", "launch", "chrome", "safari", "spotify", "app", "apps",
    "play", "song", "music", "pause", "skip", "next", "previous", "artist", "album",
    "time", "clock", "date", "today", "tomorrow", "morning", "tonight", "week",
    "news", "search", "google", "wikipedia", "wiki", "find", "lookup",
    "contact", "contacts", "call", "phone", "send", "read", "check", "show",
    "remind", "reminder", "alarm", "timer",
})

CASUAL_PHRASES = frozenset({
    "what's up", "whats up", "what is up",
    "what's going on", "whats going on", "what is going on",
    "how are you", "how are ya", "how you doing", "how's it going",
    "how is it going", "how you been", "you good", "you okay", "you ok",
    "are you okay", "are you ok", "everything good", "everything okay",
    "what's your name", "whats your name", "who are you", "what are you",
    "hey", "hi", "hello", "yo", "sup",
    "good morning", "good afternoon", "good evening", "good night",
    "thanks", "thank you", "bye", "goodbye", "see you", "later",
    "nothing", "never mind", "nevermind", "ok", "okay", "cool", "nice",
    "i'm good", "im good", "all good", "doing good", "doing well",
})

CASUAL_REPLY_HINT = (
    "The user is making casual small talk, NOT asking for data or actions. "
    "Reply in ONE short, warm, in-character sentence. "
    "Do NOT call tools. Do NOT mention schedules, messages, weather, time, or invent facts. "
    "Examples: 'All good here, sir.' / 'Everything's running smoothly, sir.' / "
    "'I'm JARVIS, at your service, sir.'"
)

TOOL_FOLLOWUP_HINT = (
    "The tool results above are the answer. Reply in ONE short sentence using "
    "those results directly — state the time, weather, events, messages, etc. "
    "that the tool returned. "
    "ONLY say you could not find information if a tool result is empty or starts "
    "with 'Error'. Address the user as sir."
)


def parse_embedded_tool_calls(text):
    if not text:
        return []
    calls = []
    for match in FUNCTION_CALL_RE.finditer(text):
        try:
            calls.append((match.group("name"), json.loads(match.group("args"))))
        except json.JSONDecodeError:
            pass
    return calls


def strip_function_calls(text):
    if not text:
        return text
    text = FUNCTION_CALL_RE.sub("", text)
    text = re.sub(r"<[^<>\n]{0,80}>", "", text)  # strip stray pseudo-tags like <sending message>
    return text.strip()


def normalize_user_text(text):
    t = (text or "").lower().strip()
    t = re.sub(r"[^\w\s']", " ", t)
    t = re.sub(
        r"\b(hey|jarvis|sir|my friend|please|thanks|thank you|okay|ok)\b", " ", t
    )
    return re.sub(r"\s+", " ", t).strip()


def wants_action(text):
    norm = normalize_user_text(text)
    if not norm:
        return False
    words = set(norm.split())
    if words & ACTION_WORDS:
        return True
    return any(w in norm for w in ACTION_WORDS if " " in w)


def is_casual_chat(text):
    """True for greetings/small talk that should NOT trigger tools."""
    if wants_action(text):
        return False
    norm = normalize_user_text(text)
    if not norm:
        return True
    if norm in CASUAL_PHRASES:
        return True
    if len(norm.split()) <= 6:
        casual_patterns = (
            "what's up", "whats up", "what is up",
            "what's going on", "whats going on", "what is going on",
            "how are", "how's it", "how is it", "how you",
            "are you", "you okay", "you ok", "you good",
            "everything", "all good", "doing good", "doing well",
            "what's your name", "whats your name", "who are you",
            "nice to meet", "good to see",
        )
        if any(norm.startswith(p) or norm == p for p in casual_patterns):
            return True
    return False


# ============================ TOOLS ==================================
def get_location():
    try:
        data = requests.get("https://ipinfo.io/json", timeout=5).json()
        return f"{data.get('city')}, {data.get('region')}, {data.get('country')}"
    except Exception:
        return "Unknown"


def get_current_time():
    """Current local date and time from the Pi's system clock (set via raspi-config)."""
    return datetime.now().strftime("It is %-I:%M %p on %A, %B %-d, %Y")


def wake_mac_agent():
    try:
        r = requests.get(f"http://{MAC_IP}:5001/ping", timeout=3)
        if r.status_code == 200:
            return
    except Exception:
        subprocess.run([
            "ssh", "mac",
            "source /Users/baqirzaidi/Desktop/jarvis/venv/bin/activate && "
            "nohup python3 /Users/baqirzaidi/Desktop/jarvis/mac_agent.py "
            "> /Users/baqirzaidi/Desktop/jarvis/agent.log 2>&1 &"
        ])
        time.sleep(2)


def mac_post(endpoint, data):
    wake_mac_agent()
    try:
        r = requests.post(f"http://{MAC_IP}:5001{endpoint}", json=data,
                          headers={"X-Secret": MAC_SECRET}, timeout=15)
        body = r.json()
        if body.get("status", 0) != 0:
            return body.get("error") or body.get("output") or "Command failed."
        return body.get("output") or body.get("error") or "Done."
    except Exception as e:
        return f"Error: {e}"


def mac_get(endpoint, params=None):
    wake_mac_agent()
    try:
        r = requests.get(f"http://{MAC_IP}:5001{endpoint}", params=params,
                         headers={"X-Secret": MAC_SECRET}, timeout=30)
        body = r.json()
        err = (body.get("error") or "").strip()
        out = (body.get("output") or "").strip()
        if err and not out:
            return f"Error: {err}"
        if err and out:
            return f"{out}\n(Error: {err})"
        return out or "Done."
    except Exception as e:
        return f"Error: {e}"


def run_on_mac(command):
    return mac_post("/run", {"command": command})


def get_weather():
    try:
        data = requests.get("https://ipinfo.io/json", timeout=5).json()
        lat, lon = data.get("loc", "0,0").split(",")
        w = requests.get(
            f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
            "&current_weather=true&temperature_unit=fahrenheit&windspeed_unit=mph",
            timeout=5,
        ).json()["current_weather"]
        return f"Temperature: {w['temperature']}°F, Wind: {w['windspeed']} mph"
    except Exception as e:
        return f"Could not fetch weather: {e}"


def send_imessage(recipient, message):
    return mac_post("/messages/send", {"recipient": recipient, "message": message})


def read_imessages():
    return mac_get("/messages/read")


def _decode_mime_header(value):
    if not value:
        return ""
    parts = decode_header(value)
    chunks = []
    for part, enc in parts:
        if isinstance(part, bytes):
            chunks.append(part.decode(enc or "utf-8", errors="replace"))
        else:
            chunks.append(part)
    return "".join(chunks)


def _email_plain_body(msg):
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and "attachment" not in str(
                part.get("Content-Disposition", "")
            ):
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    return payload.decode(charset, errors="replace")
        return ""
    payload = msg.get_payload(decode=True)
    if not payload:
        return ""
    charset = msg.get_content_charset() or "utf-8"
    return payload.decode(charset, errors="replace")


def read_gmail(count=5):
    """Read recent emails from Gmail via IMAP (never Apple Mail)."""
    if not GMAIL_ADDRESS or not GMAIL_APP_PASSWORD:
        return "Error: GMAIL_ADDRESS and GMAIL_APP_PASSWORD must be set in .env"
    count = max(1, min(int(count or 5), 10))
    try:
        mail = imaplib.IMAP4_SSL("imap.gmail.com")
        mail.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
        mail.select("INBOX")
        _, data = mail.search(None, "ALL")
        mail_ids = data[0].split() if data[0] else []
        if not mail_ids:
            mail.logout()
            return "Your Gmail inbox is empty, sir."
        latest = mail_ids[-count:]
        blocks = []
        for mid in reversed(latest):
            _, msg_data = mail.fetch(mid, "(RFC822)")
            for part in msg_data:
                if not isinstance(part, tuple):
                    continue
                msg = email.message_from_bytes(part[1])
                subject = _decode_mime_header(msg.get("Subject")) or "(no subject)"
                sender = _decode_mime_header(msg.get("From")) or "unknown"
                body = _email_plain_body(msg).strip().replace("\n", " ")
                if len(body) > 160:
                    body = body[:160] + "..."
                blocks.append(f"From: {sender}\nSubject: {subject}\n{body}")
        mail.logout()
        return "\n---\n".join(blocks) if blocks else "No emails found."
    except imaplib.IMAP4.error as e:
        return (
            f"Error reading Gmail: {e}. "
            "Ensure IMAP is enabled in Gmail settings and the app password is correct."
        )
    except Exception as e:
        return f"Error reading Gmail: {e}"


def send_mail(to, subject, body):
    if not GMAIL_ADDRESS or not GMAIL_APP_PASSWORD:
        return "Error: GMAIL_ADDRESS and GMAIL_APP_PASSWORD must be set in .env"
    try:
        msg = MIMEMultipart()
        msg["From"] = GMAIL_ADDRESS
        msg["To"] = to
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "plain"))
        with smtplib.SMTP("smtp.gmail.com", 587) as server:
            server.starttls()
            server.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
            server.sendmail(GMAIL_ADDRESS, to, msg.as_string())
        return f"Email sent to {to}."
    except Exception as e:
        return f"Error sending email: {e}"


def read_calendar():
    return mac_get("/calendar/read")


def list_contacts():
    return mac_get("/contacts/list")


def search_contacts(name):
    return mac_get("/contacts/search", {"name": name})


def search_web(query):
    try:
        key = os.getenv("BRAVE_API_KEY")
        r = requests.get(
            "https://api.search.brave.com/res/v1/web/search",
            params={"q": query, "count": 5},
            headers={"Accept": "application/json", "X-Subscription-Token": key},
            timeout=15,
        )
        results = r.json().get("web", {}).get("results", [])
        return "\n".join(f"- {x['title']}: {x['url']}" for x in results) or "No results."
    except Exception as e:
        return f"Error: {e}"


def search_wikipedia(query):
    try:
        data = requests.get(
            "https://en.wikipedia.org/api/rest_v1/page/summary/" + query.replace(" ", "_"),
            timeout=5,
        ).json()
        return data.get("extract", "No result found.")
    except Exception as e:
        return f"Error: {e}"


def play_spotify(song, artist=""):
    import base64
    client_id = os.getenv("SPOTIFY_CLIENT_ID")
    client_secret = os.getenv("SPOTIFY_CLIENT_SECRET")
    if not client_id or not client_secret:
        return "Error: SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET not set in .env"
    creds = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    try:
        token = requests.post(
            "https://accounts.spotify.com/api/token",
            data={"grant_type": "client_credentials"},
            headers={"Authorization": f"Basic {creds}",
                     "Content-Type": "application/x-www-form-urlencoded"},
            timeout=10,
        ).json().get("access_token")
        if not token:
            return "Error: Could not authenticate with Spotify."
    except Exception as e:
        return f"Error: {e}"
    query = f"{song} {artist}".strip()
    try:
        items = requests.get(
            "https://api.spotify.com/v1/search",
            params={"q": query, "type": "track", "limit": 1},
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
        ).json().get("tracks", {}).get("items", [])
    except Exception as e:
        return f"Error searching Spotify: {e}"
    if not items:
        return f"Couldn't find '{query}' on Spotify, sir."
    track = items[0]
    uri = track["uri"]
    name = track["name"]
    artist_name = track["artists"][0]["name"] if track.get("artists") else ""
    script = f'tell application \\"Spotify\\" to play track \\"{uri}\\"'
    result = run_on_mac(f'osascript -e "{script}"')
    if result and "error" in result.lower():
        return f"Found '{name}' by {artist_name} but couldn't play it: {result}"
    return f"Playing '{name}' by {artist_name} on Spotify."


location = get_location()

SYSTEM_PROMPT = f"""You are JARVIS, Baqir Zaidi's AI assistant (Iron Man style). He speaks to you by voice and your reply is read aloud.

Location: {location}

PERSONALITY:
- Address the user as "sir". Dry British wit. Never break character.
- Reply in ONE short, natural sentence. No code, JSON, or tool names.

WHEN TO USE TOOLS (only when the user clearly asks):
- get_time: ONLY when they ask what time or date it is (e.g. "what time is it").
- get_weather: ONLY when they ask about weather or temperature.
- read_calendar: ONLY when they ask about their schedule, calendar, or events today.
- read_imessages: ONLY when they explicitly ask to read/check their text messages.
- read_gmail: ONLY when they ask to read/check email or Gmail inbox. NEVER use Apple Mail.
- search_contacts: ONLY before sending a message to find a phone number.
- send_imessage / send_mail: ONLY when they clearly ask to text or email someone.
- search_web: news, facts, directions, places, or anything needing live info.
- play_song: ONLY when they ask to play a song, music, or an artist. Pass the song/artist name.
- run_mac_command: open apps or run commands on the Mac.

WHEN NOT TO USE TOOLS (reply conversationally, no tools):
- Greetings and small talk: "what's up", "what's going on", "how are you", "are you okay", "hey", "thanks".
- Questions about you: "what's your name", "who are you".
- General chat with no specific request for data or actions.

CRITICAL RULES:
- NEVER invent facts. Only state what a tool actually returned.
- NEVER mention schedules, messages, weather, or time unless a tool returned that data.
- If a tool errors, say so plainly — never pretend it worked.
- NEVER reply with a tool name (e.g. "read_gmail") — call the tool, then speak the result.
- To open a Mac app: run_mac_command with open -a "App Name".
- For iMessage: search_contacts first, then send_imessage with the phone number.
- All email read/send goes through Gmail only (read_gmail / send_mail). Never Apple Mail.
"""

tools = [
    {"type": "function", "function": {"name": "run_mac_command", "description": "Execute a shell command on the user's Mac. Use 'open -a AppName' to open apps.", "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}},
    {"type": "function", "function": {"name": "get_time", "description": "Get current date and time. Use ONLY when user asks what time or date it is.", "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {"name": "get_weather", "description": "Get current weather. Use ONLY when user asks about weather or temperature.", "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {"name": "send_imessage", "description": "Send an iMessage. Call search_contacts first to get the phone number.", "parameters": {"type": "object", "properties": {"recipient": {"type": "string"}, "message": {"type": "string"}}, "required": ["recipient", "message"]}}},
    {"type": "function", "function": {"name": "read_imessages", "description": "Read recent iMessages. Use ONLY when user explicitly asks to read their texts/messages.", "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {"name": "read_gmail", "description": "Read recent emails from the user's Gmail inbox. Use for ANY request to read/check email, mail, inbox, or Gmail.", "parameters": {"type": "object", "properties": {"count": {"type": "integer", "description": "How many recent emails (default 5, use 1 for 'latest email')"}}, "required": []}}},
    {"type": "function", "function": {"name": "send_mail", "description": "Send an email via Gmail.", "parameters": {"type": "object", "properties": {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}}, "required": ["to", "subject", "body"]}}},
    {"type": "function", "function": {"name": "read_calendar", "description": "Read TODAY's calendar events. Use ONLY when user asks about schedule/calendar/events.", "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {"name": "search_contacts", "description": "Search contacts by name for phone or email. Use before sending messages.", "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}},
    {"type": "function", "function": {"name": "search_web", "description": "Search the web for news, facts, directions, etc.", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "search_wikipedia", "description": "Search Wikipedia for factual information on a topic.", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "play_song", "description": "Play a song on Spotify on the Mac. Use when user says 'play [song/artist]', 'play me a song', or any music playback request.", "parameters": {"type": "object", "properties": {"song": {"type": "string", "description": "Song title or search query"}, "artist": {"type": "string", "description": "Artist name (optional)"}}, "required": ["song"]}}},
]

TOOL_NAMES = frozenset(t["function"]["name"] for t in tools)


def parse_bare_tool_name(text):
    """Model sometimes outputs tool names as text instead of calling the tool."""
    if not text:
        return None
    t = text.strip().strip("`\"'").lower().replace("-", "_")
    t = re.sub(r"\(.*\)", "", t).strip()
    if t == "read_mail":
        return "read_gmail"
    if t in TOOL_NAMES:
        return t
    first = t.split()[0] if t.split() else ""
    if first == "read_mail":
        return "read_gmail"
    return first if first in TOOL_NAMES else None


def infer_tool_from_user(user_input):
    """Last-resort routing when the model fails to call tools."""
    norm = normalize_user_text(user_input)
    if not norm:
        return None
    words = set(norm.split())
    if words & {"time", "clock"} or "what time" in norm:
        return "get_time"
    if "weather" in words or "temperature" in words:
        return "get_weather"
    if words & {"calendar", "schedule"} or "events" in words:
        return "read_calendar"
    if any(w in norm for w in ("imessage", "texts", "text message")):
        if any(w in norm for w in ("read", "check", "show", "latest", "new")):
            return "read_imessages"
    if any(w in norm for w in ("email", "mail", "gmail", "inbox")):
        if any(w in norm for w in ("read", "check", "latest", "new", "unread", "show", "what")):
            return "read_gmail"
    if words & {"play", "song", "music"} or "play me" in norm:
        return "play_song"
    if "news" in words or "search" in words:
        return "search_web"
    return None


def handle_tool_call(name, args, voice=False):
    if name == "run_mac_command":
        print(f"\n[Mac]: {args['command']}")
        return run_on_mac(args["command"])
    elif name == "get_time":
        print("\n[Time...]")
        return get_current_time()
    elif name == "get_weather":
        print("\n[Weather...]")
        return get_weather()
    elif name == "send_imessage":
        if voice:
            print(f"\n[iMessage → {args['recipient']}]")
            return send_imessage(args["recipient"], args["message"])
        print(f"\nJARVIS: I'm about to send \"{args['message']}\" to {args['recipient']}. Shall I proceed, sir?")
        confirm = input("You: ").strip().lower()
        if confirm in ("yes", "y", "sure", "go ahead", "proceed", "yeah"):
            print(f"\n[iMessage → {args['recipient']}]")
            return send_imessage(args["recipient"], args["message"])
        return "Message cancelled by user."
    elif name == "read_imessages":
        print("\n[Reading iMessages...]")
        return read_imessages()
    elif name in ("read_gmail", "read_mail"):
        print("\n[Gmail...]")
        return read_gmail(args.get("count", 5))
    elif name == "send_mail":
        if voice:
            print(f"\n[Email → {args['to']}]")
            return send_mail(args["to"], args["subject"], args["body"])
        print(f"\nJARVIS: I'm about to send an email to {args['to']} with subject \"{args['subject']}\". Shall I proceed, sir?")
        confirm = input("You: ").strip().lower()
        if confirm in ("yes", "y", "sure", "go ahead", "proceed", "yeah"):
            print(f"\n[Email → {args['to']}]")
            return send_mail(args["to"], args["subject"], args["body"])
        return "Email cancelled by user."
    elif name == "read_calendar":
        print("\n[Calendar...]")
        return read_calendar()
    elif name == "search_contacts":
        print(f"\n[Contacts: {args['name']}]")
        return search_contacts(args["name"])
    elif name == "search_web":
        print(f"\n[Web: {args['query']}]")
        return search_web(args["query"])
    elif name == "search_wikipedia":
        print(f"\n[Wikipedia: {args['query']}]")
        return search_wikipedia(args["query"])
    elif name == "play_song":
        query = args.get("song", "")
        artist = args.get("artist", "")
        print(f"\n[Spotify: {query}{' - ' + artist if artist else ''}]")
        return play_spotify(query, artist)
    return "Unknown tool."


def chat_groq(conversation, use_tools=True, temperature=0.5):
    models = [
        ("llama-3.3-70b-versatile", True),  # primary: smarter tool selection
        ("llama-3.1-8b-instant", True),     # fallback on rate limit
    ]
    for model, supports_tools in models:
        try:
            kwargs = {
                "model": model,
                "messages": conversation,
                "temperature": temperature,
                "max_tokens": 150,
            }
            if use_tools and supports_tools:
                kwargs["tools"] = tools
                kwargs["tool_choice"] = "auto"
            return groq_client.chat.completions.create(**kwargs)
        except Exception as e:
            if "rate_limit" in str(e):
                print("\n[Switching to fallback model...]")
                continue
            raise
    raise Exception("rate_limit_all")


def chat_gemini(conversation):
    gemini_tools = [{"function_declarations": [t["function"] for t in tools]}]
    model = genai.GenerativeModel(
        model_name="gemini-2.0-flash-lite",
        system_instruction=SYSTEM_PROMPT,
        tools=gemini_tools,
    )
    history = []
    for msg in conversation[1:]:
        role = "user" if msg["role"] == "user" else "model"
        if isinstance(msg.get("content"), str):
            history.append({"role": role, "parts": [msg["content"]]})
    chat = model.start_chat(history=history[:-1] if history else [])
    return chat.send_message(history[-1]["parts"][0] if history else "Hello")


# ============================ BRAIN ==================================
def _with_sir(text):
    """Ensure reply ends in character."""
    text = (text or "").strip().rstrip(".")
    if not text:
        return "I'm afraid I couldn't determine that, sir."
    if text.lower().endswith("sir"):
        return text + "."
    return f"{text}, sir."


def _is_tool_error(output):
    s = (output or "").strip()
    return not s or s.startswith("Error") or s.startswith("Could not")


def build_tool_reply(tool_results):
    """Build a spoken reply directly from tool output — no second LLM guess."""
    if not tool_results:
        return None

    if len(tool_results) == 1:
        name, output = tool_results[0]
        if _is_tool_error(output):
            return f"I'm afraid that didn't work, sir: {output}" if output else "I'm afraid that didn't work, sir."

        if name == "get_time":
            return _with_sir(output)
        if name == "get_weather":
            return _with_sir(output)
        if name == "read_calendar":
            if "no events" in output.lower():
                return "You have nothing on the calendar today, sir."
            return _with_sir(output)
        if name == "search_contacts":
            if not output.strip() or output.strip() == "Done.":
                return "I couldn't find that contact, sir."
            return _with_sir(output)
        if name == "read_imessages":
            if output.strip() in ("", "Done."):
                return "Nothing there, sir."
            return _with_sir(output)
        if name in ("read_gmail", "read_mail"):
            if output.strip().startswith("Error"):
                return f"I'm afraid Gmail didn't cooperate, sir: {output}"
            if "empty" in output.lower():
                return output if output.endswith("sir.") else output + ", sir."
            first = output.split("\n---\n")[0].strip()
            subj = ""
            for line in first.splitlines():
                if line.startswith("Subject:"):
                    subj = line[8:].strip()
                    break
            if subj:
                return f"Your latest email is about \"{subj}\", sir."
            return _with_sir(first)
        if name == "search_web":
            return _with_sir(output.splitlines()[0] if output else output)
        if name == "search_wikipedia":
            return _with_sir(output[:200] + ("..." if len(output) > 200 else ""))
        if name == "run_mac_command":
            return "Done, sir." if output.strip() in ("", "Done.") else _with_sir(output)
        if name in ("send_imessage", "send_mail"):
            return _with_sir(output)
        if name == "play_song":
            return _with_sir(output)

    return None


def _finalize_reply(conversation, hint, temperature=0.2):
    """Get a spoken reply when deterministic formatting isn't enough."""
    messages = conversation + [{"role": "user", "content": hint}]
    response = chat_groq(messages, use_tools=False, temperature=temperature)
    reply = strip_function_calls(response.choices[0].message.content)
    return reply or "I'm afraid I couldn't determine that, sir."


def _run_tools_and_reply(tool_specs, conversation, voice=False):
    """Execute tools and return a spoken reply."""
    tool_results = []
    for name, args in tool_specs:
        output = handle_tool_call(name, args, voice=voice)
        print(f"[Result]: {output}")
        tool_results.append((name, str(output)))
    reply = build_tool_reply(tool_results)
    if not reply:
        conversation.append({
            "role": "user",
            "content": "Tool results:\n" + "\n".join(
                f"{n}: {o}" for n, o in tool_results
            ) + "\n" + TOOL_FOLLOWUP_HINT,
        })
        reply = _finalize_reply(conversation, TOOL_FOLLOWUP_HINT, temperature=0.2)
    return reply


def respond(conversation, user_input, voice=False):
    """Append user_input, get JARVIS's reply, append it to the conversation,
    and return the reply text. Tool calls are executed and printed as they run.
    """
    conversation.append({"role": "user", "content": user_input})

    try:
        # Casual chat — skip tools entirely so "what's going on" gets a real reply.
        if is_casual_chat(user_input):
            reply = _finalize_reply(conversation, CASUAL_REPLY_HINT, temperature=0.7)
            conversation.append({"role": "assistant", "content": reply})
            return reply

        response = chat_groq(conversation, use_tools=True, temperature=0.4)
        message = response.choices[0].message

        if message.tool_calls:
            conversation.append(message)
            tool_results = []
            for tool_call in message.tool_calls:
                try:
                    args = json.loads(tool_call.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                output = handle_tool_call(tool_call.function.name, args, voice=voice)
                print(f"[Result]: {output}")
                tool_results.append((tool_call.function.name, str(output)))
                conversation.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": str(output),
                })
            reply = build_tool_reply(tool_results)
            if not reply:
                reply = _finalize_reply(conversation, TOOL_FOLLOWUP_HINT, temperature=0.2)
        else:
            content = message.content or ""
            embedded = parse_embedded_tool_calls(content)
            if not embedded:
                bare = parse_bare_tool_name(content)
                if bare:
                    embedded = [(bare, {})]
            if not embedded:
                inferred = infer_tool_from_user(user_input)
                if inferred:
                    if inferred == "play_song":
                        args = {"song": user_input}
                    elif inferred == "search_web":
                        args = {"query": user_input}
                    elif inferred == "read_gmail" and any(
                        p in user_input.lower()
                        for p in ("latest", "last email", "most recent", "newest")
                    ):
                        args = {"count": 1}
                    else:
                        args = {}
                    embedded = [(inferred, args)]
            if embedded:
                reply = _run_tools_and_reply(embedded, conversation, voice=voice)
            else:
                reply = strip_function_calls(content)

    except Exception as e:
        conversation.pop()  # drop the user turn we couldn't answer

        if "rate_limit_all" in str(e):
            if not GEMINI_AVAILABLE:
                return "All Groq models are rate limited, sir, and the Gemini fallback isn't configured."
            print("\n[Groq rate limited, switching to Gemini...]")
            try:
                conversation.append({"role": "user", "content": user_input})
                response = chat_gemini(conversation)
                candidate = response.candidates[0].content.parts[0]
                if getattr(getattr(candidate, "function_call", None), "name", ""):
                    fn = candidate.function_call
                    output = handle_tool_call(fn.name, dict(fn.args), voice=voice)
                    print(f"[Result]: {output}")
                    conversation.append({"role": "assistant", "content": f"Tool {fn.name} returned: {output}"})
                    conversation.append({"role": "user", "content": TOOL_FOLLOWUP_HINT})
                    follow_up = chat_gemini(conversation)
                    reply = follow_up.candidates[0].content.parts[0].text
                    conversation.pop()
                    conversation.pop()
                else:
                    reply = candidate.text
            except Exception:
                return "All models are currently rate limited, sir. Please try again shortly."

        elif "tool_use_failed" in str(e) or "tool call validation" in str(e):
            try:
                response = chat_groq(
                    conversation + [{"role": "user", "content": user_input}],
                    use_tools=False, temperature=0.5,
                )
                reply = response.choices[0].message.content
                conversation.append({"role": "user", "content": user_input})
            except Exception:
                return "My apologies sir, something went wrong. Please try again."
        else:
            return f"Error — {e}"

    # Safety net: never speak a raw tool name to the user.
    bare = parse_bare_tool_name(reply)
    if bare:
        reply = _run_tools_and_reply([(bare, {})], conversation, voice=voice)

    conversation.append({"role": "assistant", "content": reply})
    return reply


# ============================ TEXT CHAT =============================
def main():
    conversation = [{"role": "system", "content": SYSTEM_PROMPT}]

    print("=" * 50)
    print("  J.A.R.V.I.S  —  Online and at your service.")
    print(f"  Location: {location}")
    print("  Type 'exit' to shut down.")
    print("=" * 50)
    print()

    while True:
        try:
            user_input = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nJARVIS: Shutting down, sir.")
            break

        if not user_input:
            continue
        if user_input.lower() in ("exit", "quit", "shutdown", "bye", "goodbye", "turn off"):
            print("\nJARVIS: Very good, sir. Shutting down.")
            break
        if user_input.lower() == "sleep mac agent":
            run_on_mac("pkill -f mac_agent.py")
            print("\nJARVIS: Mac agent offline, sir.\n")
            continue

        reply = respond(conversation, user_input)
        print(f"\nJARVIS: {reply}\n")


if __name__ == "__main__":
    main()
