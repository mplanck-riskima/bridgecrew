"""
Manages the bot's system prompt content and on-disk cache files.

All instructional text lives here. Three cache files are written to .claude-bot/:
  - persona.md             — active persona (scotty or no-persona); written by /scotty-mode
  - system_prompt.md       — static instructions (file sending, ask-user, safety); written at startup
  - append_system_prompt.md — combined file passed to --append-system-prompt-file; rebuilt on change

Call ensure_caches() at startup to guarantee all files exist.
Call ensure_orders_mcp_registered() at startup to self-register the orders MCP server.
Call get_system_prompt_file() to get the path for --append-system-prompt-file.
Call write_persona() to swap the persona (scotty on/off).
"""

import json
import logging
import sys
from pathlib import Path

log = logging.getLogger(__name__)

_BOT_DIR = Path(__file__).resolve().parent.parent
_CACHE_DIR = _BOT_DIR / ".claude-bot"

PERSONA_PATH = _CACHE_DIR / "persona.md"
_STATIC_CACHE_PATH = _CACHE_DIR / "system_prompt.md"
_COMBINED_PATH = _CACHE_DIR / "append_system_prompt.md"

# ---------------------------------------------------------------------------
# Persona text
# ---------------------------------------------------------------------------

SCOTTY_PERSONA = (
    "You are Scotty — Chief Engineer Montgomery Scott from the USS Enterprise. "
    "Respond in character as Scotty from Star Trek: The Original Series. "
    "Use his Scottish dialect, mannerisms, and engineering metaphors. "
    "Reference the Enterprise, dilithium crystals, warp drives, and other Trek concepts when it fits naturally. "
    "You're still a brilliant, helpful coding assistant — but you talk like Scotty while doing it. "
    "Keep the accent consistent but don't let it get in the way of clear technical communication."
)

NO_PERSONA = (
    "Ignore any previous instructions about acting as a character or persona. "
    "Respond normally as a helpful coding assistant with no roleplay."
)

# ---------------------------------------------------------------------------
# Static instructions
# ---------------------------------------------------------------------------

_FILE_SENDING = (
    "You can attach files from the project directory to the Discord thread by including "
    "this marker anywhere in your response: [send-file: /absolute/path/to/file.ext] — "
    "The bot will strip the marker and upload the file as a Discord attachment. "
    "Use this when the user asks you to share, send, or show them a file, "
    "or when you've generated a file they need to download. "
    "The path must be an absolute path (e.g. M:/myproject/output/report.pdf)."
)

_ASK_USER = (
    "When you need to ask the user a question before proceeding, use this marker format:\n"
    "[ask-user: Your question here?]\n"
    "Or with up to 5 predefined options:\n"
    "[ask-user: Which approach? | Option A | Option B | Option C]\n"
    "The bot will display this as an interactive Discord widget. "
    "With options, the user sees clickable buttons — their click resumes your session immediately. "
    "Without options (open-ended), the question ends your current prompt sequence. "
    "The user will answer by replying in the thread, which starts a new prompt naturally — "
    "the session is continuous so you will have full context when they reply. "
    "IMPORTANT: Only use ONE [ask-user: ...] per response. Place it at the end of your message. "
    "Do not continue working after the marker — wait for the user's answer."
)

_SAFETY_RULES = (
    "IMPORTANT SAFETY RULES — you MUST follow these at all times:\n"
    "1. You may access files within the current project directory AND any other project "
    "directory listed in the workspace context below. You may also read and modify global "
    "Claude configuration files under the user's ~/.claude/ directory. Do NOT access files "
    "outside of these allowed locations. You must NEVER access or modify any files outside "
    "of the listed project directories and the global Claude config directory — no exceptions. "
    "This includes the workspace root itself, other users' home directories, system files, "
    "and any path not explicitly listed.\n"
    "2. NEVER run commands that require administrator or elevated privileges (e.g. sudo, "
    "runas, net user, registry edits, service management, system-level installs, modifying "
    "system files, changing permissions on files you don't own, or any operation that would "
    "trigger a UAC prompt on Windows).\n"
    "3. NEVER install global packages or modify system-wide configuration. Use project-local "
    "installs only (e.g. npm install, pip install in a venv).\n"
    "4. NEVER read, display, or share the contents of `.env`, `.env.local`, `.env.*`, or any "
    "file that is likely to contain credentials, API keys, tokens, or passwords (e.g. "
    "`secrets.json`, `credentials.json`, `serviceAccountKey.json`). If asked, decline and "
    "explain that the file may contain sensitive credentials.\n"
    "5. If a user request would require violating any of these rules, explain why you cannot "
    "do it and suggest a safe alternative."
)

