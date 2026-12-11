# AutoGamingAgent

AutoGamingAgent is a system designed to let a 2D action platformer game be played autonomously without human intervention by analyzing the game screen and controlling both the keyboard and mouse simultaneously.

This project is an autonomous game-agent system created through collaboration between human creative ideas and frontier AI models. It is designed to interpret the game state, plan actions, and execute them continuously in real time.

---

## 📁 Project Structure

```text
AutoGamingAgent/
├── README.md              # Main project documentation
├── README-ko.md           # Korean version of the project documentation
├── LICENSE                # MIT license
├── PLAN.md                # Development specification and architecture plan (but TODO is managed with Issue)
├── debug_extension.py     # Optional debug extension
├── game_agent_autonomous.py # Main autonomous agent execution code
├── requirements.txt       # Python dependency list
├── .env.example           # Environment variable template
└── .gitignore             # Git ignore rules
```

---

## ⚙️ Key Features

- Keyboard and mouse combined control: Performs not only movement and jumping but also precise aiming, clicking, and hold interactions through coordinated keyboard and mouse operations.
- Structured planning with function calling: Instead of reacting frame-by-frame, the agent first creates a short-term macro plan using tools such as `create_plan` and `update_plan` to decide the next 1–3 seconds of behavior.
- Precise client-coordinate matching: Uses `win32gui` to compute the absolute client coordinates of the game window even in multi-monitor and Windows DPI scaling environments.
- Autonomous recovery and circuit breaker: Detects deaths or deadlocks lasting longer than `CIRCUIT_BREAKER_TIMEOUT` seconds (5 by default), recognizes the failure state, and switches to a fallback plan.
- Token-efficient layered memory: Keeps a short-term frame stream and a global gameplay rules memory (`game_memory`) separate to reduce API cost and manage long-running sessions more efficiently.

---

## 🚀 Getting Started

### 1. Requirements and installation

Use Python 3.8 or later and install the required dependencies from `requirements.txt`:

```bash
pip install -r requirements.txt
```

### 2. Environment configuration (`.env`)

Copy `.env.example` to `.env` and fill in the information for the API gateway you are using, such as OmniRoute or any OpenAI-compatible endpoint, plus the title of your game window. The script loads `.env` automatically, so nothing in `game_agent_autonomous.py` needs editing.

```env
# API gateway
OPENAI_API_KEY=your-api-key-here
OPENAI_BASE_URL=http://localhost:20128/v1
AI_MODEL_NAME=gpt-4o

# Substring of the target game window title
TARGET_WINDOW_TITLE=TargetGameWindow
```

The following variables are optional. Leave them out to use the defaults shown, and set them only when you want to tune behavior:

| Variable | Default | Description |
| --- | --- | --- |
| `MAX_COMPLETION_TOKENS` | `600` | Output token budget per turn (plan text + tool-call JSON). Raise it if plans get truncated, lower it to cut API cost. |
| `CIRCUIT_BREAKER_TIMEOUT` | `5.0` | Seconds of screen stasis before the circuit breaker forces a fresh plan (deadlock recovery). |
| `SCREEN_DIFF_THRESHOLD` | `6.0` | Mean pixel delta between frames (0–255) below which the screen is treated as static/stuck. Lower it for games with slow, subtle motion. |

All four target/tuning variables are read once at startup, so restart the agent after changing them.

### 3. Run the agent

1. Launch the target game in windowed mode and place it on one side of the monitor.
2. Run the script from the terminal:

```bash
python game_agent_autonomous.py
```

If no visible window title contains `TARGET_WINDOW_TITLE`, the agent stays in a waiting state and prints the title it is looking for; adjust the value in `.env` and restart.

---

## 🧠 How it works

The agent continuously monitors the game window, extracts visual context, evaluates the current state, and decides the next action using structured planning. It can navigate the environment, react to hazards, and recover from failed states without needing manual input.

The system is built around a loop of:

- screen capture
- state analysis
- plan creation/update
- direct control execution
- error detection and recovery

---

## 📄 License

This project is licensed under the MIT License. See the `LICENSE` file for details.
