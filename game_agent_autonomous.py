"""
Autonomous 2D Action Platformer Agent
-------------------------------------
Architecture:
- Utilizes an OpenAI-compatible API (OmniRoute gateway) with multi-modal vision inputs.
- Employs Function Calling for structured planning and execution (Keyboard + Mouse).
- Integrates win32gui client-area coordinate mapping to eliminate multi-monitor DPI offset errors.
- Implements a visual-stasis Circuit Breaker pattern for deadlock/stuck recovery without human intervention.
- Feeds bounded single-turn tool execution results back to the model without conversation history bloat.
- Supports dynamic language settings for internal reasoning and prompt direction.
"""

import os
import io
import time
import base64
import json
import mss
from PIL import Image, ImageChops, ImageStat
import pynput
from openai import OpenAI
from dotenv import load_dotenv
import win32gui
import win32api
import win32con
import ctypes

# Load .env before any configuration constant reads the environment.
load_dotenv()

# ==========================================
# [Configuration & Global Parameters Section]
# ==========================================
TARGET_WINDOW_TITLE = os.getenv("TARGET_WINDOW_TITLE", "TargetGameWindow")  # Target game window title substring (override via .env)
DEFAULT_AGENT_LANGUAGE = "en"            # Default language context for reasoning and system prompts ('en', 'ko')
MAX_SHORT_TERM_FRAMES = 2                # Number of recent frames to retain for short-term memory stream
MAX_COMPLETION_TOKENS = int(os.getenv("MAX_COMPLETION_TOKENS", "600"))  # Output budget per turn (plans + tool-call JSON)
MAX_TOOL_FEEDBACK_ITEMS = 6              # Max number of recent tool results retained for next-turn feedback
MAX_TOOL_RESULT_CHARS = 160              # Truncation limit per tool result string to keep token usage flat
CIRCUIT_BREAKER_TIMEOUT = float(os.getenv("CIRCUIT_BREAKER_TIMEOUT", "5.0"))  # Screen stasis threshold (seconds) to trigger deadlock recovery
SCREEN_DIFF_THRESHOLD = float(os.getenv("SCREEN_DIFF_THRESHOLD", "6.0"))      # Mean pixel delta (0-255) below which screen is considered static/stuck
STASIS_PROGRESS_STREAK = 1               # Consecutive moving frames required before the stasis timer is reset
MAX_RESET_WINDOW = 4                     # Cap on the recovery backoff multiplier (x CIRCUIT_BREAKER_TIMEOUT)
REPEAT_ACTION_LIMIT = 6                  # Identical consecutive turns on a static screen that mean "looping"
STASIS_THUMBNAIL_SIZE = (64, 36)         # Low-res grayscale thumbnail size for fast visual stasis comparison
SCREEN_THUMBNAIL_SIZE = (800, 450)       # Downscaled resolution for vision API token optimization
JPEG_QUALITY = 80                        # Compression quality for captured screenshot JPEGs (0-100)
TICK_INTERVAL = 0.05                     # Main loop tick delay to prevent excessive CPU consumption

# Force Per-Monitor V2 DPI awareness to prevent coordinate scaling mismatches on Windows High-DPI displays.
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

# Initialize OpenAI-compatible client routed through OmniRoute gateway.
client = OpenAI(
    api_key=os.getenv("OPENAI_API_KEY", "omniroute-local"),
    base_url=os.getenv("OPENAI_BASE_URL", "http://localhost:20128/v1")
)
MODEL_NAME = os.getenv("AI_MODEL_NAME", "gpt-4o")

# Initialize hardware controllers for low-level OS input synthesis.
keyboard_ctrl = pynput.keyboard.Controller()
mouse_ctrl = pynput.mouse.Controller()

# Global state management variables.
cached_hwnd = None
last_capture_meta = {
    "client_width": SCREEN_THUMBNAIL_SIZE[0],
    "client_height": SCREEN_THUMBNAIL_SIZE[1],
    "image_width": SCREEN_THUMBNAIL_SIZE[0],
    "image_height": SCREEN_THUMBNAIL_SIZE[1]
}
game_memory = "- Controls: WASD/Arrows (Move), Space (Jump), Mouse (Aim & Click)\n- Rules: Not learned yet"
current_plan = {"goal": "Initialize", "steps": []}
last_progress_time = time.time()
stuck_detection_count = 0
held_keys = set()          # Keys currently pressed down, so recovery can always release them
held_mouse_buttons = set() # Mouse buttons currently held down, so recovery/exit can release them
capture_failures = 0       # Consecutive failed captures (missing window), used for rate-limited logging


