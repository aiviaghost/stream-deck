#!/bin/sh
# Runs itself with the Python of the `atech` uv tool, which has the atech package.
''''exec "$HOME/.local/share/uv/tools/atech/bin/python" "$0" "$@" # '''
"""Atech stream deck: the laptop side.

- Knob (ports 1+2): switches Hyprland workspaces (clockwise = next).
- Big Screen (ports 7+8): Claude Code sessions. A card for each session that finished
  or needs your input, or a list of all sessions when nothing is waiting.
- Left button (port 3):  OPEN    - focus that session's terminal window.
- Right button (port 6): DISMISS - drop the notification (hold 0.7 s: drop all);
                         NEXT    - in the session list, move the highlight down.
- Knob press: toggles the knob between workspaces and sessions. In sessions mode
  the Big Screen shows the session list (cards wait until you leave the mode),
  turning moves the highlight (clockwise = up) and the left button opens the
  highlighted session.
- While the screen is locked (hyprlock, swaylock, ...) the Big Screen only shows
  the Claude mascot, and the knob and buttons do nothing.

Claude Code tells us what its sessions do through hooks (claude_hook.py, set up in
~/.claude/settings.json), which send datagrams to $XDG_RUNTIME_DIR/atech-deck.sock.

Run it in the Hyprland session:  ./deck.py
Needs the firmware from project.yaml on the board (`atech upload .`).
"""

import glob
import json
import os
import re
import socket
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Optional

from atech import Board, NoBoardFoundError

LONG_PRESS = 0.7          # seconds: hold DISMISS to clear every notification
REFRESH = 15.0            # seconds: redraw for "2m ago" labels, check sessions are alive
LOCK_POLL = 0.25          # seconds: how often to ask Hyprland if the screen is locked
LIST_ROWS = 7             # rows the session list shows at once
DECK_SOCKET = os.path.join(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"),
                           "atech-deck.sock")


# ----------------------------------------------------------------- Hyprland

def hypr_dir() -> str:
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if sig:
        return os.path.join(runtime, "hypr", sig)
    dirs = sorted(glob.glob(os.path.join(runtime, "hypr", "*")), key=os.path.getmtime)
    if not dirs:
        sys.exit("Hyprland does not seem to be running (no socket in $XDG_RUNTIME_DIR/hypr).")
    return dirs[-1]


HYPR = hypr_dir()


def hyprctl(command: str) -> str:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(os.path.join(HYPR, ".socket.sock"))
        s.sendall(command.encode())
        chunks = []
        while chunk := s.recv(65536):
            chunks.append(chunk)
    return b"".join(chunks).decode(errors="replace")


def hypr_dispatch(lua: str) -> None:
    # Hyprland 0.57+ with a Lua config: dispatch takes Lua (hl.dsp.*).
    reply = hyprctl(f"dispatch {lua}").strip()
    if reply != "ok":
        print(f"Hyprland refused {lua!r}: {reply}", file=sys.stderr, flush=True)


def hypr_clients() -> list[dict]:
    try:
        return json.loads(hyprctl("j/clients"))
    except (OSError, ValueError):
        return []


def hypr_active_address() -> Optional[str]:
    try:
        return json.loads(hyprctl("j/activewindow")).get("address")
    except (OSError, ValueError):
        return None


def hypr_locked() -> bool:
    """Is the session locked? Hyprland knows this for every lock screen that uses the
    ext-session-lock protocol (hyprlock, swaylock, ...). No answer counts as locked,
    so session data is never shown by mistake."""
    try:
        return json.loads(hyprctl("j/locked"))["locked"] is not False
    except (OSError, ValueError, KeyError, TypeError):
        return True


# ----------------------------------------------------------------- processes

