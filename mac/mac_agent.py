from flask import Flask, request, jsonify
import os
import subprocess
import re
import shlex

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

def run_applescript(script):
    result = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True, text=True
    )
    return result.stdout.strip(), result.stderr.strip()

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
    recipient = data.get("recipient")
    message = data.get("message")
    script = f'''
    tell application "Messages"
        set targetService to 1st service whose service type = iMessage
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
        repeat with c in (get every chat)
            set lastMsg to last message of c
            set output to output & (get name of c) & ": " & (get content of lastMsg) & "\n"
        end repeat
        return output
    end tell
    '''
    out, err = run_applescript(script)
    return jsonify({"output": out, "error": err})

@app.route("/mail/read", methods=["GET"])
def read_mail():
    if request.headers.get("X-Secret") != SECRET:
        return jsonify({"error": "Unauthorized"}), 401
    count = request.args.get("count", 5)
    script = f'''
    tell application "Mail"
        set output to ""
        set msgs to (messages of inbox whose read status is false)
        set msgCount to count of msgs
        if msgCount > {count} then set msgCount to {count}
        repeat with i from 1 to msgCount
            set m to item i of msgs
            set output to output & "From: " & (sender of m) & "\n"
            set output to output & "Subject: " & (subject of m) & "\n"
            set output to output & "---\n"
        end repeat
        return output
    end tell
    '''
    out, err = run_applescript(script)
    return jsonify({"output": out, "error": err})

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

@app.route("/contacts/search", methods=["GET"])
def search_contacts():
    if request.headers.get("X-Secret") != SECRET:
        return jsonify({"error": "Unauthorized"}), 401
    name = request.args.get("name", "")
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

@app.route("/ping", methods=["GET"])
def ping():
    return jsonify({"status": "online"})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001)