def release_all_keys():
    """Release every key this agent is still holding, so recovery never fights its own input."""
    for target_key in list(held_keys):
        try:
            keyboard_ctrl.release(target_key)
        except Exception:
            pass
        held_keys.discard(target_key)


def release_all_mouse_buttons():
    """Release every mouse button this agent is still holding."""
    for btn in list(held_mouse_buttons):
        try:
            mouse_ctrl.release(btn)
        except Exception:
            pass
        held_mouse_buttons.discard(btn)


def release_all_inputs():
    """Release all held keys and mouse buttons cleanly."""
    release_all_keys()
    release_all_mouse_buttons()


def ensure_game_focus():
    """Make sure the game window holds keyboard focus before synthesizing any input."""
    if not cached_hwnd or not win32gui.IsWindow(cached_hwnd):
        return False
    try:
        if win32gui.GetForegroundWindow() == cached_hwnd:
            return True
        win32gui.SetForegroundWindow(cached_hwnd)
        time.sleep(0.05)
        return win32gui.GetForegroundWindow() == cached_hwnd
    except Exception:
        return False

# --- Tool Definitions ---

def create_plan(goal_description: str, action_steps: list):
    """
    Establish a short-term tactical goal and sequence of sub-actions.
    Design Choice: Separates high-level planning from reactive low-level frame executions.
    """
    global current_plan
    current_plan = {
        "goal": goal_description,
        "steps": action_steps
    }
    print(f"\n📋 [New Plan Created] Goal: {goal_description}")
    for idx, step in enumerate(action_steps):
        print(f"   {idx+1}. {step}")
    return f"Plan successfully created with {len(action_steps)} steps."

def update_plan(status: str, reason: str, next_steps: list):
    """
    Force-update the active plan upon encountering obstacles or deadlocks.
    Constraint: Enforces a strict 1-5 word limit on 'reason' to optimize token consumption and focus.
    """
    words = reason.strip().split()
    if len(words) < 1:
        reason = "Stuck"
    elif len(words) > 5:
        reason = " ".join(words[:5])

    global current_plan
    current_plan = {
        "goal": f"Recovered/Updated ({status}): {reason}",
        "steps": next_steps
    }
    print(f"\n🔄 [Plan Updated] Status: {status} | Reason: {reason}")
    for idx, step in enumerate(next_steps):
        print(f"   {idx+1}. {step}")
    return "Plan successfully updated."

def key_action(key: str, action_type: str, hold_duration: float = 0.1):
    """
    Map high-level key commands to OS-level inputs via pynput.
    Quirk: Maps string identifiers to pynput SpecialKey objects where necessary.
    """
    print(f"🎮 [Keyboard] {action_type} -> {key} (duration: {hold_duration}s)")
    try:
        if not ensure_game_focus():
            return "Error: game window is not focused; input was not sent."
        special_keys = {
            "space": pynput.keyboard.Key.space,
            "left": pynput.keyboard.Key.left,
            "right": pynput.keyboard.Key.right,
            "up": pynput.keyboard.Key.up,
            "down": pynput.keyboard.Key.down,
            "enter": pynput.keyboard.Key.enter,
            "esc": pynput.keyboard.Key.esc,
            "shift": pynput.keyboard.Key.shift,
            "ctrl": pynput.keyboard.Key.ctrl,
            "tab": pynput.keyboard.Key.tab,
        }
        normalized = key.lower().strip()
        if normalized in special_keys:
            target_key = special_keys[normalized]
        elif len(normalized) == 1:
            target_key = normalized
        else:
            return f"Error: Unsupported key '{key}'. Use single characters ('a', 'd', 'w', 's', 'r') or valid special keys ({', '.join(special_keys.keys())})."

        if action_type == "press_key":
            hold_duration = max(0.0, min(float(hold_duration), 3.0))
            keyboard_ctrl.press(target_key)
            time.sleep(hold_duration)
            keyboard_ctrl.release(target_key)
        elif action_type == "key_down":
            keyboard_ctrl.press(target_key)
            held_keys.add(target_key)
        elif action_type == "key_up":
            keyboard_ctrl.release(target_key)
            held_keys.discard(target_key)
        else:
            return f"Error: Invalid action_type '{action_type}'. Use 'press_key', 'key_down', or 'key_up'."
        return f"Success: {action_type} {key}"
    except Exception as e:
        return f"Error: {str(e)}"

