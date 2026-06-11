from flask import Flask, request, jsonify
import os
import subprocess
import re
import shlex
import tempfile

app = Flask(__name__)
SECRET = os.getenv("MAC_SECRET")
if not SECRET:
    raise SystemExit("Set the MAC_SECRET environment variable before running "
                     "(it must match MAC_SECRET in the Pi's .env).")

def normalize_open_command(command):
    m = re.match(r"^open\s+-a\s+(.+)$", command.strip(), re.I)
    if not m:
        return command
    rest = m.group(1).strip()
    if rest.startswith('"') or rest.startswith("'"):
        return command
    url_match = re.search(r"\s+(https?://\S+)\s*$", rest)
    if url_match:
        app_name = rest[:url_match.start()].strip()
        url = url_match.group(1)
        return f"open -a {shlex.quote(app_name)} {shlex.quote(url)}"
    return f"open -a {shlex.quote(rest)}"

def esc_applescript(s):
    """Escape a string for use inside AppleScript double quotes."""
    return (s or "").replace("\\", "\\\\").replace('"', '\\"')


def run_applescript(script):
    result = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True, text=True
    )
    out = result.stdout.strip()
    err = result.stderr.strip()
    if result.returncode != 0 and err and not out:
        return "", err
    return out, err

@app.route("/run", methods=["POST"])
def run_command():
    if request.headers.get("X-Secret") != SECRET:
        return jsonify({"error": "Unauthorized"}), 401
    data = request.json
    command = data.get("command")
    if not command:
        return jsonify({"error": "No command provided"}), 400
    command = normalize_open_command(command)
    try:
        result = subprocess.run(
            command, shell=True, capture_output=True,
            text=True, timeout=15
        )
        return jsonify({
            "output": result.stdout.strip(),
            "error": result.stderr.strip(),
            "status": result.returncode
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/messages/send", methods=["POST"])
def send_message():
    if request.headers.get("X-Secret") != SECRET:
        return jsonify({"error": "Unauthorized"}), 401
    data = request.json
    recipient = esc_applescript(data.get("recipient", ""))
    message = esc_applescript(data.get("message", ""))
    script = f'''
    tell application "Messages"
        set targetService to 1st service whose service type is iMessage
        set targetBuddy to buddy "{recipient}" of targetService
        send "{message}" to targetBuddy
    end tell
    '''
    out, err = run_applescript(script)
    return jsonify({"output": out, "error": err})

@app.route("/messages/read", methods=["GET"])
def read_messages():
    if request.headers.get("X-Secret") != SECRET:
        return jsonify({"error": "Unauthorized"}), 401
    script = '''
    tell application "Messages"
        set output to ""
        set chatList to chats
        set n to count of chatList
        if n > 10 then set n to 10
        repeat with i from 1 to n
            try
                set c to item i of chatList
                set chatName to name of c
                set msgList to messages of c
                if (count of msgList) > 0 then
                    set lastMsg to item -1 of msgList
                    set msgText to text of lastMsg
                    set output to output & chatName & ": " & msgText & linefeed
                end if
            end try
        end repeat
        if output is "" then return "No recent messages."
        return output
    end tell
    '''
    out, err = run_applescript(script)
    if err and not out:
        return jsonify({"output": "", "error": err})
    return jsonify({"output": out, "error": err})

@app.route("/mail/read", methods=["GET"])
def read_mail():
    """Deprecated — JARVIS reads Gmail on the Pi, not Apple Mail."""
    if request.headers.get("X-Secret") != SECRET:
        return jsonify({"error": "Unauthorized"}), 401
    return jsonify({
        "output": "",
        "error": "Apple Mail is disabled. Use Gmail via read_gmail on the Pi.",
    })

@app.route("/mail/send", methods=["POST"])
def send_mail():
    if request.headers.get("X-Secret") != SECRET:
        return jsonify({"error": "Unauthorized"}), 401
    data = request.json
    to = data.get("to")
    subject = data.get("subject")
    body = data.get("body")
    script = f'''
    tell application "Mail"
        set newMsg to make new outgoing message with properties {{subject:"{subject}", content:"{body}", visible:true}}
        tell newMsg
            make new to recipient with properties {{address:"{to}"}}
        end tell
        send newMsg
    end tell
    '''
    out, err = run_applescript(script)
    return jsonify({"output": out, "error": err})

@app.route("/calendar/read", methods=["GET"])
def read_calendar():
    if request.headers.get("X-Secret") != SECRET:
        return jsonify({"error": "Unauthorized"}), 401
    script = '''
    tell application "Calendar"
        set output to ""
        set today to current date
        set todayStart to today - (time of today)
        set todayEnd to todayStart + 86400
        repeat with c in every calendar
            repeat with e in every event of c
                try
                    if start date of e >= todayStart and start date of e <= todayEnd then
                        set output to output & summary of e & " at " & (start date of e as string) & "\n"
                    end if
                end try
            end repeat
        end repeat
        if output is "" then return "No events today."
        return output
    end tell
    '''
    out, err = run_applescript(script)
    return jsonify({"output": out, "error": err})

@app.route("/calendar/create", methods=["POST"])
def create_event():
    if request.headers.get("X-Secret") != SECRET:
        return jsonify({"error": "Unauthorized"}), 401
    data = request.json
    title = data.get("title")
    start = data.get("start")
    end = data.get("end")
    script = f'''
    tell application "Calendar"
        tell calendar "Home"
            make new event with properties {{summary:"{title}", start date:date "{start}", end date:date "{end}"}}
        end tell
    end tell
    '''
    out, err = run_applescript(script)
    return jsonify({"output": out, "error": err})

@app.route("/contacts/list", methods=["GET"])
def list_contacts():
    if request.headers.get("X-Secret") != SECRET:
        return jsonify({"error": "Unauthorized"}), 401
    script = '''
    tell application "Contacts"
        set output to ""
        repeat with p in every person
            set output to output & name of p & linefeed
        end repeat
        return output
    end tell
    '''
    out, err = run_applescript(script)
    return jsonify({"output": out, "error": err})

@app.route("/contacts/search", methods=["GET"])
def search_contacts():
    if request.headers.get("X-Secret") != SECRET:
        return jsonify({"error": "Unauthorized"}), 401
    name = esc_applescript(request.args.get("name", ""))
    script = f'''
    tell application "Contacts"
        set output to ""
        set matches to every person whose name contains "{name}"
        repeat with p in matches
            set output to output & name of p
            try
                set output to output & " - " & value of first phone of p
            end try
            try
                set output to output & " - " & value of first email of p
            end try
            set output to output & "\n"
        end repeat
        return output
    end tell
    '''
    out, err = run_applescript(script)
    return jsonify({"output": out, "error": err})

@app.route("/transcribe", methods=["POST"])
def transcribe_audio():
    """Transcribe audio on the Mac (offloads work from the 2 GB Pi)."""
    if request.headers.get("X-Secret") != SECRET:
        return jsonify({"error": "Unauthorized"}), 401
    audio = request.files.get("audio")
    if not audio:
        return jsonify({"error": "No audio provided"}), 400

    whisper_bin = os.getenv("WHISPER_BIN", "whisper")
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        audio.save(tmp.name)
        wav_path = tmp.name

    try:
        result = subprocess.run(
            [whisper_bin, wav_path, "--model", "base", "--language", "en",
             "--output_format", "txt", "--output_dir", os.path.dirname(wav_path)],
            capture_output=True, text=True, timeout=30,
        )
        txt_path = wav_path.rsplit(".", 1)[0] + ".txt"
        if result.returncode != 0 or not os.path.isfile(txt_path):
            hint = (result.stderr or result.stdout or "whisper failed").strip()
            return jsonify({
                "error": f"{whisper_bin} not available or failed. "
                         f"Install: pip install openai-whisper. ({hint[:200]})"
            }), 500
        with open(txt_path, encoding="utf-8") as f:
            text = f.read().strip()
        return jsonify({"text": text})
    except FileNotFoundError:
        return jsonify({
            "error": f"{whisper_bin} not found. pip install openai-whisper on the Mac."
        }), 500
    except subprocess.TimeoutExpired:
        return jsonify({"error": "Transcription timed out"}), 500
    finally:
        for path in (wav_path, wav_path.rsplit(".", 1)[0] + ".txt"):
            try:
                os.remove(path)
            except OSError:
                pass

@app.route("/ping", methods=["GET"])
def ping():
    return jsonify({"status": "online"})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001)