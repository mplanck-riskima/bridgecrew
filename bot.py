import asyncio
import logging
import os
import sys
import time
from pathlib import Path

# On Windows the default console codec (cp1252/charmap) can't encode Unicode
# characters that appear in log messages (e.g. → arrows from Claude output).
if sys.platform == "win32":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from core.claude_runner import ClaudeRunner
from core.system_prompt import ensure_orders_mcp_registered
from core.health_server import start_health_server, stop_health_server
from core.project_manager import ProjectManager
from core.voice_notifier import VoiceNotifier

load_dotenv(override=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("bot")

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
GUILD_ID = os.getenv("DISCORD_GUILD_ID")
CHANNEL_ID = os.getenv("DISCORD_CHANNEL_ID")
WORKSPACE_DIR = os.getenv("WORKSPACE_DIR")

if not DISCORD_TOKEN:
    sys.exit("DISCORD_TOKEN is required in .env")
if not GUILD_ID:
    sys.exit("DISCORD_GUILD_ID is required in .env")
if not CHANNEL_ID:
    sys.exit("DISCORD_CHANNEL_ID is required in .env")
if not WORKSPACE_DIR:
    sys.exit("WORKSPACE_DIR is required in .env")


intents = discord.Intents.default()
intents.message_content = True
intents.guilds = True
intents.members = True


RESTART_EXIT_CODE = 42


class ClaudeBot(commands.Bot):
    def __init__(self) -> None:
        super().__init__(command_prefix="!", intents=intents)
        self.claude_runner = ClaudeRunner()
        self.voice_notifier = VoiceNotifier(self)
        try:
            from core.voice_transcriber import VoiceTranscriber
            self.voice_transcriber: "VoiceTranscriber | None" = VoiceTranscriber()
        except ImportError:
            log.warning("faster-whisper not installed — voice message transcription disabled.")
            self.voice_transcriber = None
        self.workspace_dir = Path(WORKSPACE_DIR)
        self.project_manager = ProjectManager(
            workspace_dir=WORKSPACE_DIR,
            guild_id=int(GUILD_ID),
            channel_id=int(CHANNEL_ID),
        )
        self._restart_requested = False
        self._restart_channel = None  # channel to notify when restart happens
        # Callbacks invoked when a worker finishes: list of async callables
        self._on_worker_done: list = []

    async def setup_hook(self) -> None:
        ensure_orders_mcp_registered()
        await self.load_extension("discord_cogs.projects")
        await self.load_extension("discord_cogs.features")
        await self.load_extension("discord_cogs.claude_prompt")
        await self.load_extension("discord_cogs.status")
        await self.load_extension("discord_cogs.voice")
        await self.load_extension("discord_cogs.personas")
        await self.load_extension("discord_cogs.agents")
        await self.load_extension("discord_cogs.tickets")

        @self.tree.error
        async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
            cmd_name = interaction.command and interaction.command.name
            original = getattr(error, "original", None)
            if isinstance(original, discord.NotFound) and original.code == 10062:
                # Interaction expired (>3s to ack) or was already acked by another
                # process; there is nothing left to respond to.
                log.warning("Interaction for /%s expired before it could be acknowledged", cmd_name)
                return
            log.exception("Slash command error in /%s", cmd_name, exc_info=error)
            msg = f"Command failed: {error}"
            try:
                if interaction.response.is_done():
                    await interaction.followup.send(msg, ephemeral=True)
                else:
                    await interaction.response.send_message(msg, ephemeral=True)
            except Exception:
                pass

        guild = discord.Object(id=int(GUILD_ID))
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)
        log.info("Slash commands synced to guild %s", GUILD_ID)

        await start_health_server(self)

    async def on_ready(self) -> None:
        log.info("Logged in as %s (ID: %s)", self.user, self.user.id)
        log.info("Workspace: %s", WORKSPACE_DIR)

        # Auto-scan workspace on startup
        results = await self.project_manager.sync_projects(self)
        if results:
            for name, status in sorted(results.items()):
                log.info("Project %s: %s", name, status)
        else:
            log.info("No projects found in workspace")

        # Check if this boot follows a restart
        restart_marker = Path(__file__).resolve().parent / ".claude-bot" / ".restarting"
        if restart_marker.exists():
            restart_marker.unlink()
            try:
                main_channel = self.get_channel(self.project_manager.channel_id)
                if main_channel:
                    await main_channel.send("I'm back online and ready to go!")
            except discord.HTTPException:
                pass

    def is_self_project(self, project_dir) -> bool:
        """Check if a project directory is the bot's own codebase."""
        from pathlib import Path
        try:
            return Path(project_dir).resolve() == Path(__file__).resolve().parent
        except (OSError, ValueError):
            return False

    async def request_restart(self, channel=None) -> None:
        """Signal the bot to restart after all active prompts finish."""
        self._restart_requested = True
        self._restart_channel = channel
        log.info("Restart requested — will restart when all workers finish.")

        # Register the restart check as a worker-done callback
        self._on_worker_done.append(self._check_restart)

        # If nothing is running right now, restart immediately
        await self._check_restart()

    async def _check_restart(self) -> None:
        """Called when a worker finishes. If restart is pending and no workers remain, shut down."""
        if not self._restart_requested:
            return

        prompt_cog = self.cogs.get("ClaudePromptCog")
        if prompt_cog and prompt_cog._workers:
            active = [t for t in prompt_cog._workers.values() if not t.done()]
            if active:
                log.info("Restart pending — %d worker(s) still active.", len(active))
                return

        log.info("All workers drained — restarting now.")
        # Leave a breadcrumb so the next boot knows it was a restart
        restart_marker = Path(__file__).resolve().parent / ".claude-bot" / ".restarting"
        restart_marker.parent.mkdir(exist_ok=True)
        restart_marker.touch()
        # Notify the main channel
        try:
            main_channel = self.get_channel(self.project_manager.channel_id)
            if main_channel:
                await main_channel.send("Restarting... be right back!")
        except discord.HTTPException:
            pass
        # Restart the feature-mcp server alongside the bot
        from core.mcp_client import restart_server
        await restart_server()
        await self.close()

    async def notify_worker_done(self) -> None:
        """Called by prompt cog when a worker finishes. Runs all registered callbacks."""
        for callback in list(self._on_worker_done):
            try:
                await callback()
            except Exception:
                log.exception("Error in worker-done callback")

    async def close(self) -> None:
        log.info("Shutting down — cancelling active Claude processes...")
        for label, coro in (
            ("health server", stop_health_server()),
            ("claude processes", self.claude_runner.cancel_all()),
        ):
            try:
                await asyncio.wait_for(coro, timeout=10)
            except Exception:
                log.exception("Timed out or failed stopping %s during shutdown", label)
        await super().close()