def mouse_action(action: str, button: str = "left", x: int = None, y: int = None):
    """
    Control mouse aiming and clicks by scaling captured image coordinates back to
    the native client resolution and converting them to absolute screen coordinates.
    """
    print(f"🖱️ [Mouse] Action: {action}, Button: {button}, Image Pos: ({x}, {y})")
    try:
        if (x is None) != (y is None):
            return "Error: provide both x and y, or neither (neither = current cursor position)."
        if action in ("move",) and x is None:
            return "Error: 'move' requires x and y in captured-image coordinates."
        if button not in ("left", "right"):
            return f"Error: Unsupported button '{button}'. Use 'left' or 'right'."
        if not ensure_game_focus():
            return "Error: game window is not focused; mouse input was not sent."
        if x is not None and y is not None:
            img_w = max(1, last_capture_meta["image_width"])
            img_h = max(1, last_capture_meta["image_height"])
            cli_w = last_capture_meta["client_width"]
            cli_h = last_capture_meta["client_height"]

            # Clamp coordinates within the captured image bounds and scale to native client size
            clamped_x = max(0, min(x, img_w - 1))
            clamped_y = max(0, min(y, img_h - 1))
            client_x = int(round(clamped_x * (cli_w / img_w)))
            client_y = int(round(clamped_y * (cli_h / img_h)))

            if cached_hwnd and win32gui.IsWindow(cached_hwnd):
                screen_x, screen_y = win32gui.ClientToScreen(cached_hwnd, (client_x, client_y))
            else:
                return "Error: game window handle is not available; cannot map coordinates."

            print(f"   └ [Coord Mapped] Client: ({client_x}, {client_y}) -> Screen: ({screen_x}, {screen_y})")
            win32api.SetCursorPos((screen_x, screen_y))
            time.sleep(0.02)  # Brief delay to allow cursor repositioning before click event.

        btn = pynput.mouse.Button.left if button == "left" else pynput.mouse.Button.right

        if action == "move":
            pass
        elif action == "click":
            mouse_ctrl.click(btn, 1)
        elif action == "press":
            mouse_ctrl.press(btn)
            held_mouse_buttons.add(btn)
        elif action == "release":
            mouse_ctrl.release(btn)
            held_mouse_buttons.discard(btn)
        else:
            return f"Error: Invalid mouse action '{action}'. Use 'move', 'click', 'press', or 'release'."
        return f"Success: mouse {action}"
    except Exception as e:
        return f"Error: {str(e)}"

def update_game_memory(rule: str):
    """
    Persist newly discovered rules or environment mechanics into the global memory buffer.
    Design Choice: Avoids context window bloat by maintaining a single mutable summary variable instead of full chat history.
    """
    global game_memory
    game_memory = rule
    print(f"\n📝 [Memory Updated]:\n{game_memory}")
    return "Memory successfully updated."

available_tools = {
    "create_plan": create_plan,
    "update_plan": update_plan,
    "key_action": key_action,
    "mouse_action": mouse_action,
    "update_game_memory": update_game_memory
}


def execute_tool_call(fn_name: str, raw_arguments):
    """Parse and run one tool call, turning every failure into model-readable feedback."""
    if fn_name not in available_tools:
        return f"Error: Unknown tool '{fn_name}'"
    if raw_arguments in (None, ""):
        fn_args = {}
    else:
        try:
            fn_args = json.loads(raw_arguments)
        except (TypeError, json.JSONDecodeError) as e:
            return f"Error: Invalid JSON arguments ({e})"
    if not isinstance(fn_args, dict):
        return "Error: arguments must be a JSON object"
    try:
        return str(available_tools[fn_name](**fn_args))
    except TypeError as e:
        return f"Error: Bad arguments for {fn_name}: {e}"
    except Exception as e:
        return f"Error: {fn_name} failed: {type(e).__name__}: {e}"

# --- OpenAI Function Calling Tool Schemas ---