def parent_pid(pid: int) -> Optional[int]:
    try:
        with open(f"/proc/{pid}/stat") as f:
            return int(f.read().rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return None


def ancestors(pid: int) -> list[int]:
    chain = []
    while pid and pid > 1 and len(chain) < 16:
        chain.append(pid)
        pid = parent_pid(pid)
    return chain


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def running_claude_pids() -> list[int]:
    pids = []
    for comm in glob.glob("/proc/[0-9]*/comm"):
        try:
            with open(comm) as f:
                if f.read().strip() == "claude":
                    pids.append(int(comm.split("/")[2]))
        except (OSError, ValueError):
            pass
    return pids


def proc_cwd(pid: int) -> str:
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return ""


# ----------------------------------------------------------------- text for the board

_SUBS = {"—": "-", "–": "-", "‘": "'", "’": "'", "“": '"',
         "”": '"', "…": "...", "→": "->", "•": "-", "·": "-"}


def ascii_text(text: str) -> str:
    """Plain one-line ASCII: the board's fonts have nothing else, and tabs/newlines
    are the view's separators."""
    text = "".join(_SUBS.get(ch, ch) for ch in text)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[`*_#>|]+", "", text)              # markdown punctuation
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)  # [label](url) -> label
    return re.sub(r"\s+", " ", text).strip()


def summary(text: str, limit: int = 110) -> str:
    text = ascii_text(text)
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(",.;:-") + "..."


def ago(t: float) -> str:
    s = int(time.time() - t)
    if s < 60:
        return "now"
    if s < 3600:
        return f"{s // 60}m ago"
    if s < 86400:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


def short_path(path: str) -> str:
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path.startswith(home) else path


# ----------------------------------------------------------------- state

@dataclass
class Session:
    key: str                      # "pid:<claude pid>", or "sid:<session id>" without a pid
    pid: Optional[int]
    cwd: str = ""
    state: str = "idle"           # working | input | idle
    changed: float = field(default_factory=time.time)
    window: Optional[str] = None  # Hyprland window address
    title: str = ""               # window title (Claude Code sets it to the session title)

    def name(self) -> str:
        return self.title or os.path.basename(self.cwd.rstrip("/")) or "Claude session"


@dataclass
class Note:
    key: str                      # session key
    kind: str                     # done | input
    message: str
    time: float = field(default_factory=time.time)


class Deck:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.dirty = threading.Event()
        self.sessions: dict[str, Session] = {}
        self.notes: list[Note] = []          # newest first
        self.selected: Optional[str] = None  # session key highlighted in the list
        self.browse = False                  # knob mode: False = workspaces, True = sessions
        self.list_first = 0                  # index of the top visible row in the session list
        self.last_sent: Optional[str] = None # view on the board; None = send again
        self.locked = hypr_locked()          # screen locked: show nothing, ignore the controls
        for pid in running_claude_pids():    # sessions already running before deck.py
            self.sessions[f"pid:{pid}"] = Session(key=f"pid:{pid}", pid=pid, cwd=proc_cwd(pid))
        self.refresh_windows()

    # --- helpers (call with the lock held)

    def touch(self) -> None:
        self.dirty.set()

    def session_for(self, msg: dict) -> Session:
        pid = msg.get("pid")
        key = f"pid:{pid}" if pid else f"sid:{msg.get('session_id')}"
        s = self.sessions.get(key)
        if s is None:
            s = self.sessions[key] = Session(key=key, pid=pid)
            self.refresh_windows()
        if msg.get("cwd"):
            s.cwd = msg["cwd"]
        return s

    def drop_notes(self, key: str, kind: Optional[str] = None) -> None:
        self.notes = [n for n in self.notes if not (n.key == key and (kind is None or n.kind == kind))]

    def add_note(self, s: Session, kind: str, message: str) -> None:
        self.drop_notes(s.key)                       # one card per session: the latest
        self.notes.insert(0, Note(s.key, kind, message))

    def refresh_windows(self) -> None:
        """Match each session's claude process to its terminal window, and read titles."""
        by_pid = {}
        for c in hypr_clients():
            by_pid.setdefault(c.get("pid"), c)
        for s in self.sessions.values():
            if not s.pid:
                continue
            for p in ancestors(s.pid):
                c = by_pid.get(p)
                if c:
                    s.window, s.title = c.get("address"), ascii_text(c.get("title", ""))
                    break

    def ordered_sessions(self) -> list[Session]:
        rank = {"input": 0, "working": 1, "idle": 2}
        return sorted(self.sessions.values(), key=lambda s: (rank.get(s.state, 3), -s.changed))

    # --- events from Claude Code hooks

    def on_hook(self, msg: dict) -> None:
        event = msg.get("event")
        with self.lock:
            if event == "SessionEnd":
                key = f"pid:{msg['pid']}" if msg.get("pid") else f"sid:{msg.get('session_id')}"
                self.sessions.pop(key, None)
                self.drop_notes(key)
                self.touch()
                return
            s = self.session_for(msg)
            now = time.time()
            if event == "SessionStart":
                s.state, s.changed = "idle", now
            elif event == "UserPromptSubmit":
                s.state, s.changed = "working", now
                self.drop_notes(s.key)               # you are back in this session
            elif event == "PostToolUse":
                if s.state != "working":
                    s.state, s.changed = "working", now
                    self.drop_notes(s.key, "input")  # the permission prompt was answered
            elif event == "Notification":
                ntype = msg.get("notification_type", "")
                text = msg.get("message", "")
                if ntype == "idle_prompt" or "waiting for your input" in text.lower():
                    return                           # Stop already said it is done
                s.state, s.changed = "input", now
                self.refresh_windows()
                self.add_note(s, "input", text or "Claude needs your input")
            elif event == "Stop":
                s.state, s.changed = "idle", now
                self.refresh_windows()
                if not self.locked and s.window and s.window == hypr_active_address():
                    self.drop_notes(s.key)           # you are looking at it already
                else:
                    self.add_note(s, "done", msg.get("message") or "Finished.")
            self.touch()

    # --- Hyprland: focusing a session's window reads its notification

    def on_focus(self, address: str) -> None:
        with self.lock:
            for s in self.sessions.values():
                if s.window and s.window.lower().removeprefix("0x") == address.lower().removeprefix("0x"):
                    if any(n.key == s.key for n in self.notes):
                        self.drop_notes(s.key)
                        self.touch()

    # --- buttons

    def press_open(self) -> None:
        with self.lock:
            if self.notes and not self.browse:
                target = self.sessions.get(self.notes[0].key)
                self.notes.pop(0)
            else:
                target = self.sessions.get(self.selected or "")
            if target:
                self.refresh_windows()
            self.touch()
        if target and target.window:
            hypr_dispatch(f'hl.dsp.focus({{ window = "address:{target.window}" }})')

    def press_next(self, long: bool) -> None:
        with self.lock:
            if self.notes and not self.browse:
                if long:
                    self.notes.clear()
                else:
                    self.notes.pop(0)
            else:
                self.move_selection(1)
            self.touch()

    def move_selection(self, steps: int) -> None:
        """Move the list highlight by `steps` rows (positive = down), wrapping."""
        with self.lock:
            order = [s.key for s in self.ordered_sessions()]
            if order:
                i = order.index(self.selected) if self.selected in order else 0
                self.selected = order[(i + steps) % len(order)]
            self.touch()

    def toggle_browse(self) -> None:
        with self.lock:
            self.browse = not self.browse
            self.touch()

    # --- housekeeping

    def set_locked(self, locked: bool) -> None:
        with self.lock:
            if locked != self.locked:
                self.locked = locked
                self.touch()

    def tick(self) -> None:
        with self.lock:
            dead = [k for k, s in self.sessions.items() if s.pid and not alive(s.pid)]
            for k in dead:
                self.sessions.pop(k)
                self.drop_notes(k)
            # A claude started before its first hook fired is picked up here.
            for pid in running_claude_pids():
                if f"pid:{pid}" not in self.sessions:
                    self.sessions[f"pid:{pid}"] = Session(key=f"pid:{pid}", pid=pid, cwd=proc_cwd(pid))
            self.refresh_windows()
            self.touch()

    # --- the view sent to the board (see project.yaml for the format)

    def view(self) -> str:
        with self.lock:
            def row(*fields: str) -> str:
                return "\t".join(f.replace("\t", " ").replace("\n", " ") for f in fields)

            if self.locked:   # no counts, titles, button light or knob mode
                return row("M", "", "0", "", "", "", "0")

            sessions = self.ordered_sessions()
            # Left button light: pulse while a session needs input, steady for DONE cards.
            led = ("2" if any(x.kind == "input" for x in self.notes) else "1") if self.notes else "0"
            accent = "1" if self.browse else "0"   # knob ring: orange = sessions, purple = workspaces

            if self.notes and not self.browse:
                n = self.notes[0]
                s = self.sessions.get(n.key)
                pager = f"1/{len(self.notes)}" if len(self.notes) > 1 else ""
                head = row("N", f"{len(self.notes)} waiting", led, "OPEN", "DISMISS", pager, accent)
                card = row(n.kind, s.name() if s else "Claude session",
                           short_path(s.cwd) if s else "", ago(n.time),
                           summary(n.message))
                return head + "\n" + card

            if not sessions:
                return (row("E", "", led, "", "", "", accent)
                        + "\n" + "No Claude Code sessions")

            keys = [s.key for s in sessions]
            if self.selected not in keys:
                self.selected = keys[0]
            sel = keys.index(self.selected)
            # Keep the scroll position; move it only when the highlight leaves the
            # visible rows (scrolling up moves the marker up first, like any list).
            first = self.list_first
            if sel < first:
                first = sel
            elif sel >= first + LIST_ROWS:
                first = sel - LIST_ROWS + 1
            first = min(max(0, first), max(0, len(sessions) - LIST_ROWS))
            self.list_first = first
            working = sum(s.state == "working" for s in sessions)
            right = f"{working} working" if working else f"{len(sessions)} sessions"
            center = f"{sel + 1}/{len(sessions)}" if len(sessions) > LIST_ROWS else ""
            lines = [row("L", right, led, "OPEN", "NEXT", center, accent)]
            for s in sessions[first:first + LIST_ROWS]:
                meta = {"working": "working", "input": "needs input"}.get(s.state, ago(s.changed))
                if meta == "now":
                    meta = "idle"
                lines.append(row(s.state, s.name(), meta, "1" if s.key == self.selected else "0"))
            return "\n".join(lines)


# ----------------------------------------------------------------- threads

def hook_listener(deck: Deck) -> None:
    try:
        os.unlink(DECK_SOCKET)
    except FileNotFoundError:
        pass
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind(DECK_SOCKET)
    os.chmod(DECK_SOCKET, 0o600)
    while True:
        data = sock.recv(65536)
        try:
            deck.on_hook(json.loads(data))
        except Exception as exc:
            print(f"bad hook message: {exc}", file=sys.stderr, flush=True)


def hypr_listener(deck: Deck) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(os.path.join(HYPR, ".socket2.sock"))
        buf = b""
        while data := s.recv(4096):
            buf += data
            *lines, buf = buf.split(b"\n")
            for line in lines:
                event, _, args = line.decode(errors="replace").partition(">>")
                if event == "activewindowv2" and args:
                    deck.on_focus(args)


def ticker(deck: Deck) -> None:
    while True:
        time.sleep(REFRESH)
        deck.tick()


def lock_watcher(deck: Deck) -> None:
    # Hyprland sends no event for this, so poll (one query takes well under 1 ms).
    while True:
        time.sleep(LOCK_POLL)
        deck.set_locked(hypr_locked())


def renderer(deck: Deck, board: Board) -> None:
    """The only thread that sends to the board: one view at a time, only on change."""
    while True:
        deck.dirty.wait()
        deck.dirty.clear()
        view = deck.view()
        if view == deck.last_sent:
            continue
        try:
            board.call("cc_view", view, timeout=3.0)
            deck.last_sent = view
        except Exception as exc:
            print(f"screen update failed: {exc}", file=sys.stderr, flush=True)
            time.sleep(1)
            deck.touch()


# ----------------------------------------------------------------- main

def main() -> None:
    deck = Deck()
    for target in (hook_listener, hypr_listener, ticker, lock_watcher):
        threading.Thread(target=target, args=(deck,), daemon=True).start()

    while True:
        try:
            board = Board.connect()
        except NoBoardFoundError:
            print("waiting for the board on USB...", file=sys.stderr, flush=True)
            time.sleep(2)
            continue
        print(f"connected; Hyprland at {HYPR}; hooks on {DECK_SOCKET}", flush=True)
        threading.Thread(target=renderer, args=(deck, board), daemon=True).start()
        deck.last_sent = None
        deck.touch()

        pressed_at = 0.0
        try:
            for event in board.events(keys=["knob_step", "knob_btn", "btn_open", "btn_next", "screen_mode"]):
                if deck.locked and event.key != "screen_mode":
                    continue                         # the controls do nothing while locked
                if event.key == "knob_step":
                    # The encoder counts up counter-clockwise; flip so clockwise = next.
                    steps = -int(event.value)
                    if not steps:
                        continue
                    if deck.browse:
                        deck.move_selection(-steps)  # clockwise = up the list
                    else:
                        hypr_dispatch(f'hl.dsp.focus({{ workspace = "e{steps:+d}" }})')
                elif event.key == "knob_btn":
                    deck.toggle_browse()
                elif event.key == "btn_open" and int(event.value) == 1:
                    deck.press_open()
                elif event.key == "btn_next":
                    if int(event.value) == 1:
                        pressed_at = time.monotonic()
                    else:
                        deck.press_next(long=time.monotonic() - pressed_at >= LONG_PRESS)
                elif event.key == "screen_mode":
                    # The board rebooted: send the view again.
                    print(f"board started; big screen in {event.value} mode", flush=True)
                    deck.last_sent = None
                    deck.dirty.set()
        except KeyboardInterrupt:
            board.close()
            return


if __name__ == "__main__":
    main()
