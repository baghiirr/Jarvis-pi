"""
Your Jarvis command map — EDIT THIS FILE to add/change what Jarvis does.

Each command has:
  - "phrases": list of trigger words/phrases. If ANY of these appears in
               what you said, the command fires. Keep them lowercase.
  - "reply":   (optional) text Jarvis speaks back. Use None for no spoken reply.
  - "shell":   (optional) a shell command to run. Use None for none.
  - "speak_output": if True, Jarvis reads the shell command's output aloud.

Commands are checked top to bottom; the FIRST match wins, so put more
specific phrases above more general ones.
"""

COMMANDS = [
    {
        "phrases": ["what time", "the time", "what's the time"],
        "reply": None,
        "shell": "date '+It is %-I:%M %p'",
        "speak_output": True,
    },
    {
        "phrases": ["what date", "what day", "today's date"],
        "reply": None,
        "shell": "date '+Today is %A, %B %-d'",
        "speak_output": True,
    },
    {
        "phrases": ["hello", "hi there", "are you there"],
        "reply": "Hello. I am listening.",
        "shell": None,
        "speak_output": False,
    },
    {
        "phrases": ["how are you"],
        "reply": "I am running fine, thank you.",
        "shell": None,
        "speak_output": False,
    },
    {
        "phrases": ["temperature", "how hot", "cpu temp"],
        "reply": None,
        "shell": "vcgencmd measure_temp | sed 's/temp=/CPU temperature is /; s/.C/ degrees/'",
        "speak_output": True,
    },
    {
        "phrases": ["ip address", "my ip", "network address"],
        "reply": None,
        "shell": "hostname -I | awk '{print \"My IP address is \" $1}'",
        "speak_output": True,
    },
    # ---- Example: run any script / control hardware ----
    # {
    #     "phrases": ["turn on the light", "lights on"],
    #     "reply": "Turning the light on.",
    #     "shell": "python3 /home/baqirhzaidi/scripts/light_on.py",
    #     "speak_output": False,
    # },
]

# Spoken when Jarvis heard a command but none of the phrases above matched.
UNKNOWN_REPLY = "Sorry, I did not understand that command."