tools_definition = [
    {
        "type": "function",
        "function": {
            "name": "create_plan",
            "description": "Analyze the current screen frames and establish a short-term tactical goal with a sequential list of action steps.",
            "parameters": {
                "type": "object",
                "properties": {
                    "goal_description": {"type": "string", "description": "The current short-term objective (e.g., 'Move to the upper platform')"},
                    "action_steps": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Sequential list of sub-actions to perform"
                    }
                },
                "required": ["goal_description", "action_steps"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "update_plan",
            "description": "Discard current plan and update to a recovery plan when dead, blocked, or stuck. The 'reason' field MUST be strictly between 1 to 5 words.",
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "description": "Current status (e.g., 'DEADLOCK', 'STUCK', 'OBSTACLE')"},
                    "reason": {"type": "string", "description": "Reason for modifying the plan. MUST be concise, strictly between 1 to 5 words."},
                    "next_steps": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "New alternative action step list"
                    }
                },
                "required": ["status", "reason", "next_steps"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "key_action",
            "description": "Control keyboard actions such as movement, jumping, and skill triggers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "Key to press (e.g., 'space', 'left', 'right', 'a', 'd', 'w', 's')"},
                    "action_type": {"type": "string", "enum": ["press_key", "key_down", "key_up"]},
                    "hold_duration": {"type": "number", "description": "Duration to hold the key in seconds"}
                },
                "required": ["key", "action_type"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "mouse_action",
            "description": "Control mouse cursor movement, crosshair aiming, clicking, and holding.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["move", "click", "press", "release"]},
                    "button": {"type": "string", "enum": ["left", "right"]},
                    "x": {"type": "integer", "description": "X coordinate within the captured game frame image (0 to image width)"},
                    "y": {"type": "integer", "description": "Y coordinate within the captured game frame image (0 to image height)"}
                },
                "required": ["action"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "update_game_memory",
            "description": "Record newly discovered aiming mechanics, terrain rules, or strategies into the global game memory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "rule": {"type": "string", "description": "Full updated memory content"}
                },
                "required": ["rule"]
            }
        }
    }
]

# --- Win32 Window Tracking & Client Area Capture ---

def find_window_hwnd(window_title: str):
    """
    Enumerate top-level windows to locate the target game handle matching the title substring.
    """
    results = []
    def enum_windows_callback(hwnd, extra):
        if win32gui.IsWindowVisible(hwnd):
            text = win32gui.GetWindowText(hwnd)
            if window_title in text:
                extra.append(hwnd)
    win32gui.EnumWindows(enum_windows_callback, results)
    return results[0] if results else None

def compute_frame_diff(prev_gray: Image.Image, curr_gray: Image.Image) -> float:
    """
    Compute mean absolute pixel difference (0-255) between two downscaled grayscale frames.
    Used to detect screen stasis independently of LLM tool-call frequency.
    """
    if prev_gray is None or curr_gray is None:
        return float("inf")
    if prev_gray.size != curr_gray.size:
        return float("inf")
    diff_img = ImageChops.difference(prev_gray, curr_gray)
    stat = ImageStat.Stat(diff_img)
    return stat.mean[0]

def capture_game_client_area(window_title: str):
    """
    Capture only the client area of the target game window using win32gui and mss.
    Returns a tuple of (base64_jpeg_str, downscaled_grayscale_pil_image) or (None, None).
    """
    global cached_hwnd, last_capture_meta
    try:
        if not cached_hwnd or not win32gui.IsWindow(cached_hwnd):
            cached_hwnd = find_window_hwnd(window_title)
            if not cached_hwnd:
                return None, None

        # Convert window-relative client rect coordinates to absolute screen coordinates.
        client_rect = win32gui.GetClientRect(cached_hwnd)
        left_top = win32gui.ClientToScreen(cached_hwnd, (client_rect[0], client_rect[1]))
        right_bottom = win32gui.ClientToScreen(cached_hwnd, (client_rect[2], client_rect[3]))

        left, top = left_top
        right, bottom = right_bottom
        width = right - left
        height = bottom - top

        if width <= 0 or height <= 0:
            return None, None

        capture_area = {"top": top, "left": left, "width": width, "height": height}

        # Grab screenshot via mss, resize for token optimization, and encode to base64 JPEG.
        with mss.mss() as sct:
            sct_img = sct.grab(capture_area)
            img = Image.frombytes("RGB", sct_img.size, sct_img.bgra, "raw", "BGRX")
            img.thumbnail(SCREEN_THUMBNAIL_SIZE)

            # Record native client dimensions and downscaled image dimensions for accurate mouse mapping
            last_capture_meta = {
                "client_width": width,
                "client_height": height,
                "image_width": img.width,
                "image_height": img.height
            }

            # Build tiny grayscale fingerprint for stasis detection
            stasis_gray = img.convert("L").resize(STASIS_THUMBNAIL_SIZE, Image.Resampling.BILINEAR)
            
            buffer = io.BytesIO()
            img.save(buffer, format="JPEG", quality=JPEG_QUALITY)
            return base64.b64encode(buffer.getvalue()).decode("utf-8"), stasis_gray
    except Exception:
        cached_hwnd = None
        return None, None

