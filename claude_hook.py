#!/usr/bin/env python3
"""Claude Code hook -> stream deck.

Claude Code runs this for SessionStart, UserPromptSubmit, PostToolUse, Notification,
Stop and SessionEnd, with the hook's JSON on stdin. It adds the PID of the `claude`
process that fired it (so deck.py can find the session's terminal window), and for
Stop the text of Claude's last reply. Then it sends one datagram to deck.py's socket.

It never blocks Claude and never fails: if deck.py is not running, the datagram is
simply dropped. Exit code is always 0 and nothing is printed.
"""

import json
import os
import socket
import sys

SOCKET = os.path.join(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"),
                      "atech-deck.sock")


def claude_pid():
    """Walk up from our parent to the `claude` process that runs the hook."""
    pid = os.getppid()
    for _ in range(8):
        try:
            with open(f"/proc/{pid}/comm") as f:
                if f.read().strip() == "claude":
                    return pid
            with open(f"/proc/{pid}/stat") as f:
                pid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            return None
        if pid <= 1:
            return None
    return None


def last_reply(transcript_path):
    """Text of the last assistant message in the session transcript (JSONL)."""
    try:
        with open(transcript_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 256 * 1024))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except (OSError, TypeError):
        return ""
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("type") != "assistant":
            continue
        content = (entry.get("message") or {}).get("content")
        if isinstance(content, str) and content.strip():
            return content
        if isinstance(content, list):
            texts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
            text = "\n".join(t for t in texts if t.strip())
            if text:
                return text
    return ""


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return
    event = data.get("hook_event_name", "")
    msg = {
        "event": event,
        "session_id": data.get("session_id"),
        "cwd": data.get("cwd"),
        "pid": claude_pid(),
    }
    if event == "Notification":
        msg["message"] = data.get("message", "")
        msg["notification_type"] = data.get("notification_type", "")
    elif event == "Stop":
        text = data.get("last_assistant_message") or last_reply(data.get("transcript_path"))
        msg["message"] = (text or "")[:2000]
    elif event == "SessionStart":
        msg["source"] = data.get("source", "")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.setblocking(False)
            s.sendto(json.dumps(msg).encode(), SOCKET)
    except OSError:
        pass  # deck.py not running: nothing to do


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
