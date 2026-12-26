import asyncio
import logging
import re
import time
from collections.abc import Callable
from typing import TypeVar

import discord

log = logging.getLogger(__name__)

CHAR_LIMIT = 1900
EDIT_INTERVAL = 0.3  # seconds between edits

T = TypeVar("T")


def _log_rate_limit_info(exc: discord.HTTPException) -> None:
    """Parse and log Discord rate limit details from a 429 HTTPException."""
    headers = getattr(exc.response, "headers", {})
    is_global = headers.get("X-RateLimit-Global", "").lower() == "true"
    scope = headers.get("X-RateLimit-Scope", "unknown")
    bucket = headers.get("X-RateLimit-Bucket", "unknown")
    limit = headers.get("X-RateLimit-Limit", "?")
    remaining = headers.get("X-RateLimit-Remaining", "?")
    reset_after = headers.get("X-RateLimit-Reset-After", "?")
    log.warning(
        "Discord rate limited — global=%s scope=%s bucket=%s limit=%s remaining=%s reset_after=%ss | %s",
        is_global, scope, bucket, limit, remaining, reset_after, exc,
    )


async def discord_retry(coro, *, retries: int = 3, base_delay: float = 2.0):
    """Retry a Discord API coroutine on transient 5xx/429 errors with exponential backoff."""
    for attempt in range(retries):
        try:
            return await coro
        except discord.errors.RateLimited as exc:
            # Raised when retry_after exceeds max_ratelimit_timeout (not a subclass of HTTPException)
            log.warning(
                "Discord rate limited (attempt %d/%d) — retry_after=%.2fs",
                attempt + 1, retries, exc.retry_after,
            )
            if attempt == retries - 1:
                raise
            await asyncio.sleep(exc.retry_after + 0.5)
        except discord.errors.DiscordServerError as exc:
            if attempt == retries - 1:
                raise
            delay = base_delay * (2 ** attempt)
            log.warning("Discord 5xx on attempt %d/%d, retrying in %.1fs: %s", attempt + 1, retries, delay, exc)
            await asyncio.sleep(delay)
        except discord.errors.HTTPException as exc:
            if exc.status != 429:
                raise
            _log_rate_limit_info(exc)
            if attempt == retries - 1:
                raise
            headers = getattr(exc.response, "headers", {})
            try:
                wait = float(headers.get("X-RateLimit-Reset-After", base_delay * (2 ** attempt))) + 0.5
            except (ValueError, TypeError):
                wait = base_delay * (2 ** attempt)
            log.warning("... retrying in %.2fs (attempt %d/%d)", wait, attempt + 1, retries)
            await asyncio.sleep(wait)
    raise RuntimeError("unreachable")


class StopView(discord.ui.View):
    """A persistent view with a Stop button that cancels a running Claude process."""

    def __init__(self, on_cancel: Callable[[], bool]) -> None:
        super().__init__(timeout=None)
        self._on_cancel = on_cancel
        self.stopping = False

    @discord.ui.button(label="Stop", style=discord.ButtonStyle.danger, emoji="⏹")
    async def stop_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self._on_cancel():
            self.stopping = True
            button.label = "Stopping..."
            button.disabled = True
            await interaction.response.edit_message(view=self)
        else:
            await interaction.response.send_message("Nothing is running.", ephemeral=True)

    def mark_stopped(self) -> "StopView":
        """Resolve the button to a disabled 'Stopped' state once the process has ended."""
        button = self.stop_button
        button.label = "Stopped"
        button.disabled = True
        button.style = discord.ButtonStyle.secondary
        return self