# --- Main Autonomous Agent Loop ---

def call_model_with_retry(messages, max_retries: int = 4):
    """Call the chat endpoint, retrying transient failures instead of killing the run."""
    delay = 1.0
    for attempt in range(1, max_retries + 1):
        try:
            return client.chat.completions.create(
                model=MODEL_NAME,
                messages=messages,
                tools=tools_definition,
                tool_choice="auto",
                max_tokens=MAX_COMPLETION_TOKENS
            )
        except Exception as e:
            print(f"⚠️ [API Error] attempt {attempt}/{max_retries}: {type(e).__name__}: {e}")
            if attempt == max_retries:
                return None
            time.sleep(delay)
            delay = min(delay * 2, 15.0)
    return None


def autonomous_agent_loop(window_title: str = TARGET_WINDOW_TITLE, language: str = DEFAULT_AGENT_LANGUAGE):
    """
    Main event loop handling visual observation, LLM reasoning via Tool Calling, and Visual-Stasis Circuit Breaker logic.
    Param window_title: Target game window title string.
    Param language: Sets the language context for internal reasoning and system instructions (e.g., 'en', 'ko').
    """
    global last_progress_time, stuck_detection_count, current_plan, capture_failures
    
    frame_history = []
    max_frames = MAX_SHORT_TERM_FRAMES
    prev_stasis_gray = None
    progress_streak = 0
    last_action_sig = None
    repeat_streak = 0
    recovery_alert = ""
    recent_tool_feedback = []

    print(f"🚀 [Autonomous Agent Started] Target Window: '{window_title}' | Language: {language}")
    
    try:
        while True:
            img_b64, curr_stasis_gray = capture_game_client_area(window_title)
            if not img_b64:
                capture_failures += 1
                if capture_failures == 1 or capture_failures % 20 == 0:
                    print(f"⏳ [Waiting] No capturable window matching '{window_title}' "
                          f"({capture_failures} attempts). Check the window title and that the game is running.")
                # A capture gap is not evidence of gameplay stasis.
                prev_stasis_gray = None
                progress_streak = 0
                last_progress_time = time.time()
                time.sleep(0.5)
                continue
            capture_failures = 0

            # Measure actual visual progress independently of tool_calls frequency.
            current_time = time.time()
            frame_diff = compute_frame_diff(prev_stasis_gray, curr_stasis_gray)
            prev_stasis_gray = curr_stasis_gray

            if frame_diff >= SCREEN_DIFF_THRESHOLD:
                progress_streak += 1
            else:
                progress_streak = 0

            # Only a sustained change counts as progress, so blinking HUD / one-off
            # animations cannot keep resetting the stasis timer.
            if progress_streak >= STASIS_PROGRESS_STREAK:
                last_progress_time = current_time
                recovery_alert = ""

            frame_history.append(img_b64)
            if len(frame_history) > max_frames:
                frame_history.pop(0)

            # Circuit Breaker Pattern: Triggers recovery planning only when screen stasis persists beyond timeout.
            # Two independent signals: (1) the screen has not changed, and (2) the model keeps
            # repeating the same tool calls while the screen is not changing. A game with
            # animated decorations can keep (1) quiet forever, so (2) covers that blind spot.
            stasis_duration = current_time - last_progress_time
            screen_static = frame_diff < SCREEN_DIFF_THRESHOLD
            action_loop = repeat_streak >= REPEAT_ACTION_LIMIT
            if stasis_duration > CIRCUIT_BREAKER_TIMEOUT or (screen_static and action_loop):
                stuck_detection_count += 1
                print(f"⚠️ [Circuit Breaker] Screen stasis detected ({stasis_duration:.1f}s, diff={frame_diff:.2f})! Count: {stuck_detection_count}")
                # Drop every key/button we are still holding first: a stuck input
                # would otherwise cancel the "opposite direction" recovery input.
                release_all_inputs()
                repeat_streak = 0
                update_plan(
                    status="STUCK",
                    reason="Screen stasis detected",
                    next_steps=[
                        "Abort previous blocked movement or aim",
                        "Execute opposite direction, jump, or reset action to break deadlock"
                    ]
                )
                recovery_alert = (
                    f"\n[CRITICAL CIRCUIT BREAKER ALERT #{stuck_detection_count}]\n"
                    f"Screen has remained visually static for {stasis_duration:.1f}s despite recent tool calls. "
                    "Your previous actions are NOT making progress (blocked by wall/obstacle or deadlocked). "
                    "All held keys and mouse buttons were released. "
                    "You MUST call 'update_plan' with a new alternative route or opposite direction/aim immediately."
                )
                # Back off progressively so a truly impassable state is not hammered every 5 seconds.
                backoff = CIRCUIT_BREAKER_TIMEOUT * (1 + min(stuck_detection_count - 1, MAX_RESET_WINDOW))
                last_progress_time = current_time + (backoff - CIRCUIT_BREAKER_TIMEOUT)

            # Format bounded single-turn tool execution feedback for the model
            if recent_tool_feedback:
                feedback_lines = "\n".join(f"- {item}" for item in recent_tool_feedback)
                tool_feedback_section = (
                    "\n[Last Turn Tool Execution Results]\n"
                    f"{feedback_lines}\n"
                    "(If any tool returned an 'Error:', adjust your arguments and retry.)"
                )
            else:
                tool_feedback_section = ""

            # Dynamic language instruction injected into system prompt based on user parameter.
            lang_instruction = f"All reasoning, plan goals, and plan steps must be written in '{language}' language." if language != "en" else "All reasoning must be in English."

            system_prompt = f"""
            You are an autonomous AI agent playing a 2D action platformer game using both keyboard and mouse.
            Analyze the sequence of game screens, check the [Global Memory] and [Current Plan], and execute tools.
            You must use 'create_plan' or 'update_plan' to structure your tactical actions. No human help is available; you must recover from deaths or obstacles by yourself.
            {lang_instruction}
            {recovery_alert}
            {tool_feedback_section}
            
            [Global Game Memory]
            {game_memory}
            
            [Current Plan State]
            Goal: {current_plan.get('goal')}
            Steps: {json.dumps(current_plan.get('steps'))}
            """

            user_content = []
            for b64 in frame_history:
                user_content.append({
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{b64}"}
                })
            user_content.append({"type": "text", "text": "Analyze the gameplay frames. Execute tools to plan and control keyboard/mouse."})

            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content}
            ]

            # Invoke the OmniRoute / OpenAI compatible LLM endpoint.
            response = call_model_with_retry(messages)
            if response is None or not getattr(response, "choices", None):
                print("⚠️ [API] no usable response this turn; continuing.")
                time.sleep(1.0)
                continue

            response_message = response.choices[0].message

            # Clear previous turn's feedback and record only the current turn's tool execution results
            recent_tool_feedback = []

            # Track whether this turn repeats the previous turn's exact action set.
            if response_message.tool_calls:
                action_sig = tuple(
                    (tc.function.name, tc.function.arguments) for tc in response_message.tool_calls
                )
                repeat_streak = repeat_streak + 1 if action_sig == last_action_sig else 0
                last_action_sig = action_sig
            else:
                last_action_sig = None
                repeat_streak = 0

            if response_message.tool_calls:
                for tool_call in response_message.tool_calls:
                    fn_name = tool_call.function.name
                    result = execute_tool_call(fn_name, tool_call.function.arguments)

                    print(f"   └ [Tool Result]: {result}")
                    compact_args = (tool_call.function.arguments or "")
                    if len(compact_args) > 80:
                        compact_args = compact_args[:77] + "..."
                    recent_tool_feedback.append(
                        f"{fn_name}({compact_args}) -> {result[:MAX_TOOL_RESULT_CHARS]}"
                    )
                    if len(recent_tool_feedback) > MAX_TOOL_FEEDBACK_ITEMS:
                        recent_tool_feedback.pop(0)
            else:
                if response_message.content:
                    print(f"\n💬 [AI Reasoning]: {response_message.content}")

            time.sleep(TICK_INTERVAL)

            # NOTE: Loop delay is kept low to ensure responsive frame-by-frame monitoring.

    except KeyboardInterrupt:
        print("\n🛑 Autonomous Agent stopped by user.")
    finally:
        release_all_inputs()

if __name__ == "__main__":
    # Execute the autonomous agent loop with parameters defined at the top.
    autonomous_agent_loop()
