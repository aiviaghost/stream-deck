# Stream deck

**A desk controller for Claude Code, built from snap-together Atech modules.**

<p align="center">
  <img src="docs/deck-session-list.jpg" alt="The Big Screen listing Claude Code sessions, one marked working, with the highlight on the third" width="45%">
  &nbsp;
  <img src="docs/deck-done-card.jpg" alt="A DONE card for a finished Claude Code session on the Big Screen, the CO2 screen below it, the knob and two buttons" width="45%">
</p>
<p align="center"><em>Left: the session list. Right: a session just finished (DONE card, 1 of 2 waiting).
Below the Big Screen: the air-quality screen, the two buttons, and the knob.</em></p>

## The idea

When you run many Claude Code sessions in parallel, most of your time goes into
checking which one has finished, which one is stuck on a permission prompt, and which
window it lives in. This deck moves that onto your desk:

- a screen that **tells you when a session is done or needs you**, with the start of
  Claude's reply;
- **one button press to jump** to that session's terminal window;
- a **knob** for switching workspaces, or for scrolling through every running session;
- and, because long sessions happen in closed rooms, a small screen showing the room's
  **CO2, temperature and humidity**.

It is an [Atech](https://atech.dev) 10-port board with six modules, a small firmware
file (`project.yaml`), and a Python script on the laptop (`deck.py`). Claude Code
reports what each session is doing through its hooks.

## What it does

**Claude Code panel (Big Screen).** In Claude's orange-on-black style:

- **Cards** appear when a session finishes (**DONE**) or is blocked on you
  (**NEEDS INPUT**, e.g. a permission prompt). Each card shows the session title, its
  folder, and the start of Claude's last message. Cards clear themselves when you go
  to that session, give it a new prompt or answer its prompt. You get no card for the
  window you are already looking at.
- With no cards waiting, the screen shows a **list of all running sessions**. An orange
  spark marks one that is working, an orange dot one that needs input, and a grey ring
  one that is idle, with how long.

- While your screen is **locked** (hyprlock, swaylock or any other lock screen that
  uses Wayland's session-lock protocol), the panel shows no session data, only the Claude
  mascot, which now and then blinks, waves, hops, strolls or dances. The knob and
  buttons do nothing. Cards that arrive in the meantime are there when you unlock.

**Controls**

| Control | What it does |
|---|---|
| **Knob, turn** | Next / previous Hyprland workspace. In sessions mode: scroll the session list. |
| **Knob, press** | Switch between workspaces mode (**purple** ring) and sessions mode (**orange** ring). |
| **Left button** | **OPEN**: jump to that session's terminal window. Steady orange light when a session is done, pulsing orange while one needs input. |
| **Right button** | **DISMISS** the card (hold 0.7 s to dismiss all), or **NEXT** in the session list. |

**Air-quality screen (small screen).** CO2 in ppm with a status (GOOD < 800,
FAIR < 1200, POOR < 1500, BAD) and a gauge, plus temperature and humidity. It runs
entirely on the board, so it works without the laptop.

## What you need

The board and modules are available at **[atech.dev](https://atech.dev)**:

| Qty | Part | Port(s) | Used for |
|---|---|---|---|
| 1 | Atech **10-Port Board** | | ESP32-S3 motherboard; port 10 is its USB-C jack |
| 1 | **Big Screen** (2.0", 320x240, ST7789) | 7 + 8 (back) | Claude Code panel |
| 1 | **Screen** (160x80, ST7735) | 4 + 5 (front) | Air-quality screen |
| 1 | **Rotary Encoder Knob** (with LED ring) | 1 + 2 (front) | Workspaces / sessions |
| 2 | **Button V2.0** (with RGB light) | 3 and 6 (front) | OPEN (left), DISMISS / NEXT (right) |
| 1 | **Air Quality Sensor** (SCD40 CO2) | 9 (back, next to USB-C) | CO2, temperature, humidity |

Ports 1–6 are on the front face of the board and 7–9 on the back. Two-port modules
always use two neighbouring ports on the same face.

You also need:

- a USB-C **data** cable (a charge-only cable will not work);
- Linux with **[Hyprland](https://hypr.land) 0.57 or newer**, which uses the Lua config;
- **Claude Code**, running in a terminal where each window is its own process ([kitty](https://sw.kovidgoyal.net/kitty/)'s
  default works);
- [uv](https://docs.astral.sh/uv/), and `python3` for the hook.

## Setup

1. **Install the Atech CLI**, which builds and flashes the firmware:
   ```bash
   uv tool install atech
   ```
2. **Put the modules in the ports above** and connect the board with the USB-C cable.
   `atech ports` should list it. On Linux, if you get a "no permission" error, run
   `sudo usermod -aG dialout $USER`, then log out and back in.
3. **Flash the firmware:**
   ```bash
   git clone https://github.com/aiviaghost/stream-deck.git
   cd stream-deck
   atech upload .     # builds project.yaml and flashes it (the first build downloads the compiler)
   atech check        # reboots the board and lists the modules
   ```
   The Big Screen should now say *"Waiting for deck.py on the laptop"*, and the small
   screen should show the air quality.
4. **Connect Claude Code.** Add these hooks to `~/.claude/settings.json` (merge them
   into any `"hooks"` you already have), with the path to your clone:
   ```json
   "hooks": {
     "SessionStart":     [{ "hooks": [{ "type": "command", "command": "python3 -S /path/to/stream-deck/claude_hook.py", "timeout": 5 }] }],
     "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "python3 -S /path/to/stream-deck/claude_hook.py", "timeout": 5 }] }],
     "PostToolUse":      [{ "matcher": "*", "hooks": [{ "type": "command", "command": "python3 -S /path/to/stream-deck/claude_hook.py", "timeout": 5 }] }],
     "Notification":     [{ "hooks": [{ "type": "command", "command": "python3 -S /path/to/stream-deck/claude_hook.py", "timeout": 5 }] }],
     "Stop":             [{ "hooks": [{ "type": "command", "command": "python3 -S /path/to/stream-deck/claude_hook.py", "timeout": 5 }] }],
     "SessionEnd":       [{ "hooks": [{ "type": "command", "command": "python3 -S /path/to/stream-deck/claude_hook.py", "timeout": 5 }] }]
   }
   ```
   The hook takes about 20 ms, never blocks or interrupts a session, and does nothing
   when `deck.py` is not running. You can review or turn the hooks off with `/hooks`
   in Claude Code.
5. **Run the laptop side** from your Hyprland session:
   ```bash
   ./deck.py
   ```
   Sessions that are already running show up straight away. To start it at login, run
   it from your Hyprland autostart.

Only one program can use the board's USB serial port at a time, so stop `deck.py`
before `atech upload`, `atech check` or `atech monitor`.

## Files

| File | What it is |
|---|---|
| `project.yaml` | The firmware: which module is in which port, plus the drawing code for both screens. `atech upload .` builds and flashes it. |
| `deck.py` | The laptop side: session state, knob and buttons, Hyprland, and what the Big Screen shows. |
| `claude_hook.py` | The Claude Code hook that tells `deck.py` what each session is doing. |
| [`docs/TECHNICAL.md`](docs/TECHNICAL.md) | How it works inside: the board ↔ laptop protocol, the screen layouts, hardware notes and troubleshooting. |

Colours, thresholds and timings are named constants at the top of the relevant
section of `project.yaml` and `deck.py`. Changes to `deck.py` take effect when you
restart it; changes to `project.yaml` need `atech upload .`.
