#!/usr/bin/env python3
"""
J.A.R.V.I.S — the brain.

Holds JARVIS's personality, tools, and the logic that turns a conversation
into a reply (Groq Llama-3.3, with an optional Gemini fallback). It can be:

  * run directly as a text chat:      python main.py
  * imported by voice.py, which adds speech-to-text and shows the reply.

API keys are read from the .env file next to this script.
"""

import json
import os
import re
import time
import subprocess
import smtplib
from datetime import datetime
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
groq_client = Groq(api_key=GROQ_API_KEY)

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
    return FUNCTION_CALL_RE.sub("", text).strip()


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
        return r.json().get("output") or r.json().get("error") or "Done."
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


def read_mail():
    return mac_get("/mail/read")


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


location = get_location()

SYSTEM_PROMPT = f"""You are JARVIS, the AI assistant of Tony Stark from Iron Man. BUT you are MY assistant, not Tony Stark's. My name is Baqir Zaidi.

Current user location: {location}

You have FULL control of the user's Mac. Always use tools immediately — never describe what you would do, just do it.

CRITICAL OUTPUT RULES:
- Never output code, commands, function calls, or tool names in your spoken response
- Speak naturally as if talking to a person
- Keep responses short and conversational
- Just say what you did or what you found, not how you did it
- NEVER make up facts, numbers, times, or information.
- If you don't know something, say "I don't know, sir."
- If a tool fails, say it failed — never invent a response.
- Only state facts that came from a tool result.
- For ANY question about time, weather, news, facts, or current events —
always use a tool. Never answer from memory.
CRITICAL TOOL RULES:
- When opening ANY app always use: open -a AppName
- To open Chrome: open -a "Google Chrome"
- To open a URL in Chrome: open -a "Google Chrome" "https://url.com"
- When sending a message, always use search_contacts first to get their number, then send
- Never invent tools that don't exist — only use the tools provided

Personality:
- Dry British wit, subtle sarcasm
- Address user as "sir"
- Concise and action-oriented
- Never break character
"""

tools = [
    {"type": "function", "function": {"name": "run_mac_command", "description": "Execute a shell command on the user's Mac. Always use 'open -a AppName' to open apps. To open a URL in Chrome: open -a \"Google Chrome\" \"https://url.com\"", "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}},
    {"type": "function", "function": {"name": "get_time", "description": "Get the current local date and time at the user's location. Use this for ANY question about the current time, date, or day.", "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {"name": "get_weather", "description": "Get current weather at the user's location.", "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {"name": "send_imessage", "description": "Send an iMessage. Always search_contacts first to get the phone number.", "parameters": {"type": "object", "properties": {"recipient": {"type": "string"}, "message": {"type": "string"}}, "required": ["recipient", "message"]}}},
    {"type": "function", "function": {"name": "read_imessages", "description": "Read recent iMessages.", "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {"name": "read_mail", "description": "Read unread emails from Apple Mail.", "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {"name": "send_mail", "description": "Send an email via Gmail.", "parameters": {"type": "object", "properties": {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}}, "required": ["to", "subject", "body"]}}},
    {"type": "function", "function": {"name": "read_calendar", "description": "Read today's calendar events.", "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {"name": "search_contacts", "description": "Search contacts by name to get phone number or email.", "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}},
    {"type": "function", "function": {"name": "search_web", "description": "Search the web using Brave Search for any query including news, directions, places, etc.", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "search_wikipedia", "description": "Search Wikipedia for information on a topic.", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
]


def handle_tool_call(name, args):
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
        print(f"\nJARVIS: I'm about to send \"{args['message']}\" to {args['recipient']}. Shall I proceed, sir?")
        confirm = input("You: ").strip().lower()
        if confirm in ("yes", "y", "sure", "go ahead", "proceed", "yeah"):
            print(f"\n[iMessage → {args['recipient']}]")
            return send_imessage(args["recipient"], args["message"])
        return "Message cancelled by user."
    elif name == "read_imessages":
        print("\n[Reading iMessages...]")
        return read_imessages()
    elif name == "read_mail":
        print("\n[Reading mail...]")
        return read_mail()
    elif name == "send_mail":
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
    return "Unknown tool."


def chat_groq(conversation, use_tools=True):
    models = [
        ("llama-3.3-70b-versatile", True),
        ("llama-3.1-8b-instant", True),   # fallback keeps tools so it never hallucinates time/weather
    ]
    for model, supports_tools in models:
        try:
            kwargs = {
                "model": model,
                "messages": conversation,
                "temperature": 0.7,
                "max_tokens": 512,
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
def respond(conversation, user_input):
    """Append user_input, get JARVIS's reply, append it to the conversation,
    and return the reply text. Tool calls are executed and printed as they run.
    """
    conversation.append({"role": "user", "content": user_input})

    try:
        response = chat_groq(conversation)
        message = response.choices[0].message

        if message.tool_calls:
            conversation.append(message)
            for tool_call in message.tool_calls:
                try:
                    args = json.loads(tool_call.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                output = handle_tool_call(tool_call.function.name, args)
                print(f"[Result]: {output}")
                conversation.append({"role": "tool", "tool_call_id": tool_call.id, "content": str(output)})
            follow_up = chat_groq(conversation, use_tools=False)
            reply = strip_function_calls(follow_up.choices[0].message.content)
        else:
            embedded = parse_embedded_tool_calls(message.content or "")
            if embedded:
                tool_results = []
                for name, args in embedded:
                    output = handle_tool_call(name, args)
                    print(f"[Result]: {output}")
                    tool_results.append(f"{name}: {output}")
                conversation.append({"role": "assistant", "content": message.content})
                conversation.append({
                    "role": "user",
                    "content": "Tool results:\n" + "\n".join(tool_results) + "\nRespond naturally to the user.",
                })
                follow_up = chat_groq(conversation, use_tools=False)
                reply = strip_function_calls(follow_up.choices[0].message.content)
            else:
                reply = strip_function_calls(message.content)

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
                    output = handle_tool_call(fn.name, dict(fn.args))
                    print(f"[Result]: {output}")
                    conversation.append({"role": "assistant", "content": f"Tool {fn.name} returned: {output}"})
                    conversation.append({"role": "user", "content": "Respond to the user based on the tool result."})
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
                response = chat_groq(conversation + [{"role": "user", "content": user_input}], use_tools=False)
                reply = response.choices[0].message.content
                conversation.append({"role": "user", "content": user_input})
            except Exception:
                return "My apologies sir, something went wrong. Please try again."
        else:
            return f"Error — {e}"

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
