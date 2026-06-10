# Mac agent

`mac_agent.py` is a small Flask server that runs **on your Mac** (not the Pi).
It exposes endpoints the Pi's JARVIS calls to control the Mac: run shell
commands, send/read iMessages, read/send Mail, read Calendar, search Contacts.

## Run it on the Mac

```bash
MAC_SECRET=your-shared-secret python3 mac_agent.py    # listens on 0.0.0.0:5001
```

The Pi reaches it at `http://<MAC_IP>:5001`. Set `MAC_IP` and `MAC_SECRET` in the
Pi's `.env`, and use the **same** `MAC_SECRET` when launching this agent so the
two match.

Without this running, the Pi's Mac-control tools simply return an error —
everything else (conversation, weather, web, wikipedia) still works.