_LOGIN_RETRY_DELAY = 65.0  # seconds to wait after a login-time rate limit before retrying
_MAX_LOGIN_RETRIES = 4


def _log_login_rate_limit(exc: discord.HTTPException, attempt: int) -> None:
    headers = getattr(exc.response, "headers", {})
    error_code = getattr(exc, "code", "?")
    scope = headers.get("X-RateLimit-Scope", "unknown")
    reset_after = headers.get("X-RateLimit-Reset-After", "?")
    is_global = headers.get("X-RateLimit-Global", "false").lower() == "true"
    bucket = headers.get("X-RateLimit-Bucket", "unknown")
    log.error(
        "Login rate limited (attempt %d/%d) — discord_error=%s scope=%s global=%s "
        "bucket=%s reported_reset_after=%ss | %s",
        attempt + 1, _MAX_LOGIN_RETRIES + 1,
        error_code, scope, is_global, bucket, reset_after, exc,
    )
    if str(error_code) == "40062":
        log.warning(
            "Error 40062 is a per-resource rate limit caused by too many login attempts "
            "in a short window. Discord's reported retry_after is often inaccurate for "
            "this error — actual cooldown is typically 60+ seconds."
        )


def main() -> None:
    # Write PID file so the watchdog can kill this process if unhealthy.
    _pid_file = Path(__file__).resolve().parent / ".claude-bot" / "bot.pid"
    _pid_file.parent.mkdir(exist_ok=True)
    _pid_file.write_text(str(os.getpid()))
    try:
        for attempt in range(_MAX_LOGIN_RETRIES + 1):
            current_bot = ClaudeBot()
            try:
                current_bot.run(DISCORD_TOKEN, log_handler=None)
            except KeyboardInterrupt:
                log.info("Interrupted")
                return
            except discord.errors.HTTPException as exc:
                if exc.status != 429:
                    log.exception("Discord HTTP error during startup")
                    return
                _log_login_rate_limit(exc, attempt)
                if attempt < _MAX_LOGIN_RETRIES:
                    log.warning(
                        "Waiting %.0fs before retrying login (attempt %d/%d)...",
                        _LOGIN_RETRY_DELAY, attempt + 1, _MAX_LOGIN_RETRIES,
                    )
                    time.sleep(_LOGIN_RETRY_DELAY)
                    continue
                log.error("Exhausted all login retry attempts (%d). Exiting.", _MAX_LOGIN_RETRIES + 1)
                return
            except Exception:
                log.exception("Unexpected error during bot startup")
                return

            if current_bot._restart_requested:
                log.info("Exiting with code %d to trigger restart", RESTART_EXIT_CODE)
                sys.exit(RESTART_EXIT_CODE)
            return
    finally:
        _pid_file.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