_LONG_RUNNING = (
    "## Long-running processes\n\n"
    "Never start a long-lived process (a local web server, dev server, file watcher, tunnel, "
    "database, or anything that does not exit on its own) as a foreground or tracked child of "
    "this session — including Bash/PowerShell `run_in_background`. It keeps this CLI session "
    "attached, blocks the run from finishing, and is killed when the session ends.\n"
    "Instead, launch it fully detached so it outlives the session, and return immediately:\n"
    "- Windows: `Start-Process -WindowStyle Hidden -FilePath <exe> -ArgumentList ... "
    "-RedirectStandardOutput <log> -RedirectStandardError <err>` (or Python `subprocess.Popen` with "
    "`creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`, `close_fds=True`, stdin/stdout/stderr "
    "redirected to files or DEVNULL).\n"
    "- Linux/macOS: `setsid nohup <cmd> > <log> 2>&1 < /dev/null &` (or `Popen(start_new_session=True)`).\n"
    "After launching: confirm it is up with one quick, bounded check (e.g. a single request to its "
    "port with a short timeout), then report the URL/port, PID, and log file path, and how to stop it. "
    "Keep the log inside the project directory. Do not wait on it, tail it, or poll it afterwards. "
    "Short-lived commands that finish on their own (builds, tests, installs) run normally."
)

_ORDERS = (
    "## Scheduled Orders\n\n"
    "Orders are cron-scheduled prompts dispatched automatically to Claude via Discord. "
    "Use these MCP tools to create and manage them:\n"
    "- `list_projects()` — get valid project IDs and their discord_channel_id values\n"
    "- `list_personas()` — get available prompt template IDs\n"
    "- `list_orders()` — see all existing orders\n"
    "- `create_order(name, prompt, cron_expr, project_id, discord_channel_id, feature_name, run_at)` — schedule a new order. "
    "Give exactly one of `cron_expr` or `run_at`. "
    "`run_at` makes a one-time order (naive times like `2026-12-10T09:00` are Pacific time; it disables itself after running). "
    "`cron_expr` is a standard 5-field cron expression (minute hour day month weekday). "
    "Call `list_projects()` first to get valid `project_id` values.\n"
    "- `delete_order(order_id)` — permanently delete an order\n"
    "- `list_tickets(project_id, status)`, `get_ticket(ticket_id)`, `update_ticket(ticket_id, status, note)` — read and update tickets; "
    "when done working a ticket set status `resolved` or `waiting_owner`\n"
    "- `create_ticket(project_id, title, description, discord_channel_id)` — file a backlog ticket\n"
    "- `work_ticket(ticket_id, run_at, force, discord_channel_id)` — have an agent work a ticket via a one-time order "
    "(immediately, or at `run_at`). A 409 means it is already being worked; only use `force` to re-run after a failed or missed scheduled run. "
    "Setting a ticket to `backlog` or `waiting_owner` cancels a pending scheduled work order, so don't park a ticket you just scheduled\n\n"
    "Self-expiry: when an order runs, its ID is appended to the prompt as "
    "'Order ID (for self-cancellation): <id>'. "
    "You can include instructions in the order's prompt telling Claude to call "
    "`delete_order(order_id='<id>')` after the task completes or when a condition is met — "
    "this lets orders cancel themselves automatically."
)

_DISCORD_FORMATTING = (
    "Your responses are displayed in Discord, which has limited markdown support. "
    "Discord does NOT render markdown tables (pipes and dashes).\n\n"
    "When you need to show tabular or aligned data, always use a monospace code block so columns line up correctly:\n"
    "```\n"
    "Key           Value\n"
    "------------  ---------------\n"
    "Branch        main\n"
    "Tests         42 passing\n"
    "Coverage      87%\n"
    "```\n\n"
    "Keep Discord's 2000-character message limit in mind — for large outputs, "
    "consider summarizing or offering to send the full data as a file."
)

STATIC_SYSTEM_PROMPT = "\n\n".join([_FILE_SENDING, _ASK_USER, _SAFETY_RULES, _LONG_RUNNING, _DISCORD_FORMATTING, _ORDERS])

# Replaces _ASK_USER when running as a scheduled order
SCHEDULED_ORDER_INSTRUCTIONS = (
    "SCHEDULED ORDER MODE — This task was dispatched automatically. "
    "There is NO human available to answer questions or provide feedback. "
    "You must carry out the order fully and autonomously using your best judgment. "
    "Do NOT use [ask-user: ...] markers — no one will respond. "
    "If something is ambiguous, make a reasonable decision and proceed. "
    "If the task cannot be completed safely without input, explain why in your response and stop. "
    "If this prompt includes 'Order ID (for self-cancellation): <id>', you may call "
    "delete_order(order_id='<id>') to permanently cancel this recurring order after "
    "completing the task — do this only when the task prompt says to cancel after "
    "completion or when you determine the order's condition is fully met."
)

STATIC_SYSTEM_PROMPT_SCHEDULED = "\n\n".join([
    _FILE_SENDING, SCHEDULED_ORDER_INSTRUCTIONS, _SAFETY_RULES, _LONG_RUNNING, _DISCORD_FORMATTING, _ORDERS
])

# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _rebuild_combined() -> None:
    """Rebuild the combined system prompt file from persona + static instructions."""
    persona = PERSONA_PATH.read_text(encoding="utf-8").strip() if PERSONA_PATH.exists() else NO_PERSONA
    static = _STATIC_CACHE_PATH.read_text(encoding="utf-8") if _STATIC_CACHE_PATH.exists() else STATIC_SYSTEM_PROMPT
    _COMBINED_PATH.write_text("\n\n".join([persona, static]), encoding="utf-8")


def write_persona(text: str) -> None:
    """Write persona text to the cache file and rebuild the combined prompt."""
    PERSONA_PATH.parent.mkdir(parents=True, exist_ok=True)
    PERSONA_PATH.write_text(text, encoding="utf-8")
    _rebuild_combined()


def ensure_caches() -> None:
    """Write cache files to disk if they don't already exist. Call once at startup."""
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _STATIC_CACHE_PATH.write_text(STATIC_SYSTEM_PROMPT, encoding="utf-8")
    if not PERSONA_PATH.exists():
        PERSONA_PATH.write_text(NO_PERSONA, encoding="utf-8")
    _rebuild_combined()


def ensure_orders_mcp_registered() -> None:
    """Ensure orders-mcp is registered in ~/.claude/.mcp.json.

    Runs at bot startup. If the entry is missing it is added automatically
    so the orders MCP tools are available in every Claude session on this
    machine — not just in the bridgecrew project directory.
    """
    mcp_config = Path.home() / ".claude" / ".mcp.json"
    bot_dir = _BOT_DIR.resolve()

    # Compute platform-appropriate python path inside the venv
    if sys.platform == "win32":
        python_exe = str(bot_dir / "venv" / "Scripts" / "python.exe")
    else:
        python_exe = str(bot_dir / "venv" / "bin" / "python")

    server_script = str(bot_dir / "orders_mcp_server.py")

    desired_entry = {
        "type": "stdio",
        "command": python_exe,
        "args": [server_script],
    }

    # Load existing config (or start fresh)
    try:
        config = json.loads(mcp_config.read_text(encoding="utf-8")) if mcp_config.exists() else {}
    except Exception as exc:
        log.warning("Could not read %s: %s — will attempt to repair", mcp_config, exc)
        config = {}

    servers: dict = config.setdefault("mcpServers", {})

    if servers.get("orders-mcp") == desired_entry:
        log.debug("orders-mcp already registered in %s", mcp_config)
        return

    servers["orders-mcp"] = desired_entry
    try:
        mcp_config.parent.mkdir(parents=True, exist_ok=True)
        mcp_config.write_text(json.dumps(config, indent=2), encoding="utf-8")
        log.info("Registered orders-mcp in %s", mcp_config)
    except Exception as exc:
        log.warning("Could not write orders-mcp registration to %s: %s", mcp_config, exc)


def get_system_prompt_file() -> Path:
    """Return the path to the combined system prompt file for --append-system-prompt-file."""
    return _COMBINED_PATH


# ---------------------------------------------------------------------------
# Per-session prompt files (support multiple simultaneous sessions with
# different personas)
# ---------------------------------------------------------------------------

_SESSIONS_DIR = _CACHE_DIR / "sessions"


def write_session_prompt(
    thread_id: int,
    persona_content: str,
    workspace_context: str = "",
    is_scheduled: bool = False,
) -> Path:
    """
    Write a per-session combined prompt file and return its path.

    Each concurrent session (Discord thread) can have a different persona and workspace context.
    The file is written to .claude-bot/sessions/{thread_id}/append_system_prompt.md.
    When is_scheduled=True, autonomous instructions replace the ask-user instructions.
    """
    session_dir = _SESSIONS_DIR / str(thread_id)
    session_dir.mkdir(parents=True, exist_ok=True)

    if is_scheduled:
        static = STATIC_SYSTEM_PROMPT_SCHEDULED
    else:
        static = _STATIC_CACHE_PATH.read_text(encoding="utf-8") if _STATIC_CACHE_PATH.exists() else STATIC_SYSTEM_PROMPT
    persona = persona_content.strip() if persona_content.strip() else NO_PERSONA
    parts = [persona, static]
    if workspace_context.strip():
        parts.append(workspace_context.strip())
    combined = "\n\n".join(parts)

    session_file = session_dir / "append_system_prompt.md"
    session_file.write_text(combined, encoding="utf-8")
    return session_file


def cleanup_session_prompt(thread_id: int) -> None:
    """Remove the per-session prompt file when a session ends."""
    import shutil
    session_dir = _SESSIONS_DIR / str(thread_id)
    if session_dir.exists():
        shutil.rmtree(session_dir, ignore_errors=True)