class DiscordStreamer:
    def __init__(self, channel: discord.abc.Messageable, on_cancel: Callable[[], bool] | None = None) -> None:
        self.channel = channel
        self.current_message: discord.Message | None = None
        self.current_text: str = ""
        self.all_messages: list[discord.Message] = []
        self._buffer: str = ""
        self._buffer_dirty: bool = False
        self._last_edit: float = 0
        self._lock = asyncio.Lock()
        self._finalized = False
        self._on_cancel = on_cancel
        self._stop_view: StopView | None = None
        self._prompt_header: str = ""

    async def start(self, prompt_preview: str = "", persona_name: str = "", session_id: str = "", feature_name: str = "") -> None:
        display_name = persona_name or "Computer"
        debug_parts = []
        if feature_name:
            debug_parts.append(f"`{feature_name}`")
        if session_id:
            debug_parts.append(f"`{session_id[:8]}`")
        debug_suffix = " · " + " · ".join(debug_parts) if debug_parts else ""
        label = f"*{display_name} is thinking...{debug_suffix}*"
        if prompt_preview:
            truncated = (prompt_preview[:80] + "...") if len(prompt_preview) > 80 else prompt_preview
            label = f"*{display_name} is thinking about:* {truncated}{debug_suffix}"
            self._prompt_header = f"> {truncated}\n\n"
        if self._on_cancel:
            self._stop_view = StopView(self._on_cancel)
            self.current_message = await discord_retry(self.channel.send(label, view=self._stop_view))
        else:
            self.current_message = await discord_retry(self.channel.send(label))
        self.all_messages.append(self.current_message)
        self.current_text = ""

    async def feed(self, text: str) -> None:
        if self._finalized:
            return

        async with self._lock:
            self._buffer += text
            self._buffer_dirty = True

            # Check if we need to flush
            now = time.monotonic()
            if now - self._last_edit >= EDIT_INTERVAL:
                await self._flush()

    async def tick(self) -> None:
        """Call periodically to flush buffered content."""
        if self._finalized or not self._buffer_dirty:
            return
        async with self._lock:
            now = time.monotonic()
            if self._buffer_dirty and now - self._last_edit >= EDIT_INTERVAL:
                await self._flush()

    async def finalize(self) -> None:
        if self._finalized:
            return
        self._finalized = True
        async with self._lock:
            if self._buffer:
                await self._flush(force=True)
            # Final edit — remove the stop button (or show "Stopped" if it was clicked)
            if self.current_message and self.current_text:
                try:
                    await self.current_message.edit(content=self._current_header() + self.current_text, view=self._final_view())
                except discord.HTTPException:
                    pass
        self._cleanup_view()

    async def send_cancelled(self) -> None:
        self._finalized = True
        async with self._lock:
            if self._buffer:
                await self._flush(force=True)
        suffix = "\n\n*Cancelled.*"
        if self.current_message:
            try:
                header = self._current_header()
                await self.current_message.edit(
                    content=(header + self.current_text + suffix) if self.current_text else (header + "*Cancelled.*"),
                    view=self._final_view(),
                )
            except discord.HTTPException:
                await self.channel.send("*Cancelled.*")
        else:
            await self.channel.send("*Cancelled.*")
        self._cleanup_view()

    async def send_error(self, error_text: str) -> None:
        self._finalized = True
        content = f"**Error:** {error_text}"
        if len(content) > CHAR_LIMIT:
            content = content[:CHAR_LIMIT - 3] + "..."
        if self.current_message and not self.current_text:
            # No streamed text yet — replace the placeholder message with the error
            try:
                await self.current_message.edit(content=content, view=None)
            except discord.HTTPException:
                await self.channel.send(content)
        else:
            # Streamed text exists — remove the stop button from it, then send error separately
            if self.current_message:
                try:
                    await self.current_message.edit(content=self.current_text, view=self._final_view())
                except discord.HTTPException:
                    pass
            await self.channel.send(content)
        self._cleanup_view()

    def _final_view(self) -> "StopView | None":
        """View for the last edit of the live message: 'Stopped' if the user clicked Stop, else none."""
        if self._stop_view and self._stop_view.stopping:
            return self._stop_view.mark_stopped()
        return None

    def _cleanup_view(self) -> None:
        if self._stop_view:
            self._stop_view.stop()
            self._stop_view = None

    def _current_header(self) -> str:
        """Return the prompt header if we're still on the first message."""
        return self._prompt_header if self._prompt_header and len(self.all_messages) == 1 else ""

    async def _flush(self, force: bool = False) -> None:
        if not self._buffer_dirty and not force:
            return

        pending = self._buffer
        self._buffer = ""
        self._buffer_dirty = False

        # Keep chunking until all pending text is placed
        while True:
            header = self._current_header()
            effective_limit = CHAR_LIMIT - len(header)
            if len(self.current_text) + len(pending) <= effective_limit:
                break

            remaining_space = effective_limit - len(self.current_text)

            if remaining_space > 0:
                # Try to split at a newline boundary
                split_at = pending[:remaining_space].rfind("\n")
                split_was_mid_line = split_at == -1
                if split_at == -1:
                    split_at = remaining_space

                first_part = pending[:split_at]
                pending = pending[split_at:]
            else:
                first_part = ""
                split_was_mid_line = True

            # Handle code block continuity
            if first_part:
                self.current_text += first_part
            closed_text, reopen_prefix = self._handle_message_split(self.current_text)
            self.current_text = closed_text

            # Edit the current message with what fits, removing the stop button
            if self.current_message:
                try:
                    await self.current_message.edit(content=header + (self.current_text or "​"), view=None)
                except discord.HTTPException as e:
                    if e.status == 429:
                        _log_rate_limit_info(e)
                    else:
                        log.warning("Failed to edit message: %s", e)

            # Start a new message for the overflow, with the stop button
            # If split mid-sentence (no code block), prepend the partial sentence to pending
            # so it merges naturally with the rest of the sentence in the new message.
            if split_was_mid_line and not reopen_prefix:
                fragment = self._find_partial_sentence(closed_text)
                if fragment:
                    pending = fragment + pending
            continuation = self._build_continuation_prefix(split_was_mid_line and bool(reopen_prefix))
            self.current_text = continuation + reopen_prefix
            self.current_message = await self.channel.send(
                "​",
                view=self._stop_view if self._stop_view else discord.utils.MISSING,
            )
            self.all_messages.append(self.current_message)

        # Remaining pending fits in the current message
        self.current_text += pending
        await self._edit_current(self.current_text)

        self._last_edit = time.monotonic()

    async def _edit_current(self, text: str) -> None:
        if not self.current_message:
            return
        try:
            await self.current_message.edit(content=self._current_header() + (text or "​"))
        except discord.HTTPException as e:
            if e.status == 429:
                _log_rate_limit_info(e)
            else:
                log.warning("Failed to edit message: %s", e)

    def _build_continuation_prefix(self, is_code_block: bool = False) -> str:
        """Build the header for a continuation message."""
        return "*^ continued from above*\n\n"

    def _find_partial_sentence(self, text: str) -> str:
        """Return the start of the incomplete sentence at the end of text."""
        # Strip code blocks and inline code before searching
        text_clean = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
        text_clean = re.sub(r"`[^`]+`", "", text_clean).strip()
        if not text_clean:
            return ""
        # Find the last sentence boundary
        matches = list(re.finditer(r"[.!?\n]\s*", text_clean))
        if matches:
            fragment = text_clean[matches[-1].end():].strip()
        else:
            fragment = text_clean.strip()
        return fragment if len(fragment) >= 5 else ""

    def _handle_message_split(self, text: str) -> tuple[str, str]:
        """Close any open markdown spans at a message boundary.
        Returns (closed_text, reopen_prefix_for_next_message).
        Handles (in priority order): fenced code blocks, inline code, bold.
        """
        # 1. Fenced code blocks (```) — nothing else is formatted inside them
        if text.count("```") % 2 == 1:
            last_open = text.rfind("```")
            after_ticks = text[last_open + 3:]
            lang = ""
            if after_ticks and not after_ticks.startswith("\n"):
                lang_end = after_ticks.find("\n")
                if lang_end != -1:
                    lang = after_ticks[:lang_end].strip()
            return text + "\n```", f"```{lang}\n"

        # 2. Inline code (`) — bold/italic are not parsed inside
        # Strip complete fenced blocks before counting to avoid their backticks
        text_no_fenced = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
        if text_no_fenced.count("`") % 2 == 1:
            return text + "`", "`"

        # 3. Bold (**)
        if text.count("**") % 2 == 1:
            return text + "**", "**"

        return text, ""
