import asyncio
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import discord
from discord.ext import commands

from core.agents import agent_feature_refusal, keep_sessions_kwargs, session_feature_kwargs, sync_agent_record
from core.state import BOT_DIR
from core.agent_panel import AgentPanel
from core.discord_streamer import DiscordStreamer
from core.state import update_project_state
from core.usage_tracker import fmt_time_until
from discord import app_commands

# State key (in the bot repo's state file) for the main channel's own Claude session
MAIN_SESSION_KEY = "main_channel_session_id"
from discord_cogs import has_captain_role, captains_only, REQUIRED_ROLE
from models.agent import Agent
from models.feature import Feature

SEND_FILE_PATTERN = re.compile(r"\[send-file:\s*(.+?)\]")
ASK_USER_PATTERN = re.compile(r"\[ask-user:\s*(.+?)\]")
PLAY_AUDIO_PATTERN = re.compile(r"\[play-audio:\s*(.+?)\]", re.DOTALL)

log = logging.getLogger(__name__)


class AskUserButton(discord.ui.Button["AskUserView"]):
    def __init__(self, label: str, index: int, view_id: str) -> None:
        display = label[:77] + "..." if len(label) > 80 else label
        super().__init__(style=discord.ButtonStyle.primary, label=display, custom_id=f"ask_{view_id}_{index}")
        self._answer = label  # preserve full text for the response

    async def callback(self, interaction: discord.Interaction) -> None:
        view: AskUserView = self.view
        view.answer = self._answer
        view.event.set()
        for item in view.children:
            item.disabled = True
            if isinstance(item, AskUserButton):
                if item._answer == self._answer:
                    item.style = discord.ButtonStyle.success  # green
                else:
                    item.style = discord.ButtonStyle.secondary  # grey
        await interaction.response.edit_message(
            content=f"**Claude asked:** {view.question_text}",
            view=view,
        )
        view.stop()


class StopQuestionButton(discord.ui.Button):
    """A secondary 'Stop — I'll clarify' button added to every ask-user interaction."""
    def __init__(self) -> None:
        super().__init__(style=discord.ButtonStyle.secondary, label="Stop — I'll clarify", row=1)

    async def callback(self, interaction: discord.Interaction) -> None:
        view: AskUserView = self.view
        view.answer = None  # None signals "stop the loop"
        view.event.set()
        for item in view.children:
            item.disabled = True
        await interaction.response.edit_message(
            content=f"**Claude asked:** {view.question_text}\n*Continuing manually...*",
            view=view,
        )
        view.stop()


class AskUserView(discord.ui.View):
    def __init__(self, question_text: str, options: list[str]) -> None:
        import uuid
        super().__init__(timeout=300)
        self.question_text = question_text
        self.answer: str | None = None
        self.event = asyncio.Event()
        self.message: discord.Message | None = None  # set after send
        view_id = uuid.uuid4().hex[:8]
        for i, opt in enumerate(options[:5]):
            self.add_item(AskUserButton(opt.strip(), i, view_id))
        self.add_item(StopQuestionButton())

    async def on_timeout(self) -> None:
        self.answer = "__timeout__"  # distinct from None (stop button)
        self.event.set()
        # Disable all buttons so stale interactions don't show "interaction failed"
        if self.message:
            for child in self.children:
                child.disabled = True
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


BUGS_AND_FIXES = "Bugs & Fixes"

from dataclasses import dataclass as _dataclass

@_dataclass
class _PendingFeature:
    name: str
    subdir: str | None = None
    session_id: str | None = None
    total_cost_usd: float = 0.0
    prompt_count: int = 0
    bridgecrew_feature_id: str | None = None


class FeatureGateSelect(discord.ui.Select):
    """Dropdown shown when a prompt arrives with no active feature."""

    def __init__(self, features: list, project_dir, bot, agent_id: int | None = None):
        options = []
        # Always offer Bugs & Fixes first
        bugs_exists = any(f.name == BUGS_AND_FIXES for f in features)
        bugs_desc = "Resume" if bugs_exists else "Create"
        options.append(discord.SelectOption(
            label=BUGS_AND_FIXES, value=BUGS_AND_FIXES,
            description=f"{bugs_desc} — catch-all for misc work",
        ))
        # Existing features (skip Bugs & Fixes since it's already listed)
        for f in features[:22]:
            if f.name == BUGS_AND_FIXES:
                continue
            desc = f"{f.status}"
            if f.subdir:
                desc += f" · {f.subdir}/"
            options.append(discord.SelectOption(label=f.name, value=f.name, description=desc))
        # Fuzzy search across all features (the dropdown can't autocomplete, so use a modal)
        options.append(discord.SelectOption(
            label="Search features...", value="__search__",
            description="Type part of a name to fuzzy-find a feature",
        ))
        # Option to create a new feature
        options.append(discord.SelectOption(
            label="Create new feature...", value="__new__",
            description="Type a name for a new feature",
        ))
        super().__init__(placeholder="Select a feature before continuing...", options=options)
        self.features = features
        self.project_dir = project_dir
        self.agent_id = agent_id
        self.bot = bot
        self.selected_feature = None
        self.event = asyncio.Event()

    async def callback(self, interaction: discord.Interaction):
        choice = self.values[0]

        if choice == "__new__":
            # Send a modal to collect the feature name
            modal = NewFeatureModal(self)
            await interaction.response.send_modal(modal)
            return

        if choice == "__search__":
            await interaction.response.send_modal(FeatureSearchModal(self))
            return

        await self.apply_choice(interaction, choice)

    async def apply_choice(self, interaction: discord.Interaction, choice: str):
        # Resume or create Bugs & Fixes / existing feature
        from core.state import update_project_state as _ups
        _existing_names = set()
        _features_dir = self.project_dir / ".claude" / "features"
        if _features_dir.exists():
            import json as _json_fc
            for _fp in _features_dir.glob("*.json"):
                try:
                    _fd = _json_fc.loads(_fp.read_text())
                    _existing_names.add(_fd.get("name", ""))
                except Exception:
                    pass
        exists = choice in _existing_names

        def _apply_gate(s: dict) -> None:
            s["pending_feature_op"] = {"action": "resume" if exists else "start", "name": choice}
            s["active_feature_name"] = choice
        _ups(self.project_dir, _apply_gate, agent_id=self.agent_id)
        self.selected_feature = _PendingFeature(name=choice)

        scope = ""
        action = "Will resume" if exists else "Will start"
        await interaction.response.edit_message(
            content=f"{action} feature **`{self.selected_feature.name}`**{scope}. Processing prompt...",
            view=None,
        )
        self.event.set()


class FeatureSearchResultsSelect(discord.ui.Select):
    """Fuzzy-search results; picking one behaves like picking it in the gate dropdown."""

    def __init__(self, gate_select: "FeatureGateSelect", matches: list):
        options = []
        for f in matches:
            desc = f"{f.status}"
            if f.subdir:
                desc += f" · {f.subdir}/"
            options.append(discord.SelectOption(label=f.name[:100], value=f.name, description=desc[:100]))
        super().__init__(placeholder="Select a matching feature...", options=options)
        self.gate_select = gate_select

    async def callback(self, interaction: discord.Interaction):
        await self.gate_select.apply_choice(interaction, self.values[0])


class FeatureSearchModal(discord.ui.Modal, title="Search Features"):
    query_input = discord.ui.TextInput(label="Feature name (partial is fine)", placeholder="e.g. queue", max_length=80)

    def __init__(self, gate_select: "FeatureGateSelect"):
        super().__init__()
        self.gate_select = gate_select

    async def on_submit(self, interaction: discord.Interaction):
        from discord_cogs.features import _fuzzy_score
        query = self.query_input.value.strip()
        order = {"active": 0, "suspended": 1, "completed": 2}
        scored = [(f, _fuzzy_score(query, f.name)) for f in self.gate_select.features]
        scored = [(f, sc) for f, sc in scored if not query or sc >= 0.3]
        scored.sort(key=lambda t: (-t[1], order.get(t[0].status, 3)))
        matches = [f for f, _ in scored[:25]]
        if not matches:
            await interaction.response.send_message(
                f"No features match `{query}`. Pick **Search features...** to try again.", ephemeral=True,
            )
            return
        view = self.gate_select.view
        if view is not None:
            view.clear_items()
            view.add_item(FeatureSearchResultsSelect(self.gate_select, matches))
            await interaction.response.edit_message(
                content=f"Features matching `{query}` — select one:", view=view,
            )
        else:
            await interaction.response.send_message("Search expired.", ephemeral=True)


class NewFeatureModal(discord.ui.Modal, title="New Feature"):
    name_input = discord.ui.TextInput(label="Feature name", placeholder="e.g. add-auth-system", max_length=80)

    def __init__(self, gate_select: FeatureGateSelect):
        super().__init__()
        self.gate_select = gate_select

    async def on_submit(self, interaction: discord.Interaction):
        name = self.name_input.value.strip()
        if not name:
            await interaction.response.send_message("Feature name cannot be empty.", ephemeral=True)
            return
        from core.state import update_project_state as _ups_modal
        def _apply_modal(s: dict) -> None:
            s["pending_feature_op"] = {"action": "start", "name": name}
            s["active_feature_name"] = name
        _ups_modal(self.gate_select.project_dir, _apply_modal, agent_id=self.gate_select.agent_id)
        self.gate_select.selected_feature = _PendingFeature(name=name)
        await interaction.response.edit_message(
            content=f"Started feature **`{name}`**. Processing prompt...",
            view=None,
        )
        self.gate_select.event.set()


class FeatureGateView(discord.ui.View):
    def __init__(self, features: list, project_dir, bot, agent_id: int | None = None):
        super().__init__(timeout=120)
        self.select = FeatureGateSelect(features, project_dir, bot, agent_id=agent_id)
        self.add_item(self.select)

    async def on_timeout(self):
        self.select.event.set()


# Feature used when a project thread has no active feature and no dashboard default
FALLBACK_FEATURE_NAME = "Bugs & Fixes"


@dataclass
class QueuedPrompt:
    message: discord.Message
    prompt: str
    project: object  # Project dataclass
    was_queued: bool = False  # True if this prompt waited behind another
    attachments: list = field(default_factory=list)  # discord.Attachment objects
    cancelled: bool = False
    queue_message: object = None  # discord.Message showing the queued notification
    voice_attachment: object = None  # discord.Attachment for Discord voice messages
    agent: Agent | None = None  # set when the prompt came from an agent thread


@dataclass
class QueuedFeatureOp:
    """A queued feature lifecycle operation (start/resume/complete)."""
    op_type: str   # "start_init" | "complete" | "reset_context" | "reset_main_context" | "close_agent"
    channel: object  # discord.Thread or discord.TextChannel
    project_dir: Path
    feature_name: str
    action: str = "start"  # "start" | "resume" (for op_type="start_init")
    subdir: str | None = None
    session_id: str | None = None
    cancelled: bool = False
    queue_message: object = None  # the queued notification message
    agent: Agent | None = None  # set when the op runs in an agent thread (agent scope)
    spawn: bool = False  # the initial feature init queued by /spawn-agent (rolled back on failure)


class CancelQueuedView(discord.ui.View):
    """Red 'Remove' button shown on queued prompt notifications."""

    def __init__(self, item: QueuedPrompt):
        super().__init__(timeout=None)
        self.item = item

    @discord.ui.button(label="Remove", style=discord.ButtonStyle.danger)
    async def remove(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.item.cancelled = True
        button.disabled = True
        button.label = "Removed"
        original = interaction.message.content if interaction.message else ""
        await interaction.response.edit_message(content=f"~~{original}~~", view=self)


class PreemptView(discord.ui.View):
    """Queue notification view with Pre-empt and Remove buttons."""

    def __init__(self, item: QueuedPrompt, cog: "ClaudePromptCog") -> None:
        super().__init__(timeout=3600)
        self.item = item
        self.cog = cog

    @discord.ui.button(label="Pre-empt", style=discord.ButtonStyle.primary)
    async def preempt(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(view=self)
        await self.cog._handle_preempt(interaction.channel_id, self.item)

    @discord.ui.button(label="Remove", style=discord.ButtonStyle.danger)
    async def remove(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.item.cancelled = True
        for child in self.children:
            child.disabled = True
        button.label = "Removed"
        original = interaction.message.content if interaction.message else ""
        await interaction.response.edit_message(content=f"~~{original}~~", view=self)


class QueueListView(discord.ui.View):
    """Shows all queued items with per-item Remove and Pre-empt buttons."""

    def __init__(self, items: list[QueuedPrompt], cog: "ClaudePromptCog | None" = None, channel_id: int = 0):
        super().__init__(timeout=120)
        self.items = items
        self.cog = cog
        self.channel_id = channel_id
        self._build_buttons()

    def _build_buttons(self) -> None:
        """(Re)create the per-item buttons from self.items."""
        self.clear_items()
        # With 3 buttons per item, Discord's 25-component cap means max 8 items
        limit = 8 if self.cog is not None else 25
        for i, item in enumerate(self.items[:limit]):
            if item.cancelled:
                continue
            self.add_item(self._make_remove_button(i, item))
            if self.cog is not None:
                if i > 0:
                    self.add_item(self._make_move_earlier_button(i, item))
                if not isinstance(item, QueuedFeatureOp):
                    self.add_item(self._make_preempt_button(i, item))

    def _make_move_earlier_button(self, index: int, item: QueuedPrompt):
        button = discord.ui.Button(
            label=f"Earlier #{index + 1}",
            style=discord.ButtonStyle.secondary,
            custom_id=f"earlier_{id(item)}",
        )

        async def callback(interaction: discord.Interaction, _item=item):
            if self.cog.move_earlier(self.channel_id, _item):
                # Mirror the swap in the view's snapshot (skip cancelled items)
                idx = self.items.index(_item)
                prev = next((j for j in range(idx - 1, -1, -1) if not self.items[j].cancelled), None)
                if prev is not None:
                    self.items.insert(prev, self.items.pop(idx))
            self._build_buttons()
            await interaction.response.edit_message(content=self._render(), view=self)

        button.callback = callback
        return button

    def _make_remove_button(self, index: int, item: QueuedPrompt):
        button = discord.ui.Button(
            label=f"Remove #{index + 1}",
            style=discord.ButtonStyle.danger,
            custom_id=f"remove_{id(item)}",
        )

        async def callback(interaction: discord.Interaction, _item=item, _btn=button):
            _item.cancelled = True
            _btn.disabled = True
            _btn.label = f"#{list(self.items).index(_item) + 1} Removed"
            await interaction.response.edit_message(content=self._render(), view=self)

        button.callback = callback
        return button

    def _make_preempt_button(self, index: int, item: QueuedPrompt):
        button = discord.ui.Button(
            label=f"Pre-empt #{index + 1}",
            style=discord.ButtonStyle.primary,
            custom_id=f"preempt_{id(item)}",
        )

        async def callback(interaction: discord.Interaction, _item=item, _btn=button):
            _btn.disabled = True
            # Also disable the matching remove button
            for child in self.children:
                if getattr(child, "custom_id", "") == f"remove_{id(_item)}":
                    child.disabled = True
            await interaction.response.edit_message(view=self)
            await self.cog._handle_preempt(self.channel_id, _item)

        button.callback = callback
        return button

    def _render(self) -> str:
        lines = ["**Queued prompts:**"]
        for i, item in enumerate(self.items):
            if isinstance(item, QueuedFeatureOp):
                preview = f"[{item.op_type.replace('_', '-')}]"
            else:
                preview = item.prompt[:80] + ("..." if len(item.prompt) > 80 else "")
            if item.cancelled:
                lines.append(f"~~{i + 1}. `{preview}`~~")
            else:
                lines.append(f"{i + 1}. `{preview}`")
        active = sum(1 for it in self.items if not it.cancelled)
        if active == 0:
            lines.append("\n*All items removed.*")
        return "\n".join(lines)


class ClaudePromptCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        # thread_id -> asyncio.Queue of QueuedPrompt
        self._queues: dict[int, asyncio.Queue[QueuedPrompt]] = {}
        # thread_id -> worker task
        self._workers: dict[int, asyncio.Task] = {}
        # thread_id -> human-readable label explaining why the thread is busy (e.g. "completing feature `foo`")
        self._system_run_labels: dict[int, str] = {}
        # thread_id -> QueuedPrompt currently being processed by the worker
        self._current_items: dict[int, QueuedPrompt] = {}
        # agent-close tasks started after an agent's feature completed (kept referenced)
        self._agent_close_tasks: set[asyncio.Task] = set()

    def has_active_work(self, thread_id: int) -> bool:
        """Check if a thread has an active worker or queued items."""
        if thread_id in self._workers and not self._workers[thread_id].done():
            return True
        queue = self._queues.get(thread_id)
        return queue is not None and not queue.empty()

    def _scope_for(self, thread_id: int) -> tuple["object | None", Path, Path, int | None]:
        """Resolve (project, project_dir, run_dir, agent_id) for a thread.

        Agent threads: project_dir is the MAIN project dir (state root, feature-mcp key),
        run_dir is the agent's cwd, agent_id is the agent thread id.
        Project threads: run_dir == project_dir and agent_id is None.
        Unknown/closed-agent threads: project is None.
        """
        pm = self.bot.project_manager
        agent = pm.get_agent_by_thread(thread_id)
        project = pm.get_project_by_thread(thread_id)
        if project is None:
            return None, Path(__file__).resolve().parent.parent, Path(__file__).resolve().parent.parent, None
        project_dir = pm.get_project_dir(project)
        if agent is not None and agent.status == "active":
            return project, project_dir, Path(agent.cwd), agent.thread_id
        return project, project_dir, project_dir, None

    def _agent_for(self, thread_id: int) -> Agent | None:
        """The active agent whose thread this is (via _scope_for), else None."""
        agent_id = self._scope_for(thread_id)[3]
        return self.bot.project_manager.get_agent_by_thread(agent_id) if agent_id is not None else None

    def _sync_agent(self, agent_id: int | None, **fields) -> None:
        """Mirror feature_name/session_id onto the in-memory Agent (the file record is
        synced by sync_agent_record inside the same update_project_state callback)."""
        if agent_id is None:
            return
        agent = self.bot.project_manager.get_agent_by_thread(agent_id)
        if agent is not None:
            for k, v in fields.items():
                setattr(agent, k, v)

    def _bind_agent_feature(self, project_dir: Path, agent_id: int, feature_name: str) -> None:
        """Record a change of the agent's feature binding in its record (file + memory)."""
        update_project_state(project_dir, lambda s: sync_agent_record(s, feature_name=feature_name),
                             agent_id=agent_id)
        self._sync_agent(agent_id, feature_name=feature_name)

    async def _register_agent_session(
        self,
        channel,
        project_dir: Path,
        agent: Agent,
        session_id: str,
        feature_name: str,
        action: str,
        prev_session_id: str | None,
    ) -> str:
        """Register an agent's new session for feature_name with feature-mcp (never forced).

        Returns "ok", "conflict" (a live session the bot doesn't own holds the feature) or
        "error" (feature-mcp error/unreachable). On anything but "ok" post a message naming
        the reason and restore the agent's previous session id (the run just overwrote it).
        """
        from core.mcp_client import register_feature_session as _register
        result = await _register(project_dir, session_id, feature_name, action,
                                 **keep_sessions_kwargs(project_dir, agent.thread_id))
        if result.get("ok"):
            return "ok"

        def _restore(s: dict) -> None:
            s["default_session_id"] = prev_session_id
            sync_agent_record(s, session_id=prev_session_id or "")
        update_project_state(project_dir, _restore, agent_id=agent.thread_id)
        self._sync_agent(agent.thread_id, session_id=prev_session_id or "")

        if result.get("conflict"):
            sid = result.get("conflicting_session_id") or "?"
            msg = (
                f"Feature **`{feature_name}`** is already held by another session (`{sid[:8]}`, "
                f"not a bot thread - e.g. a CLI session). An agent can't take it over; finish it "
                f"there, or clear a stale lock with `/abandon-feature-sessions`."
            )
        else:
            msg = (
                f"Couldn't register **`{feature_name}`** with feature-mcp "
                f"({result.get('error', 'unknown error')}); the agent's feature was not changed."
            )
        await channel.send(msg)
        return "conflict" if result.get("conflict") else "error"

    @staticmethod
    def _agent_context(agent: Agent, project_name: str, project_dir: Path, feature_name: str | None) -> str:
        """The "Agent context" system-context section for runs in an agent thread."""
        return (
            f"\n\n## Agent context\n"
            f"You are agent `{agent.name}` of project `{project_name}`, working in `{agent.cwd}`"
            + (f" (git worktree, branch `{agent.branch}`)" if agent.worktree else "")
            + f". Your feature is `{feature_name or agent.feature_name}`. For EVERY `feature_*` MCP call, pass "
            f"project_dir='{project_dir}' (the main project directory), never your working directory."
            f"\nYour working directory `{agent.cwd}` is also one of the project directories you may "
            f"access (in addition to the ones listed above)."
        )

    def _strip_mention(self, content: str) -> str:
        """Remove bot mention from message content."""
        prompt = content
        for mention_str in [f"<@{self.bot.user.id}>", f"<@!{self.bot.user.id}>"]:
            prompt = prompt.replace(mention_str, "")
        return prompt.strip()

    def _build_project_context(self, include_paths: bool = False) -> str:
        """Build a context string listing all known projects and their thread IDs.

        If include_paths is True, also includes full filesystem paths for cross-project access.
        """
        from core.state import load_project_state
        pm = self.bot.project_manager
        projects = pm.projects
        if not projects:
            return ""

        lines = ["\n\nThe following projects are available, each with a dedicated Discord thread:"]
        for name, project in sorted(projects.items()):
            project_dir = pm.get_project_dir(project)
            project_state = load_project_state(project_dir)
            session_id = project_state.get("default_session_id")
            import json as _json_tmp
            _features_dir = project_dir / ".claude" / "features"
            _active_feat_name = None
            if _features_dir.exists():
                for _fp in _features_dir.glob("*.json"):
                    try:
                        _fd = _json_tmp.loads(_fp.read_text())
                        if _fd.get("status") == "active":
                            _active_feat_name = _fd.get("name")
                            break
                    except Exception:
                        pass
            feat_str = f" (active feature: {_active_feat_name})" if _active_feat_name else ""
            path_str = f" — path: `{project_dir}`" if include_paths else ""
            lines.append(f"- {name}: thread <#{project.thread_id}>{feat_str}{path_str}")

        if include_paths:
            lines.append(f"\nWorkspace root: `{self.bot.workspace_dir}`")
            global_claude = Path.home() / ".claude"
            lines.append(f"Global Claude config directory: `{global_claude}`")
            lines.append(
                "You have permission to access any of these project directories and the global Claude config. "
                "You must NEVER access or modify any files outside of these listed project directories and "
                "the global Claude config directory — no exceptions."
            )

        return "\n".join(lines)

    async def _fetch_replied_message(self, message: discord.Message) -> discord.Message | None:
        """Return the message that `message` replies to, or None if it isn't a reply
        or the original is deleted/unreachable."""
        ref = getattr(message, "reference", None)
        if not isinstance(ref, discord.MessageReference):
            return None
        resolved = ref.resolved
        if isinstance(resolved, discord.Message):
            return resolved
        if ref.message_id is None:
            return None
        try:
            return await message.channel.fetch_message(ref.message_id)
        except discord.HTTPException:
            log.warning("Could not fetch replied-to message %s", ref.message_id, exc_info=True)
            return None

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        # Ignore own messages unless it's a scheduled order dispatched by the dashboard
        is_self = message.author == self.bot.user
        is_scheduled_dispatch = is_self and "[order]" in message.content
        if is_self and not is_scheduled_dispatch:
            return

        # Must mention the bot
        if self.bot.user not in message.mentions:
            return

        # Role gate: only captains can prompt the bot (scheduled orders bypass this)
        if not is_scheduled_dispatch and not has_captain_role(message.author):
            await message.add_reaction("\U0001f512")  # lock emoji
            return

        # Warn if a restart is pending, but still accept the prompt (it will delay the restart)
        if self.bot._restart_requested:
            await message.channel.send(
                "⚠️ A restart is scheduled — your prompt will delay it until this run completes."
            )

        # Strip the bot mention from the prompt
        prompt = self._strip_mention(message.content)
        all_atts = list(message.attachments)
        voice_att = message.attachments[0] if message.flags.voice and message.attachments else None

        # If this is a reply, pull in the message being replied to
        replied = await self._fetch_replied_message(message)
        if replied is not None:
            reply_text = self._strip_mention(replied.content or "")
            if reply_text:
                if prompt:
                    # Feed the replied-to message in full so no context is lost
                    prompt = f"[REPLYING]\n{reply_text}\n\n{prompt}"
                else:
                    prompt = reply_text
            all_atts.extend(replied.attachments)
            if voice_att is None and replied.flags.voice and replied.attachments:
                voice_att = replied.attachments[0]

        if voice_att is not None:
            # Immediate acknowledgement: transcription happens later, when the prompt is processed
            try:
                await message.add_reaction("\U0001f399\ufe0f")  # studio microphone = transcribing
            except discord.HTTPException:
                log.warning("Could not add voice ack reaction", exc_info=True)

        # A bare mention with a .txt attached (Discord's long-paste file) means the file is the prompt
        if not prompt and not voice_att and any(a.filename.lower().endswith(".txt") for a in all_atts):
            prompt = "Read the attached text file and treat its contents as my prompt."

        if not prompt and not voice_att:
            await message.channel.send("Send a prompt after mentioning me.")
            return

        # --- Main channel @mention (not in a thread) ---
        if not isinstance(message.channel, discord.Thread):
            # Only respond in the configured channel
            if message.channel.id != self.bot.project_manager.channel_id:
                return

            channel_id = message.channel.id
            regular_atts = [a for a in all_atts if a is not voice_att]
            queued = QueuedPrompt(message=message, prompt=prompt, project=None, attachments=regular_atts, voice_attachment=voice_att)

            if channel_id not in self._queues:
                self._queues[channel_id] = asyncio.Queue()

            queue = self._queues[channel_id]

            if channel_id in self._workers and not self._workers[channel_id].done():
                queued.was_queued = True
                await queue.put(queued)
                position = queue.qsize()
                await message.add_reaction("\U0001f4cb")
                preview_text = prompt if prompt else ("(voice message)" if voice_att else "")
                preview = preview_text[:200] + ("…" if len(preview_text) > 200 else "")
                view = PreemptView(queued, self)
                label = self._system_run_labels.get(channel_id)
                label_str = f" — {label}" if label else ""
                queue_msg = await message.channel.send(f"*Queued (position {position}{label_str}):* `{preview}`", view=view)
                queued.queue_message = queue_msg
                return

            await queue.put(queued)
            self._workers[channel_id] = asyncio.create_task(self._worker(channel_id))
            return

        # --- Thread @mention ---
        # Resolve project from thread
        project = self.bot.project_manager.get_project_by_thread(message.channel.id)
        if not project:
            return  # unknown thread, or a closed agent's thread
        agent = self.bot.project_manager.get_agent_by_thread(message.channel.id)

        thread_id = message.channel.id
        regular_atts = [a for a in all_atts if a is not voice_att]
        queued = QueuedPrompt(message=message, prompt=prompt, project=project, attachments=regular_atts, voice_attachment=voice_att, agent=agent)

        # Get or create queue for this thread
        if thread_id not in self._queues:
            self._queues[thread_id] = asyncio.Queue()

        queue = self._queues[thread_id]

        # If a worker is already running, queue the prompt
        if thread_id in self._workers and not self._workers[thread_id].done():
            queued.was_queued = True
            await queue.put(queued)
            position = queue.qsize()
            await message.add_reaction("\U0001f4cb")  # clipboard emoji = queued
            preview_text = prompt if prompt else ("(voice message)" if voice_att else "")
            preview = preview_text[:200] + ("…" if len(preview_text) > 200 else "")
            view = PreemptView(queued, self)
            label = self._system_run_labels.get(thread_id)
            label_str = f" — {label}" if label else ""
            queue_msg = await message.channel.send(f"*Queued (position {position}{label_str}):* `{preview}`", view=view)
            queued.queue_message = queue_msg
            return

        # No worker running — put it in the queue and start the worker
        await queue.put(queued)
        self._workers[thread_id] = asyncio.create_task(self._worker(thread_id))

    async def _collect_answer(self, channel, raw_question: str) -> str:
        """Parse a question string and show a Discord widget to collect the answer."""
        parts = [p.strip() for p in raw_question.split("|")]
        question_text = parts[0]
        options = parts[1:] if len(parts) > 1 else []

        if options:
            view = AskUserView(question_text, options)
            view.message = await channel.send(f"**Claude is asking:** {question_text}", view=view)
            try:
                await asyncio.wait_for(view.event.wait(), timeout=300)
            except asyncio.TimeoutError:
                return "__timeout__"  # on_timeout hasn't run yet; signal directly
            return view.answer  # None = stop button; str = option label
        else:
            stop_view = discord.ui.View(timeout=300)
            stop_event = asyncio.Event()

            stop_btn = discord.ui.Button(style=discord.ButtonStyle.secondary, label="Stop — I'll clarify")

            async def _stop_cb(interaction: discord.Interaction) -> None:
                stop_event.set()
                stop_btn.disabled = True
                await interaction.response.edit_message(
                    content=f"**Claude asked:** {question_text}\n*Continuing manually...*",
                    view=stop_view,
                )
                stop_view.stop()

            stop_btn.callback = _stop_cb
            stop_view.add_item(stop_btn)

            ask_msg = await channel.send(
                f"**Claude is asking:** {question_text}\n*Reply in this channel to answer, or click the button to continue on your own.*",
                view=stop_view,
            )
            try:
                reply_task = asyncio.ensure_future(
                    self.bot.wait_for(
                        "message",
                        check=lambda m: m.channel == channel and not m.author.bot,
                    )
                )
                stop_task = asyncio.ensure_future(stop_event.wait())
                done, pending = await asyncio.wait(
                    [reply_task, stop_task],
                    timeout=300,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for t in pending:
                    t.cancel()
                if reply_task in done:
                    return reply_task.result().content
                # Timed out or stop button pressed
                return None
            except Exception:
                return None

    def move_earlier(self, channel_id: int, item: QueuedPrompt) -> bool:
        """Move `item` one slot earlier in the queue, past the previous non-cancelled item.

        Returns True if the queue was reordered.
        """
        queue = self._queues.get(channel_id)
        if not queue:
            return False
        dq = queue._queue
        try:
            idx = list(dq).index(item)
        except ValueError:
            return False  # already dequeued by the worker
        prev = next((j for j in range(idx - 1, -1, -1) if not dq[j].cancelled), None)
        if prev is None:
            return False
        dq.remove(item)
        dq.insert(prev, item)
        return True

    async def _handle_preempt(self, channel_id: int, item: QueuedPrompt) -> None:
        """Pre-empt the currently running task with `item`.

        Moves `item` to the front of the queue and inserts a
        '[CONTINUE] ...' entry for the interrupted task at position 1.
        Then cancels the running subprocess so the worker picks up `item` next.
        """
        queue = self._queues.get(channel_id)
        if not queue:
            return

        current = self._current_items.get(channel_id)
        dq = queue._queue  # collections.deque — same access pattern as /list-queue

        # Move the pre-empting item to front (no-op if already there)
        try:
            dq.remove(item)
            dq.appendleft(item)
        except ValueError:
            pass  # item already dequeued (worker started it); nothing to reorder

        # Insert the "continue..." entry right after item (index 1)
        # Skip if the current item is a feature op (no prompt to continue)
        if current is not None and not isinstance(current, QueuedFeatureOp):
            continue_item = QueuedPrompt(
                message=current.message,
                prompt=f"[CONTINUE] {current.prompt}",
                project=current.project,
                was_queued=True,
                agent=current.agent,
            )
            dq.insert(1, continue_item)
        elif current is None:
            log.warning("_handle_preempt: no current item tracked for channel %s — skip continue entry", channel_id)

        # Disable the item's queue notification buttons if present (prevents double-fire from /list-queue + notification)
        if item.queue_message:
            try:
                await item.queue_message.edit(view=None)
            except discord.HTTPException:
                pass

        # Cancel the running subprocess; worker loop will pick up the reordered queue naturally
        self.bot.claude_runner.cancel(channel_id)

    async def _worker(self, thread_id: int) -> None:
        """Process queued prompts and feature ops for a thread, one at a time."""
        queue = self._queues[thread_id]
        try:
            while not queue.empty():
                item = await queue.get()
                # Skip cancelled items
                if item.cancelled:
                    continue
                self._current_items[thread_id] = item
                # Remove buttons from the queue notification once processing starts
                if item.queue_message:
                    try:
                        await item.queue_message.edit(view=None)
                    except discord.HTTPException:
                        pass
                try:
                    if isinstance(item, QueuedFeatureOp):
                        await self._process_feature_op(item)
                    else:
                        await self._process_prompt(item)
                except Exception as e:
                    log.exception("Error processing queued item")
                    try:
                        ch = item.channel if isinstance(item, QueuedFeatureOp) else item.message.channel
                        await ch.send(f"**Error:** {e}")
                    except (discord.HTTPException, AttributeError):
                        pass
                finally:
                    self._current_items.pop(thread_id, None)
        finally:
            # Clean up if the queue is empty
            if queue.empty():
                self._queues.pop(thread_id, None)
                self._workers.pop(thread_id, None)
            # Notify the bot that a worker finished
            await self.bot.notify_worker_done()

    async def _run_stream(self, *, channel, runner, prompt, project_dir, run_dir, thread_id,
                          session_id, resume, feature, persona_content="", persona_name="", persona_id="",
                          workspace_context="", bridgecrew_project_id="", model=None,
                          guild=None, project_name=None,
                          show_prompt_preview: bool = False,
                          is_scheduled: bool = False,
                          initial_text: str = "",
                          display_feature_name: str = "",
                          agent_id: int | None = None,
                          main_session: bool = False) -> tuple[str | None, str | None, str]:
        """Run Claude and stream to Discord. Returns (last_session_id, pending_question, response_text).

        project_dir: project root — used for state, token tracking, file security
        run_dir: Claude's working directory — may be a subdirectory when a feature targets one
        agent_id: when set, session/model/cost state is written to the agent's state file
            (cost is also rolled into the project state); None = project scope
        model: optional model override (e.g. 'claude-opus-4-6')
        guild/project_name: used for autonomous voice notifications
        show_prompt_preview: include a truncated prompt preview in the Thinking... message
        """
        # Start streaming with a cancel button
        cancel_fn = lambda: runner.cancel(thread_id)
        streamer = DiscordStreamer(channel, on_cancel=cancel_fn)
        await streamer.start(prompt_preview=prompt if show_prompt_preview else "", persona_name=persona_name, session_id=session_id or "", feature_name=feature.name if feature else display_feature_name)
        if initial_text:
            await streamer.feed(initial_text)

        # Live panel of sub-agents spawned during this run
        panel = AgentPanel(channel)

        # Create a background task to periodically flush the buffer
        async def tick_loop(s=streamer):
            while not s._finalized:
                await asyncio.sleep(0.3)
                await s.tick()
                try:
                    await panel.tick(len(s.all_messages))
                except Exception:
                    log.exception("Agent panel tick failed")

        tick_task = asyncio.create_task(tick_loop())
        full_response = []
        last_session_id = session_id

        import datetime as _dt
        _started_at = _dt.datetime.now(_dt.timezone.utc)

        effective_persona_content = persona_content
        if persona_name and persona_content:
            effective_persona_content = f"# Persona: {persona_name}\n\n{persona_content}"

        try:
            async for event in runner.run(
                prompt=prompt,
                project_dir=run_dir,
                thread_id=thread_id,
                session_id=session_id,
                resume=resume,
                persona_content=effective_persona_content,
                workspace_context=workspace_context,
                model=model,
                is_scheduled=is_scheduled,
            ):
                if event.type == "text":
                    print(event.content, end="", flush=True)
                    full_response.append(event.content)
                    await streamer.feed(event.content)
                elif event.type.startswith("agent_"):
                    await panel.handle(event)
                elif event.type == "cancelled":
                    print("\n[Cancelled]", flush=True)
                    await streamer.send_cancelled()
                    return last_session_id, None, ""
                elif event.type == "error":
                    log.error("Claude error: %s", event.content)
                    await streamer.send_error(event.content)
                    if guild:
                        asyncio.create_task(self.bot.voice_notifier.voice_event(
                            guild, "error",
                            f"Claude hit an error in {project_name}." if project_name else "Claude hit an error."
                        ))
                    return last_session_id, None, ""
                elif event.type == "result":
                    if event.session_id:
                        last_session_id = event.session_id
                    print(flush=True)  # final newline after streaming
                    # Persist session_id and model (single load+save)
                    if event.session_id or event.model:
                        from core.state import update_project_state as _ups_result
                        def _apply_result(s: dict, _ev=event) -> None:
                            if _ev.session_id:
                                s[MAIN_SESSION_KEY if main_session else "default_session_id"] = _ev.session_id
                                if agent_id is not None:
                                    sync_agent_record(s, session_id=_ev.session_id)
                            if _ev.model:
                                s["model"] = _ev.model
                        _ups_result(project_dir, _apply_result, agent_id=agent_id)
                        if event.session_id:
                            self._sync_agent(agent_id, session_id=event.session_id)

                    # If Claude rotated the session ID (--resume creates a new file),
                    # re-register with MCP so get_session_feature finds it next time
                    # and cost tracking posts to the right session.
                    if feature and event.session_id and event.session_id != session_id:
                        from core.mcp_client import resume_feature_session as _re_reg
                        asyncio.create_task(_re_reg(project_dir, event.session_id, feature.name,
                                                    **keep_sessions_kwargs(project_dir, agent_id)))

                    # Show context health and cost footer
                    if event.input_tokens is not None:
                        context_fill = event.input_tokens
                        context_window = event.context_window or 200_000
                        # CLI may report 200k but newer models support 1M
                        if event.model and ("opus" in event.model or "sonnet" in event.model):
                            context_window = max(context_window, 1_000_000)
                        context_pct = context_fill / context_window * 100

                        if context_pct >= 85:
                            indicator = "\U0001f534"  # red
                            warning = "\n**\u26a0\ufe0f Context window critically full — wrap up this feature now!**"
                            if guild:
                                asyncio.create_task(self.bot.voice_notifier.voice_event(
                                    guild, "context_critical",
                                    f"Context window critically full for {project_name}. Wrap up soon." if project_name
                                    else "Context window critically full. Wrap up soon."
                                ))
                        elif context_pct >= 70:
                            indicator = "\U0001f7e0"  # orange
                            warning = "\n**\u26a0\ufe0f Context window getting large — consider finishing soon.**"
                        elif context_pct >= 50:
                            indicator = "\U0001f7e1"  # yellow
                            warning = "\n*Context window over 50% — keep an eye on it.*"
                        else:
                            indicator = "\U0001f7e2"  # green
                            warning = ""

                        # Accumulate cost for the session/feature (still tracked, just not shown)
                        _out_tokens = event.output_tokens or 0
                        # event.cost_usd is the ACCUMULATED session total (running sum since
                        # the session started), not the per-run delta.  Compute the delta by
                        # subtracting the last reported accumulated total stored in project state.
                        _new_accumulated = event.cost_usd or 0.0
                        _session_cost_key = f"_session_cost_{last_session_id}" if last_session_id else None
                        if _session_cost_key:
                            from core.state import update_project_state as _ups_cost
                            _cost_box: list[float] = []
                            def _apply_cost(s: dict, _k=_session_cost_key, _new=_new_accumulated) -> None:
                                _prev_accumulated = float(s.get(_k, 0.0))
                                _cost_box.append(max(0.0, _new - _prev_accumulated))
                                s[_k] = _new
                            _ups_cost(project_dir, _apply_cost, agent_id=agent_id)
                            _cost = _cost_box[0]
                            if agent_id is not None:
                                # Roll the agent's cost delta into the parent project's state
                                def _rollup_cost(s: dict, _k=_session_cost_key, _d=_cost) -> None:
                                    s[_k] = float(s.get(_k, 0.0)) + _d
                                _ups_cost(project_dir, _rollup_cost)
                        else:
                            _cost = _new_accumulated
                        if feature and last_session_id:
                            from core.mcp_client import post_cost as _post_cost
                            asyncio.create_task(_post_cost(
                                project_dir,
                                session_id=last_session_id,
                                cost_usd=_cost,
                                input_tokens=context_fill,
                                output_tokens=_out_tokens,
                            ))
                        totals = {
                            "total_cost_usd": (getattr(feature, "total_cost_usd", 0.0) or 0.0) + _cost,
                            "total_input_tokens": context_fill,
                            "total_output_tokens": _out_tokens,
                            "prompt_count": (getattr(feature, "prompt_count", 0) or 0) + 1,
                        }

                        # Report cost to BridgeCrew dashboard (fire-and-forget, non-blocking)
                        # Use _cost (delta) not event.cost_usd (accumulated total) so each
                        # prompt only records what it actually spent.
                        if _cost > 0:
                            import asyncio as _asyncio
                            from core.bridgecrew_client import report_cost as _report_cost
                            _feature_bc_id = f"{project_name}:{feature.name}" if (project_name and feature) else ""
                            _cost_capture = _cost  # capture for lambda closure
                            _asyncio.get_event_loop().run_in_executor(
                                None,
                                lambda: _report_cost(
                                    project_id=bridgecrew_project_id,
                                    session_id=last_session_id or "",
                                    model=event.model or "",
                                    cost_usd=_cost_capture,
                                    input_tokens=context_fill,
                                    output_tokens=event.output_tokens or 0,
                                    feature_id=_feature_bc_id,
                                    started_at=_started_at,
                                    completed_at=_dt.datetime.now(_dt.timezone.utc),
                                ),
                            )

                        # Build compact footer: context % + per-window usage + reset times
                        from core.usage_tracker import get_usage_summary, fmt_tokens
                        from datetime import datetime, timezone as _tz

                        def _fmt_window_reset(ts_unix: float) -> str:
                            dt = datetime.fromtimestamp(ts_unix, tz=_tz.utc)
                            secs = (dt - datetime.now(_tz.utc)).total_seconds()
                            if secs <= 0:
                                return "now"
                            hours = secs / 3600
                            return f"{hours/24:.1f}d" if hours >= 24 else f"{hours:.1f}h"

                        usage_str = ""
                        try:
                            usage = await asyncio.to_thread(get_usage_summary)
                            cur_out = event.output_tokens or 0
                            rl = event.rate_limits or {}
                            window_parts = []
                            rl_state: dict[str, dict] = {}
                            for label, period_out, rl_key in [
                                ("5h", usage.five_hour.output_tokens + cur_out, "five_hour_output_tokens"),
                                ("7d", usage.this_week.output_tokens + cur_out, "seven_day_output_tokens"),
                            ]:
                                rl_info = rl.get(rl_key) or {}
                                resets_at = rl_info.get("resets_at")
                                limit = rl_info.get("limit")
                                remaining = rl_info.get("remaining")
                                if limit and limit > 0:
                                    pct = min(period_out / limit * 100, 999)
                                    count_str = f"{fmt_tokens(period_out)}/{fmt_tokens(limit)} ({pct:.0f}%)"
                                    state_key = rl_key.replace("_output_tokens", "")
                                    used_pct = (limit - remaining) / limit * 100 if remaining is not None else pct
                                    rl_state[state_key] = {"used_percentage": used_pct}
                                else:
                                    count_str = fmt_tokens(period_out)
                                reset_part = f" ↺ {_fmt_window_reset(resets_at)}" if resets_at else ""
                                window_parts.append(f"{label}: {count_str}{reset_part}")
                            usage_str = " · " + " · ".join(window_parts)
                            if rl_state:
                                import json as _json
                                from pathlib import Path as _Path
                                _sf = _Path.home() / ".claude" / "state" / "rate_limits.json"
                                _sf.parent.mkdir(parents=True, exist_ok=True)
                                try:
                                    _old = _json.loads(_sf.read_text(encoding="utf-8"))
                                except Exception:
                                    _old = {}
                                for _k, _v in rl_state.items():
                                    _old.setdefault(_k, {}).update(_v)
                                _sf.write_text(_json.dumps(_old))
                        except Exception:
                            pass

                        footer_line = f"*{indicator} ctx {context_pct:.1f}%{usage_str}*"

                        # Session/feature line: model, feature, cumulative cost, prompt count
                        model_str = f"`{event.model}` · " if event.model else ""
                        _feat_label = feature.name if feature else display_feature_name
                        session_label = f"`{_feat_label}`" if _feat_label else "session"
                        cost_str = f"${totals['total_cost_usd']:.4f} · " if totals["total_cost_usd"] else ""
                        session_id_str = f" · `{last_session_id[:8]}`" if last_session_id else ""
                        persona_str = ""
                        if persona_name and persona_id:
                            persona_str = f" · {persona_name} (`{persona_id[:8]}`)"
                        elif persona_name:
                            persona_str = f" · {persona_name}"
                        session_line = f"*{model_str}{session_label} · {cost_str}{totals['prompt_count']} prompts{session_id_str}{persona_str}*"

                        await streamer.feed(
                            f"\n\n---\n"
                            f"{footer_line}\n"
                            f"{session_line}"
                            f"{warning}"
                        )

            await panel.freeze()

            # Extract markers from the full response text BEFORE finalize() so we can
            # strip them from streamer.current_text first.  finalize() calls
            # current_message.edit(content=current_text), and discord.py does NOT update
            # the Python .content attribute on edit — so if finalize runs first, the
            # subsequent strip loop reads stale .content values and misses the marker,
            # leaving [ask-user: ...] visible in the Discord message.
            response_text = "".join(full_response)
            pending_files = SEND_FILE_PATTERN.findall(response_text)
            pending_audio = PLAY_AUDIO_PATTERN.findall(response_text)
            pending_question = None
            ask_match = ASK_USER_PATTERN.search(response_text)
            if ask_match:
                pending_question = ask_match.group(1)

            # Strip markers from the streamer's internal text so finalize() writes clean
            # content to Discord (no visible [ask-user: ...] / [send-file: ...] etc.)
            if pending_files or pending_question or pending_audio:
                ct = streamer.current_text
                ct = SEND_FILE_PATTERN.sub("", ct)
                ct = ASK_USER_PATTERN.sub("", ct)
                ct = PLAY_AUDIO_PATTERN.sub("", ct)
                streamer.current_text = ct.strip() or "\u200b"

            await streamer.finalize()

            # Autonomous run-complete notification
            if guild:
                asyncio.create_task(self.bot.voice_notifier.voice_event(
                    guild, "run_complete",
                    f"Claude has finished in {project_name}." if project_name else "Claude has finished."
                ))

            # Also strip markers from any earlier Discord messages (multi-message responses
            # where the marker landed in a non-current message, or messages sent before the
            # final flush).
            if pending_files or pending_question or pending_audio:
                for msg in streamer.all_messages:
                    try:
                        if msg.content:
                            cleaned = SEND_FILE_PATTERN.sub("", msg.content)
                            cleaned = ASK_USER_PATTERN.sub("", cleaned)
                            cleaned = PLAY_AUDIO_PATTERN.sub("", cleaned)
                            if cleaned != msg.content:
                                await msg.edit(content=cleaned.strip() or "\u200b")
                    except discord.HTTPException:
                        pass

            # Fire [play-audio:] prompts as background tasks
            for audio_prompt in pending_audio:
                if guild:
                    asyncio.create_task(
                        self.bot.voice_notifier.play_prompt(guild, audio_prompt.strip())
                    )

            # Attach any files that were referenced
            for rel_path in pending_files:
                rel_path = rel_path.strip()
                file_path = (run_dir / rel_path).resolve()
                # Security: must be within project directory or workspace
                workspace = self.bot.workspace_dir.resolve()
                allowed = False
                try:
                    file_path.relative_to(project_dir.resolve())
                    allowed = True
                except ValueError:
                    pass
                if not allowed:
                    try:
                        file_path.relative_to(workspace)
                        allowed = True
                    except ValueError:
                        pass
                if not allowed:
                    await channel.send(f"Skipped `{rel_path}` — outside workspace directory.")
                    continue
                if not file_path.exists() or not file_path.is_file():
                    await channel.send(f"Skipped `{rel_path}` — file not found.")
                    continue
                size_mb = file_path.stat().st_size / (1024 * 1024)
                if size_mb > 25:
                    await channel.send(f"Skipped `{rel_path}` — too large ({size_mb:.1f}MB).")
                    continue
                try:
                    await channel.send(f"📎 `{rel_path}`", file=discord.File(str(file_path)))
                except discord.HTTPException as e:
                    await channel.send(f"Failed to send `{rel_path}`: {e}")

            return last_session_id, pending_question, response_text

        except Exception as e:
            log.exception("Error during Claude stream")
            await streamer.send_error(str(e))
            return last_session_id, None, ""
        finally:
            # Always clean up the stop button
            if not streamer._finalized:
                await streamer.finalize()
            await panel.freeze()
            tick_task.cancel()
            try:
                await tick_task
            except asyncio.CancelledError:
                pass

    async def run_feature_summary_prompt(self, channel, project, feature) -> None:
        """Send a prompt to Claude to create a feature doc and update CLAUDE.md.
        Called after a feature is marked complete. Registers itself as a worker so
        that messages arriving during the summary are queued (not errored) and
        processed automatically once the summary finishes.
        """
        project_dir = self.bot.project_manager.get_project_dir(project)

        # Feature doc lives under the subdir's own features/ folder, or the project root's
        if feature.subdir:
            feature_doc_path = f"{feature.subdir}/features/{feature.name}.md"
        else:
            feature_doc_path = f"features/{feature.name}.md"

        prompt = (
            f"The feature **`{feature.name}`** has just been marked as completed. "
            f"Please do the following two tasks:\n\n"
            f"1. Create `{feature_doc_path}` (relative to the project root) summarising this feature. Include:\n"
            f"   - What the feature does / what problem it solves\n"
            f"   - Key files changed or created\n"
            f"   - Any important design decisions or tradeoffs\n"
            f"   - Known limitations or follow-up items (if any)\n\n"
            f"2. Open `CLAUDE.md` at the project root and add or update a `## Features` section "
            f"that lists every feature with a one-sentence description and a reference to its doc file. "
            f"Format each entry as a bullet:\n"
            f"   - **{feature.name}**: One sentence description. See `{feature_doc_path}`.\n\n"
            f"Do NOT use the @ symbol when referencing files in CLAUDE.md — write plain paths only. "
            f"Preserve all existing content in CLAUDE.md outside the Features section. "
            f"Keep both files concise."
        )

        thread_id = channel.id

        # Register as a worker so messages arriving during the summary queue correctly
        # instead of hitting the "already running" error from the runner.
        if thread_id not in self._queues:
            self._queues[thread_id] = asyncio.Queue()
        self._system_run_labels[thread_id] = f"completing feature **`{feature.name}`**"

        async def _run():
            try:
                await self._run_stream(
                    channel=channel,
                    runner=self.bot.claude_runner,
                    prompt=prompt,
                    project_dir=project_dir,
                    run_dir=project_dir,
                    thread_id=thread_id,
                    session_id=feature.session_id,
                    resume=True,
                    feature=feature,
                    # No activity reporting for internal summary prompts
                )
            finally:
                self._system_run_labels.pop(thread_id, None)
            # Drain any messages that arrived during the summary
            await self._worker(thread_id)

        self._workers[thread_id] = asyncio.create_task(_run())

    async def _feature_init_impl(
        self,
        channel,
        project_dir: Path,
        feature_name: str,
        action: str,
        subdir: str | None = None,
        session_id: str | None = None,
        agent: Agent | None = None,
    ) -> bool:
        """Core logic for starting/resuming a feature session (no queue management).

        agent: run in that agent's scope (its state file, its cwd). feature-mcp calls
        always use the main project_dir. Refuses if another session holds the feature.
        Returns True when the feature was bound (False: refused, registration refused,
        or the run produced no session).
        """
        thread_id = channel.id
        agent_id = agent.thread_id if agent is not None else None
        run_dir = Path(agent.cwd) if agent is not None else project_dir
        refusal = await agent_feature_refusal(project_dir, feature_name, agent)
        if refusal:
            await channel.send(refusal)
            return False
        workspace_context = self._build_project_context(include_paths=True)
        prev_session_id = None
        if agent is not None:
            workspace_context += self._agent_context(agent, agent.project, project_dir, feature_name)
            from core.state import load_project_state as _lps_prev
            prev_session_id = _lps_prev(project_dir, agent_id).get("default_session_id")
        prompt = (
            f"Reply: 'Ready to work on **`{feature_name}`**.' Nothing else."
            if action == "start"
            else f"Reply: 'Resumed **`{feature_name}`**.' Nothing else."
        )
        label = (
            f"starting feature **`{feature_name}`**"
            if action == "start"
            else f"resuming feature **`{feature_name}`**"
        )
        self._system_run_labels[thread_id] = label
        try:
            last_sid, _, _ = await self._run_stream(
                channel=channel,
                runner=self.bot.claude_runner,
                prompt=prompt,
                project_dir=project_dir,
                run_dir=run_dir,
                thread_id=thread_id,
                session_id=session_id,
                resume=session_id is not None,
                feature=None,
                workspace_context=workspace_context,
                display_feature_name=feature_name,
                agent_id=agent_id,
            )
        finally:
            self._system_run_labels.pop(thread_id, None)
        # Register the real CLI session UUID with the MCP server.
        # Claude doesn't know its own UUID, so the bot does this via REST.
        if last_sid:
            from core.mcp_client import (
                start_feature_session as _start_fs,
                resume_feature_session as _resume_fs,
            )
            if agent is not None:
                # Agents never bind to a feature feature-mcp refused (e.g. held by a CLI session)
                if await self._register_agent_session(
                        channel, project_dir, agent, last_sid, feature_name, action, prev_session_id) != "ok":
                    return False
            elif action == "start":
                await _start_fs(project_dir, last_sid, feature_name,
                                **keep_sessions_kwargs(project_dir, None))
            else:
                await _resume_fs(project_dir, last_sid, feature_name,
                                 **keep_sessions_kwargs(project_dir, None))
            # Update state so active_feature_name always reflects the current feature
            from core.state import update_project_state as _ups_init
            def _apply_init(s: dict) -> None:
                s["active_feature_name"] = feature_name
                s.pop("pending_feature_op", None)
                if agent_id is not None:
                    sync_agent_record(s, feature_name=feature_name)
            _ups_init(project_dir, _apply_init, agent_id=agent_id)
            self._sync_agent(agent_id, feature_name=feature_name)
            # Register new features in the dashboard (start only — resume reuses existing record)
            if action == "start":
                _project = self.bot.project_manager.get_project_by_thread(channel.id)
                if _project:
                    from core.state import load_project_state as _lps_init
                    from core.bridgecrew_client import report_feature_started as _rfs
                    _state_init = _lps_init(project_dir)
                    _bc_project_id = _state_init.get("bridgecrew_project_id", "")
                    _composite_id = f"{_project.name}:{feature_name}"
                    _loop = asyncio.get_event_loop()
                    await _loop.run_in_executor(
                        None,
                        lambda: _rfs(
                            project_id=_bc_project_id,
                            feature_name=feature_name,
                            session_id=last_sid,
                            feature_id=_composite_id,
                        ),
                    )
            return True
        return False

    async def _feature_complete_impl(
        self,
        channel,
        project_dir: Path,
        feature_name: str,
        session_id: str,
        agent: Agent | None = None,
    ) -> None:
        """Core logic for completing a feature session (no queue management).

        agent: run in that agent's scope. Completing the agent's own feature closes the
        agent afterwards (via AgentCog.close_agent, when that cog is loaded).
        """
        thread_id = channel.id
        agent_id = agent.thread_id if agent is not None else None
        run_dir = Path(agent.cwd) if agent is not None else project_dir
        feature_doc_path = f"features/{feature_name}.md"
        prompt = (
            f"The user has completed feature **`{feature_name}`**. Please do the following:\n\n"
            f"1. Review recent git history (`git log --oneline -20`) and any relevant changed "
            f"files to understand what was built.\n"
            f"2. Call `feature_complete(project_dir='{project_dir}', session_id='{session_id}', "
            f"summary='<your summary>')` with a concise but thorough summary covering: what the "
            f"feature does, key files changed, and any important design decisions.\n"
            f"3. Open `CLAUDE.md` at the project root and add or update the `## Features` section "
            f"with a bullet for this feature:\n"
            f"   `- **{feature_name}**: One sentence description. See `{feature_doc_path}`.\n\n"
            f"Preserve all existing CLAUDE.md content outside the Features section. "
            + (f"You are working in a git worktree on branch `{agent.branch}`: commit that CLAUDE.md "
               f"change (and any other uncommitted work) on `{agent.branch}` so the worktree is "
               f"left clean. "
               if agent is not None and agent.worktree else "")
            + f"Reply with 'Feature **`{feature_name}`** completed.' when done."
        )
        self._system_run_labels[thread_id] = f"completing feature **`{feature_name}`**"
        try:
            last_sid, _, _ = await self._run_stream(
                channel=channel,
                runner=self.bot.claude_runner,
                prompt=prompt,
                project_dir=project_dir,
                run_dir=run_dir,
                thread_id=thread_id,
                session_id=session_id,
                resume=True,
                feature=None,
                display_feature_name=feature_name,
                agent_id=agent_id,
            )
            # Fallback: ensure the feature is marked completed in the MCP store even
            # if Claude failed to call feature_complete via the MCP tool.
            from core.mcp_client import complete_feature as _complete_feature
            _sid = last_sid or session_id
            if _sid:
                await _complete_feature(project_dir, _sid)
            # Clear the active feature name from project state so the gate fires correctly
            from core.state import update_project_state as _ups_c
            def _apply_complete(s: dict) -> None:
                s.pop("active_feature_name", None)
                s.pop("pending_feature_op", None)
            _ups_c(project_dir, _apply_complete, agent_id=agent_id)
            # Report completion + markdown to dashboard
            _project = self.bot.project_manager.get_project_by_thread(channel.id)
            if _project:
                from pathlib import Path as _Path
                from core.mcp_client import get_features as _gf
                from core.bridgecrew_client import report_feature_completed as _rfc
                _composite_id = f"{_project.name}:{feature_name}"
                _md_path = _Path(project_dir) / "features" / f"{feature_name}.md"
                _md_content = None
                try:
                    _md_content = _md_path.read_text(encoding="utf-8")
                except Exception:
                    pass
                _feats = await _gf(project_dir)
                _feat_data = next((f for f in _feats if f.get("name") == feature_name), {})
                _loop = asyncio.get_event_loop()
                await _loop.run_in_executor(
                    None,
                    lambda md=_md_content, fd=_feat_data, cid=_composite_id: _rfc(
                        feature_id=cid,
                        summary=fd.get("summary", ""),
                        total_cost_usd=fd.get("total_cost_usd", 0.0),
                        total_input_tokens=fd.get("total_input_tokens", 0),
                        total_output_tokens=fd.get("total_output_tokens", 0),
                        markdown_content=md,
                    ),
                )
        finally:
            self._system_run_labels.pop(thread_id, None)
        if agent is not None and feature_name == agent.feature_name:
            self._schedule_agent_close(agent)

    def _schedule_agent_close(self, agent: Agent) -> None:
        """Close an agent whose feature was completed (seam: AgentCog.close_agent).

        Run as a separate task: close_agent cancels the agent's worker, which may be
        the task completing the feature right now.
        """
        agent_cog = self.bot.cogs.get("AgentCog")
        close_agent = getattr(agent_cog, "close_agent", None) if agent_cog is not None else None
        if close_agent is None:
            return
        task = asyncio.create_task(close_agent(agent))
        self._agent_close_tasks.add(task)
        task.add_done_callback(self._agent_close_tasks.discard)

    def _schedule_spawn_rollback(self, agent: Agent, feature_name: str) -> None:
        """The feature init queued by /spawn-agent failed: close the just-spawned agent
        (seam: AgentCog.spawn_init_failed), in its own task like _schedule_agent_close."""
        agent_cog = self.bot.cogs.get("AgentCog")
        rollback = getattr(agent_cog, "spawn_init_failed", None) if agent_cog is not None else None
        if rollback is None:
            return
        task = asyncio.create_task(rollback(agent, feature_name))
        self._agent_close_tasks.add(task)
        task.add_done_callback(self._agent_close_tasks.discard)

    async def _process_feature_op(self, op: QueuedFeatureOp) -> None:
        """Dispatch a queued feature op to the appropriate impl method."""
        if op.op_type == "start_init":
            ok = await self._feature_init_impl(op.channel, op.project_dir, op.feature_name, op.action,
                                               op.subdir, op.session_id, agent=op.agent)
            if not ok and op.spawn and op.agent is not None:
                self._schedule_spawn_rollback(op.agent, op.feature_name)
        elif op.op_type == "complete":
            await self._feature_complete_impl(op.channel, op.project_dir, op.feature_name, op.session_id,
                                              agent=op.agent)
        elif op.op_type == "reset_context":
            await self._reset_context_impl(op.channel, op.project_dir, op.feature_name, op.session_id,
                                           agent=op.agent)
        elif op.op_type == "reset_main_context":
            await self._reset_main_context_impl(op.channel)
        elif op.op_type == "close_agent":
            # close_agent drops everything queued behind this op (and never cancels this
            # worker task, which is the one running it).
            agent_cog = self.bot.cogs.get("AgentCog")
            if agent_cog is None or op.agent is None:
                await op.channel.send("❌ Cannot close: agent support is not loaded.")
                return
            await agent_cog.close_agent(op.agent)

    async def enqueue_close_agent(self, channel, agent: Agent) -> bool:
        """Queue (or immediately run) closing an agent. Returns True if it had to wait.

        Runs after the work queued ahead of it; prompts queued behind it are discarded.
        """
        op = QueuedFeatureOp(op_type="close_agent", channel=channel,
                             project_dir=self.bot.project_manager.workspace / agent.project,
                             feature_name="", agent=agent)
        return await self._enqueue_feature_op(op)

    async def _enqueue_feature_op(self, op: QueuedFeatureOp) -> bool:
        """Enqueue a feature op, sending a queue notification if work is active. Returns True if queued.

        Ops issued in an agent thread without an explicit agent get that agent's scope.
        """
        thread_id = op.channel.id
        if op.agent is None:
            op.agent = self._agent_for(thread_id)
        if thread_id not in self._queues:
            self._queues[thread_id] = asyncio.Queue()
        queue = self._queues[thread_id]

        if thread_id in self._workers and not self._workers[thread_id].done():
            await queue.put(op)
            position = queue.qsize()
            label = self._system_run_labels.get(thread_id)
            label_str = f" — {label}" if label else ""
            if op.op_type == "start_init":
                action_word = "Starting" if op.action == "start" else "Resuming"
                op_desc = f"{action_word} feature **`{op.feature_name}`**"
            elif op.op_type == "reset_main_context":
                op_desc = "Resetting context"
            elif op.op_type == "close_agent":
                op_desc = f"Closing agent **`{op.agent.name}`** (prompts queued after this are discarded)"
            elif op.op_type == "reset_context":
                op_desc = f"Resetting context for **`{op.feature_name}`**" if op.feature_name else "Resetting context"
            else:
                op_desc = f"Completing feature **`{op.feature_name}`**"
            queue_msg = await op.channel.send(
                f"*Queued (position {position}{label_str}):* {op_desc}",
                view=CancelQueuedView(op),
            )
            op.queue_message = queue_msg
            return True

        await queue.put(op)
        self._workers[thread_id] = asyncio.create_task(self._worker(thread_id))
        return False

    async def enqueue_feature_init(
        self,
        channel,
        project_dir: Path,
        feature_name: str,
        action: str,
        subdir: str | None = None,
        session_id: str | None = None,
        agent: Agent | None = None,
        spawn: bool = False,
    ) -> bool:
        """Queue or immediately start a feature init/resume op. Returns True if queued.

        spawn: this is the agent's initial feature init from /spawn-agent; if it fails,
        the just-spawned agent is closed again (AgentCog.spawn_init_failed).
        """
        op = QueuedFeatureOp(
            op_type="start_init",
            channel=channel,
            project_dir=project_dir,
            feature_name=feature_name,
            action=action,
            subdir=subdir,
            session_id=session_id,
            agent=agent,
            spawn=spawn,
        )
        return await self._enqueue_feature_op(op)

    async def enqueue_feature_complete(
        self,
        channel,
        project_dir: Path,
        feature_name: str,
        session_id: str,
        agent: Agent | None = None,
    ) -> bool:
        """Queue or immediately start a feature complete op. Returns True if queued."""
        op = QueuedFeatureOp(
            op_type="complete",
            channel=channel,
            project_dir=project_dir,
            feature_name=feature_name,
            session_id=session_id,
            agent=agent,
        )
        return await self._enqueue_feature_op(op)

    async def enqueue_reset_context(
        self,
        channel,
        project_dir: Path,
        feature_name: str,
        old_session_id: str | None,
        agent: Agent | None = None,
    ) -> bool:
        """Queue or immediately run a context reset. Returns True if queued."""
        op = QueuedFeatureOp(
            op_type="reset_context",
            channel=channel,
            project_dir=project_dir,
            feature_name=feature_name,
            session_id=old_session_id,
            agent=agent,
        )
        return await self._enqueue_feature_op(op)

    async def enqueue_reset_main_context(self, channel) -> bool:
        """Queue or immediately run a reset of the main channel's session. Returns True if queued."""
        op = QueuedFeatureOp(op_type="reset_main_context", channel=channel, project_dir=BOT_DIR,
                             feature_name="")
        return await self._enqueue_feature_op(op)

    async def _reset_main_context_impl(self, channel) -> None:
        """Forget the main channel's Claude session (the bot repo's project thread keeps its own)."""
        update_project_state(BOT_DIR, lambda s: s.pop(MAIN_SESSION_KEY, None))
        await channel.send("Context reset. Fresh session will start on your next prompt.")

    async def _reset_context_impl(
        self,
        channel,
        project_dir: Path,
        feature_name: str,
        old_session_id: str | None,
        agent: Agent | None = None,
    ) -> None:
        """Core logic for /reset-context: clear session state and restart (no queue management).

        agent: reset that agent's session (its state file, its cwd) instead of the project's.
        """
        thread_id = channel.id
        agent_id = agent.thread_id if agent is not None else None
        run_dir = Path(agent.cwd) if agent is not None else project_dir
        refusal = await agent_feature_refusal(project_dir, feature_name, agent)
        if refusal:
            # Never reset/abandon a feature another bot session holds
            await channel.send(refusal)
            return
        workspace_context = self._build_project_context(include_paths=True)
        if agent is not None:
            workspace_context += self._agent_context(agent, agent.project, project_dir, feature_name or None)

        from core.state import update_project_state as _ups_reset
        def _apply_reset(s: dict) -> None:
            s["default_session_id"] = None
            if agent_id is not None:
                sync_agent_record(s, session_id="")
        _ups_reset(project_dir, _apply_reset, agent_id=agent_id)
        self._sync_agent(agent_id, session_id="")

        if feature_name and old_session_id:
            milestone_prompt = (
                f"The user is resetting the context window for feature **`{feature_name}`** "
                f"in this repository only. Focus exclusively on work done in this project — "
                f"do not reference any other projects.\n\n"
                f"Before the session is cleared, please capture a milestone snapshot:\n\n"
                f"1. Review recent git history (`git log --oneline -20`) and any relevant changed "
                f"files to understand what has been accomplished so far in this session.\n"
                f"2. Call `feature_add_milestone(project_dir='{project_dir}', "
                f"session_id='{old_session_id}', text='<your milestone summary>')` with a concise "
                f"but thorough summary covering: what was built or changed, key files touched, "
                f"and any important design decisions or pending follow-ups.\n\n"
                f"Reply with 'Milestone recorded for **`{feature_name}`**.' when done."
            )
            resume_prompt = f"Reply: 'Fresh context ready — resumed **`{feature_name}`**.' Nothing else."

            self._system_run_labels[thread_id] = f"capturing milestone for **`{feature_name}`**"
            try:
                await self._run_stream(
                    channel=channel,
                    runner=self.bot.claude_runner,
                    prompt=milestone_prompt,
                    project_dir=project_dir,
                    run_dir=run_dir,
                    thread_id=thread_id,
                    session_id=old_session_id,
                    resume=True,
                    feature=None,
                    workspace_context=workspace_context,
                    display_feature_name=feature_name,
                    agent_id=agent_id,
                )
            finally:
                self._system_run_labels.pop(thread_id, None)

            from core.mcp_client import abandon_feature_sessions as _abandon_sessions
            await _abandon_sessions(project_dir, feature_name)

            self._system_run_labels[thread_id] = f"resuming feature **`{feature_name}`**"
            try:
                last_sid, _, _ = await self._run_stream(
                    channel=channel,
                    runner=self.bot.claude_runner,
                    prompt=resume_prompt,
                    project_dir=project_dir,
                    run_dir=run_dir,
                    thread_id=thread_id,
                    session_id=None,
                    resume=False,
                    feature=None,
                    workspace_context=workspace_context,
                    display_feature_name=feature_name,
                    agent_id=agent_id,
                )
            finally:
                self._system_run_labels.pop(thread_id, None)

            if last_sid:
                from core.mcp_client import resume_feature_session as _resume_fs
                if agent is not None:
                    await self._register_agent_session(
                        channel, project_dir, agent, last_sid, feature_name, "resume", None)
                else:
                    await _resume_fs(project_dir, last_sid, feature_name,
                                     **keep_sessions_kwargs(project_dir, None))

        elif feature_name:
            # Feature active but no existing session — fresh resume
            await self._feature_init_impl(channel, project_dir, feature_name, "resume", session_id=None,
                                          agent=agent)
        else:
            # No active feature — state already cleared, notify channel
            await channel.send("Context reset. Fresh session will start on your next prompt.")

    async def run_feature_init_session(
        self,
        channel,
        project_dir,
        feature_name: str,
        action: str,
        subdir: str | None = None,
        session_id: str | None = None,
    ) -> None:
        """Start (or resume) a Claude session so it registers with the MCP server.

        action: "start" or "resume"
        subdir: optional subdirectory scope (start only)
        session_id: existing CLI session ID to resume (leave None for a fresh session)
        """
        await self.enqueue_feature_init(channel, project_dir, feature_name, action, subdir=subdir, session_id=session_id)

    async def run_feature_context_reset_session(
        self,
        channel,
        project_dir,
        feature_name: str,
        old_session_id: str,
    ) -> None:
        """Capture a milestone snapshot of current work, then start a fresh feature session.

        Called by /reset-context when a feature is active. Uses the old session so Claude
        has full context for the summary, then starts a brand-new session that resumes the
        feature — giving a clean context window with the milestone recorded.
        """
        thread_id = channel.id

        milestone_prompt = (
            f"The user is resetting the context window for feature **`{feature_name}`** "
            f"in this repository only. Focus exclusively on work done in this project — "
            f"do not reference any other projects.\n\n"
            f"Before the session is cleared, please capture a milestone snapshot:\n\n"
            f"1. Review recent git history (`git log --oneline -20`) and any relevant changed "
            f"files to understand what has been accomplished so far in this session.\n"
            f"2. Call `feature_add_milestone(project_dir='{project_dir}', "
            f"session_id='{old_session_id}', text='<your milestone summary>')` with a concise "
            f"but thorough summary covering: what was built or changed, key files touched, "
            f"and any important design decisions or pending follow-ups.\n\n"
            f"Reply with 'Milestone recorded for **`{feature_name}`**.' when done."
        )

        resume_prompt = f"Reply: 'Fresh context ready — resumed **`{feature_name}`**.' Nothing else."

        if thread_id not in self._queues:
            self._queues[thread_id] = asyncio.Queue()
        self._system_run_labels[thread_id] = f"capturing milestone for **`{feature_name}`**"

        async def _run():
            try:
                # Step 1: snapshot on old session
                await self._run_stream(
                    channel=channel,
                    runner=self.bot.claude_runner,
                    prompt=milestone_prompt,
                    project_dir=project_dir,
                    run_dir=project_dir,
                    thread_id=thread_id,
                    session_id=old_session_id,
                    resume=True,
                    feature=None,
                    workspace_context=self._build_project_context(include_paths=True),
                    display_feature_name=feature_name,
                )
            finally:
                self._system_run_labels.pop(thread_id, None)

            # Release ALL active session locks for this feature so the fresh session can
            # resume without conflict.  We use abandon_feature_sessions (by feature name)
            # rather than complete_feature (by session ID) because the MCP server's
            # registered session ID may differ from the project-state default_session_id
            # (e.g. if Claude used a context-derived string when calling feature_resume).
            # complete_feature would silently no-op in that case, leaving the lock in place.
            from core.mcp_client import abandon_feature_sessions as _abandon_sessions
            await _abandon_sessions(project_dir, feature_name)

            # Step 2: start fresh session and re-register the feature
            self._system_run_labels[thread_id] = f"resuming feature **`{feature_name}`**"
            try:
                last_sid_2, _, _ = await self._run_stream(
                    channel=channel,
                    runner=self.bot.claude_runner,
                    prompt=resume_prompt,
                    project_dir=project_dir,
                    run_dir=project_dir,
                    thread_id=thread_id,
                    session_id=None,   # fresh session
                    resume=False,
                    feature=None,
                    workspace_context=self._build_project_context(include_paths=True),
                    display_feature_name=feature_name,
                )
            finally:
                self._system_run_labels.pop(thread_id, None)

            # Register the fresh session's real CLI UUID with the MCP server
            if last_sid_2:
                from core.mcp_client import resume_feature_session as _resume_fs
                await _resume_fs(project_dir, last_sid_2, feature_name,
                                 **keep_sessions_kwargs(project_dir, None))

            await self._worker(thread_id)

        self._workers[thread_id] = asyncio.create_task(_run())

    async def run_feature_complete_session(
        self,
        channel,
        project_dir,
        feature_name: str,
        session_id: str,
    ) -> None:
        """Resume the active Claude session, prompt it to summarise and call feature_complete."""
        await self.enqueue_feature_complete(channel, project_dir, feature_name, session_id)

    @captains_only()
    @app_commands.command(name="clear-work", description="Remove all queued prompts for this thread")
    async def clear_work(self, interaction: discord.Interaction) -> None:
        thread_id = interaction.channel_id
        queue = self._queues.get(thread_id)
        if not queue or queue.empty():
            await interaction.response.send_message("Nothing queued.", ephemeral=True)
            return
        count = 0
        while not queue.empty():
            try:
                item = queue.get_nowait()
                item.cancelled = True
                count += 1
            except asyncio.QueueEmpty:
                break
        await interaction.response.send_message(f"Cleared **{count}** queued prompt(s).")

    @captains_only()
    @app_commands.command(name="list-queue", description="Show all queued prompts with remove, move-earlier and pre-empt buttons")
    async def list_queue(self, interaction: discord.Interaction) -> None:
        thread_id = interaction.channel_id
        queue = self._queues.get(thread_id)
        if not queue or queue.empty():
            await interaction.response.send_message("Nothing queued.", ephemeral=True)
            return
        # Peek at queue items without dequeueing
        items = [item for item in list(queue._queue) if not item.cancelled]
        if not items:
            await interaction.response.send_message("Nothing queued.", ephemeral=True)
            return
        view = QueueListView(items, cog=self, channel_id=thread_id)
        await interaction.response.send_message(view._render(), view=view)

    @staticmethod
    async def _download_attachments(attachments: list, project_dir: Path, message_id: int) -> list[Path]:
        """Download Discord attachments to a staging directory. Returns list of file paths."""
        if not attachments:
            return []
        staging_dir = project_dir / ".discord_uploads" / str(message_id)
        staging_dir.mkdir(parents=True, exist_ok=True)
        downloaded = []
        for att in attachments:
            try:
                file_path = staging_dir / att.filename
                data = await att.read()
                file_path.write_bytes(data)
                downloaded.append(file_path)
            except Exception as e:
                log.warning("Failed to download attachment %s: %s", att.filename, e)
        return downloaded

    @staticmethod
    def _cleanup_attachments(project_dir: Path, message_id: int) -> None:
        """Remove the staging directory for downloaded attachments."""
        import shutil
        staging_dir = project_dir / ".discord_uploads" / str(message_id)
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)

    async def _process_prompt(self, item: QueuedPrompt) -> None:
        message = item.message
        prompt = item.prompt
        project = item.project
        agent = item.agent
        runner = self.bot.claude_runner

        # Agent closed while this prompt was queued — drop it
        if agent is not None and self.bot.project_manager.get_agent_by_thread(agent.thread_id) is None:
            log.info("Skipping prompt for closed agent thread %s", agent.thread_id)
            return
        agent_id = agent.thread_id if agent is not None else None
        _agent_feature_before = agent.feature_name if agent is not None else None

        # Detect order marker and strip it from the prompt
        import re as _re
        is_scheduled = bool(_re.search(r"\[order\]", prompt, _re.IGNORECASE))
        scheduled_persona_id = ""
        scheduled_project_id = ""
        order_id = ""
        order_feature_name = ""
        maintainer_ttl_days: int | None = None
        if is_scheduled:
            persona_match = _re.search(r"\[persona:([^\]]+)\]", prompt, _re.IGNORECASE)
            if persona_match:
                scheduled_persona_id = persona_match.group(1).split("|")[0].strip()
            project_id_match = _re.search(r"\[scheduled-project:([^\]]+)\]", prompt, _re.IGNORECASE)
            if project_id_match:
                scheduled_project_id = project_id_match.group(1).strip()
            order_id_match = _re.search(r"\[order-id:([^\]]+)\]", prompt, _re.IGNORECASE)
            if order_id_match:
                order_id = order_id_match.group(1).strip()
            order_feature_match = _re.search(r"\[order-feature:([^\]]+)\]", prompt, _re.IGNORECASE)
            if order_feature_match:
                order_feature_name = order_feature_match.group(1).strip()
            maintainer_match = _re.search(r"\[maintainer-run:(\d+)\]", prompt, _re.IGNORECASE)
            if maintainer_match:
                maintainer_ttl_days = int(maintainer_match.group(1))
            prompt = _re.sub(r"\s*\[order\]\s*", "", prompt, flags=_re.IGNORECASE)
            prompt = _re.sub(r"\s*\[persona:[^\]]*\]\s*", "", prompt, flags=_re.IGNORECASE)
            prompt = _re.sub(r"\s*\[persona-label:[^\]]*\]\s*", "", prompt, flags=_re.IGNORECASE)
            prompt = _re.sub(r"\s*\[scheduled-project:[^\]]*\]\s*", "", prompt, flags=_re.IGNORECASE)
            prompt = _re.sub(r"\s*\[maintainer-run:\d+\]\s*", "", prompt, flags=_re.IGNORECASE)
            prompt = _re.sub(r"\s*\[order-id:[^\]]*\]\s*", "", prompt, flags=_re.IGNORECASE)
            prompt = _re.sub(r"\s*\[order-feature:[^\]]*\]\s*", "", prompt, flags=_re.IGNORECASE)
            prompt = prompt.strip()
            if order_id:
                prompt += f"\n\nOrder ID (for self-cancellation): {order_id}"

        # Main channel queries run against the bot's own project directory
        if project is None:
            project_dir = BOT_DIR
        else:
            project_dir = self.bot.project_manager.get_project_dir(project)

        # If a scheduled order carries a project_id, resolve the correct project dir
        if project is None and scheduled_project_id:
            from core.state import load_project_state as _lps_lookup
            for _p in self.bot.project_manager.projects.values():
                _p_dir = self.bot.project_manager.get_project_dir(_p)
                if _lps_lookup(_p_dir).get("bridgecrew_project_id") == scheduled_project_id:
                    project = _p
                    project_dir = _p_dir
                    break

        # Load project state early — needed to find the active feature by session_id.
        # Agent threads: session/feature/model keys come from the agent's state file
        # (scope_state); project-only keys (bridgecrew_project_id, ...) from `state`.
        from core.state import load_project_state
        state = load_project_state(project_dir)
        scope_state = load_project_state(project_dir, agent_id) if agent_id is not None else state
        default_session_id = scope_state.get("default_session_id")
        preferred_model = scope_state.get("preferred_model")
        main_session = project is None
        if main_session:
            # The main channel keeps its own session, separate from the bot repo's project thread
            default_session_id = state.get(MAIN_SESSION_KEY)
            # Main channel's own choice; until set, it follows the bot repo's project model
            preferred_model = state.get("main_channel_model") or preferred_model

        # Get active feature for this Discord session by matching the last known session_id
        _feature_needs_mcp_registration = False
        if project and default_session_id:
            from core.mcp_client import get_session_feature as _get_sf
            _feat_dict = await _get_sf(project_dir, default_session_id,
                                       **await session_feature_kwargs(project_dir, agent_id))
            feature = Feature.from_dict(_feat_dict["name"], _feat_dict) if _feat_dict else None
        else:
            feature = None

        # Fallback: if MCP has no active feature, use the state-stored active feature name.
        # This covers the case where the gate was used to pick a feature but feature_start/
        # feature_resume was never called (so MCP doesn't know about the session yet).
        if project and not feature:
            _active_feat_name = scope_state.get("active_feature_name")
            if _active_feat_name:
                import json as _json_af, re as _re_af
                _snake = _active_feat_name.lower().replace("&", "and")
                _snake = _re_af.sub(r"[-\s]+", "_", _snake)
                _snake = _re_af.sub(r"[^a-z0-9_]", "", _snake)
                _snake = _re_af.sub(r"_+", "_", _snake).strip("_") or "unnamed"
                _feat_file = project_dir / ".claude" / "features" / f"{_snake}.json"
                if _feat_file.exists():
                    try:
                        _fd = _json_af.loads(_feat_file.read_text(encoding="utf-8"))
                        if _fd.get("status", "active") == "active":
                            feature = Feature.from_dict(_active_feat_name, _fd)
                        else:
                            # Feature was completed/discarded — clear the stale state entry
                            scope_state.pop("active_feature_name", None)
                            from core.state import update_project_state as _ups_clear
                            _ups_clear(project_dir, lambda s: s.pop("active_feature_name", None), agent_id=agent_id)
                    except Exception:
                        pass
                if not feature and _active_feat_name:
                    # Feature file doesn't exist yet (brand-new feature picked from gate)
                    feature = Feature(name=_active_feat_name)
                if feature:
                    _feature_needs_mcp_registration = True

        # Gate: require a feature selection for project threads (bypass for scheduled orders)
        if project and not feature and not is_scheduled:
            from core.mcp_client import get_features as _get_feats
            _raw_feats = await _get_feats(project_dir)
            features = [Feature.from_dict(f["name"], f) for f in _raw_feats if f.get("name")]

            # Check for a dashboard-configured default feature — auto-select it without showing the gate
            _default_feat_name: str | None = None
            _bc_project_id_for_gate = state.get("bridgecrew_project_id", "")
            if _bc_project_id_for_gate:
                from core.bridgecrew_client import get_project_default_feature as _get_default_feat
                _default_feat_name = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: _get_default_feat(_bc_project_id_for_gate)
                )

            # No dashboard default: fall back to the catch-all feature instead of asking.
            # (Agent threads keep the picker: they must not silently share a feature.)
            if not _default_feat_name and agent_id is None:
                _default_feat_name = FALLBACK_FEATURE_NAME
                await message.channel.send(
                    f"*No active feature — using **`{FALLBACK_FEATURE_NAME}`**. "
                    f"Use `/start-feature` or `/resume-feature` to switch.*"
                )

            # Agent threads may not take a feature another live session holds
            _default_refusal = await agent_feature_refusal(project_dir, _default_feat_name, agent) if _default_feat_name else None
            if _default_refusal:
                await message.channel.send(_default_refusal)
                return

            if _default_feat_name:
                _existing_names = {f.name for f in features}
                exists = _default_feat_name in _existing_names
                from core.state import update_project_state as _ups_dft
                def _apply_default_feat(s: dict) -> None:
                    s["pending_feature_op"] = {"action": "resume" if exists else "start", "name": _default_feat_name}
                    s["active_feature_name"] = _default_feat_name
                scope_state = _ups_dft(project_dir, _apply_default_feat, agent_id=agent_id)
                if agent_id is None:
                    state = scope_state
                else:
                    self._bind_agent_feature(project_dir, agent_id, _default_feat_name)
                feature = _PendingFeature(name=_default_feat_name)
                default_session_id = scope_state.get("default_session_id")
                _feature_needs_mcp_registration = True
            else:
                view = FeatureGateView(features, project_dir, self.bot, agent_id=agent_id)
                from core.discord_streamer import discord_retry
                gate_msg = await discord_retry(message.channel.send(
                    "No active feature — pick one before I start working:",
                    view=view,
                ))
                self._system_run_labels[message.channel.id] = "selecting a feature"
                try:
                    await view.select.event.wait()
                finally:
                    self._system_run_labels.pop(message.channel.id, None)
                feature = view.select.selected_feature
                if not feature:
                    await gate_msg.edit(content="*Timed out — prompt cancelled.*", view=None)
                    return
                if agent_id is not None:
                    _gate_refusal = await agent_feature_refusal(project_dir, feature.name, agent)
                    if _gate_refusal:
                        # Undo the gate's selection in the agent scope and drop the prompt
                        def _undo_gate(s: dict, _name=feature.name) -> None:
                            if s.get("active_feature_name") == _name:
                                s.pop("active_feature_name", None)
                                s.pop("pending_feature_op", None)
                        update_project_state(project_dir, _undo_gate, agent_id=agent_id)
                        await message.channel.send(_gate_refusal)
                        return
                    self._bind_agent_feature(project_dir, agent_id, feature.name)
                # Feature was just selected from the gate — MCP doesn't know about this session yet.
                # Reload state because the gate callback saved active_feature_name.
                state = load_project_state(project_dir)
                scope_state = load_project_state(project_dir, agent_id) if agent_id is not None else state
                default_session_id = scope_state.get("default_session_id")
                _feature_needs_mcp_registration = True

        # Override feature/session when a scheduled order specifies a feature by name
        if is_scheduled and order_feature_name and project:
            from core.mcp_client import get_features as _get_feats_order
            _order_feats = await _get_feats_order(project_dir)
            _order_feat = next(
                (f for f in _order_feats if f.get("name") == order_feature_name), None
            )
            # Don't reopen finished work, or take over a session a running agent holds.
            # The order then runs like one with no feature: on the thread's current session.
            _skip_reason = ""
            if _order_feat and _order_feat.get("status") == "completed":
                _skip_reason = "it is completed"
            elif _order_feat and agent_id is None:
                from core.agents import agent_held_features as _held_for_order
                if order_feature_name in await _held_for_order(project_dir):
                    _skip_reason = "an agent thread holds it"
            if _skip_reason:
                log.warning("Order feature '%s' ignored: %s", order_feature_name, _skip_reason)
            elif _order_feat:
                feature = Feature.from_dict(order_feature_name, _order_feat)
                _active_sess = next(
                    (s.get("session_id") for s in _order_feat.get("sessions", [])
                     if s.get("status") == "active"),
                    _order_feat.get("session_id"),
                )
                if _active_sess:
                    default_session_id = _active_sess

        # Prefer the most-recent persisted session (default_session_id) over the session_id
        # recorded in the MCP feature file — the latter can be stale when the runner returns
        # a new session_id after each --resume call.  Fall back to feature.session_id when
        # no default is available (e.g. very first prompt for this project).
        session_id = default_session_id or (feature.session_id if feature else None)
        resume = bool(session_id)

        # Fetch persona content and BridgeCrew dashboard project ID
        bridgecrew_project_id = state.get("bridgecrew_project_id", "")
        from core.bridgecrew_client import get_project_prompt as _get_prompt, get_prompt_by_id as _get_prompt_by_id, report_activity as _report_activity
        if scheduled_persona_id:
            persona_content, persona_name = _get_prompt_by_id(scheduled_persona_id)
            persona_id = scheduled_persona_id
            if persona_content:
                log.info("Scheduled order: loaded persona '%s' (id %s, %d chars)", persona_name, scheduled_persona_id[:8], len(persona_content))
            else:
                log.warning("Scheduled order: persona id %s returned empty content — no persona will be applied", scheduled_persona_id[:8])
        else:
            persona_content, persona_name, persona_id = _get_prompt(bridgecrew_project_id) if bridgecrew_project_id else ("", "", "")

        loop = asyncio.get_event_loop()

        # Auto-register the project's Discord channel ID (fire-and-forget, once per project)
        # (never from an agent thread: the dashboard channel is the project thread)
        if bridgecrew_project_id and project and project.thread_id and agent_id is None and not state.get("discord_channel_registered"):
            from core.bridgecrew_client import update_project as _update_project
            _channel_id_str = str(project.thread_id)
            loop.run_in_executor(
                None,
                lambda: _update_project(bridgecrew_project_id, {"discord_channel_id": _channel_id_str}),
            )
            state["discord_channel_registered"] = True
            from core.state import update_project_state as _ups_reg
            _ups_reg(project_dir, lambda s: s.__setitem__("discord_channel_registered", True))

        # Report the user's message to the activity feed (fire-and-forget)
        if bridgecrew_project_id:
            loop.run_in_executor(
                None,
                lambda ttl=maintainer_ttl_days: _report_activity(
                    project_id=bridgecrew_project_id,
                    role="user",
                    author=str(message.author),
                    content=prompt,
                    feature_name=feature.name if feature else None,
                    ttl_days=ttl,
                ),
            )

        # If the active feature targets a subdirectory, use that as Claude's working dir
        # (agent threads run in the agent's cwd instead of the project root)
        run_dir = Path(agent.cwd) if agent is not None else project_dir
        if feature and feature.subdir:
            candidate = run_dir / feature.subdir
            if candidate.is_dir():
                run_dir = candidate

        # Download any attachments and append file paths to the prompt
        downloaded_files = await self._download_attachments(item.attachments, project_dir, message.id)
        if downloaded_files:
            prompt += "\n\nThe following files were attached to this message:\n"
            for fp in downloaded_files:
                prompt += f"- {fp.resolve()}\n"

        # Transcribe voice messages and inject transcript as prompt text
        if item.voice_attachment is not None:
            if self.bot.voice_transcriber is None:
                await message.channel.send(
                    "❌ Voice transcription is not available — `faster-whisper` is not installed."
                )
                return
            try:
                transcript = await self.bot.voice_transcriber.transcribe(item.voice_attachment)
            except Exception:
                log.exception("Voice transcription failed")
                await message.channel.send(
                    "❌ Voice transcription failed — please send a text message instead."
                )
                return
            if not transcript:
                await message.channel.send(
                    "🎙️ Couldn't make out any speech — please try again."
                )
                return
            await message.channel.send(f'🎙️ *Transcribed:* "{transcript}"')
            try:
                await message.remove_reaction("\U0001f399\ufe0f", self.bot.user)
            except discord.HTTPException:
                pass
            if prompt:
                prompt = f"{prompt}\n\n[Voice message]: {transcript}"
            else:
                prompt = transcript

        # Snapshot full diff state so we can detect any changes (committed or not)
        is_self = self.bot.is_self_project(project_dir)
        diff_snapshot = None
        if is_self:
            try:
                diff_proc, head_proc = await asyncio.gather(
                    asyncio.create_subprocess_exec(
                        "git", "diff", "HEAD",
                        cwd=str(project_dir),
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL,
                    ),
                    asyncio.create_subprocess_exec(
                        "git", "rev-parse", "HEAD",
                        cwd=str(project_dir),
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL,
                    ),
                )
                diff_out, _ = await asyncio.wait_for(diff_proc.communicate(), timeout=5)
                head_out, _ = await asyncio.wait_for(head_proc.communicate(), timeout=5)
                diff_snapshot = (head_out.decode().strip(), diff_out.decode())
            except Exception:
                pass

        workspace_context = self._build_project_context(include_paths=True)
        if agent is not None:
            workspace_context += self._agent_context(
                agent, project.name, project_dir, feature.name if feature else None)

        # Determine which MCP registration action to take after the run.
        # The bot registers the session via REST using the real CLI UUID, so Claude
        # no longer needs a prompt prefix instructing it to call feature_start/resume.
        _reg_action: str | None = None
        if _feature_needs_mcp_registration and feature:
            import re as _re_reg
            _snake_reg = feature.name.lower().replace("&", "and")
            _snake_reg = _re_reg.sub(r"[-\s]+", "_", _snake_reg)
            _snake_reg = _re_reg.sub(r"[^a-z0-9_]", "", _snake_reg)
            _snake_reg = _re_reg.sub(r"_+", "_", _snake_reg).strip("_") or "unnamed"
            _feat_file_reg = project_dir / ".claude" / "features" / f"{_snake_reg}.json"
            _reg_action = "resume" if _feat_file_reg.exists() else "start"

        print(f"\n{'='*60}\n[{message.author}] {prompt}\n{'='*60}", flush=True)

        guild = message.guild
        project_name = project.name if project else None

        # Run the initial prompt
        last_session_id, pending_question, response_text = await self._run_stream(
            channel=message.channel,
            runner=runner,
            prompt=prompt,
            project_dir=project_dir,
            run_dir=run_dir,
            thread_id=message.channel.id,
            session_id=session_id,
            resume=resume,
            feature=feature,
            persona_content=persona_content,
            persona_name=persona_name,
            persona_id=persona_id,
            workspace_context=workspace_context,
            bridgecrew_project_id=bridgecrew_project_id,
            model=preferred_model,
            guild=guild,
            project_name=project_name,
            show_prompt_preview=False,
            is_scheduled=is_scheduled,
            agent_id=agent_id,
            main_session=main_session,
            initial_text=f"*Processing queued prompt:* `{(prompt[:120] + '...') if len(prompt) > 120 else prompt}`\n\n" if item.was_queued else "",
        )

        # Register the real CLI session UUID with the MCP server when needed.
        # Done after _run_stream so we have the actual UUID, not a Claude-guessed string.
        if _reg_action and feature and last_session_id:
            from core.mcp_client import (
                start_feature_session as _start_fs,
                resume_feature_session as _resume_fs,
            )
            if agent is not None:
                if await self._register_agent_session(
                        message.channel, project_dir, agent, last_session_id, feature.name,
                        _reg_action, session_id) == "conflict":
                    # feature-mcp refused (held by another session): unbind so the agent isn't
                    # left on a feature it doesn't hold. On a transient error keep the binding:
                    # the next prompt registers again.
                    def _unbind(s: dict, _name=feature.name, _prev=_agent_feature_before) -> None:
                        if s.get("active_feature_name") == _name:
                            s.pop("active_feature_name", None)
                            s.pop("pending_feature_op", None)
                        sync_agent_record(s, feature_name=_prev)
                    update_project_state(project_dir, _unbind, agent_id=agent_id)
                    self._sync_agent(agent_id, feature_name=_agent_feature_before)
            elif _reg_action == "start":
                await _start_fs(project_dir, last_session_id, feature.name,
                                **keep_sessions_kwargs(project_dir, None))
            else:
                await _resume_fs(project_dir, last_session_id, feature.name,
                                 **keep_sessions_kwargs(project_dir, None))

        # Report Claude's response to the activity feed (fire-and-forget)
        if bridgecrew_project_id and response_text:
            loop.run_in_executor(
                None,
                lambda ttl=maintainer_ttl_days: _report_activity(
                    project_id=bridgecrew_project_id,
                    role="assistant",
                    author="Claude",
                    content=response_text,
                    feature_name=feature.name if feature else None,
                    ttl_days=ttl,
                ),
            )

        _STOP_PHRASES = (
            "i'll handle it", "i will handle it", "stop", "stop — i'll clarify", "i'll clarify",
            "let me handle", "i'll take care", "i will take care",
            "let me modify", "i'll modify", "i will modify",
            "i have notes", "i'll update", "i will update",
            "i'll continue", "i will continue",
        )

        # Question loop: collect answer, continue session, repeat if needed
        while pending_question and last_session_id:
            # Open-ended questions (no options) end the prompt sequence —
            # the user replies in the thread naturally, which starts a new prompt.
            if "|" not in pending_question:
                break

            answer = await self._collect_answer(message.channel, pending_question)
            print(f"[Answer] {answer!r}", flush=True)

            # Explicit opt-out phrases stop the loop so the user can continue manually
            if answer and answer.strip().lower().rstrip(".!") in _STOP_PHRASES:
                break

            # Stop button clicked — terminate immediately, user will clarify manually
            if answer is None:
                break

            # Timeout — proceed with best guess
            if answer == "__timeout__":
                answer = "No answer provided — use your best judgment and proceed."

            last_session_id, pending_question, _ = await self._run_stream(
                channel=message.channel,
                runner=runner,
                prompt=answer,
                project_dir=project_dir,
                run_dir=run_dir,
                thread_id=message.channel.id,
                session_id=last_session_id,
                resume=True,
                feature=feature,
                persona_content=persona_content,
                persona_name=persona_name,
                persona_id=persona_id,
                workspace_context=workspace_context,
                bridgecrew_project_id=bridgecrew_project_id,
                model=preferred_model,
                guild=guild,
                project_name=project_name,
                agent_id=agent_id,
                main_session=main_session,
            )

        # Clean up downloaded attachments
        if downloaded_files:
            self._cleanup_attachments(project_dir, message.id)

        # Auto-restart if the bot's own code was actually modified
        if is_self and diff_snapshot is not None:
            try:
                old_head, old_diff = diff_snapshot
                diff_proc, head_proc = await asyncio.gather(
                    asyncio.create_subprocess_exec(
                        "git", "diff", "HEAD",
                        cwd=str(project_dir),
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL,
                    ),
                    asyncio.create_subprocess_exec(
                        "git", "rev-parse", "HEAD",
                        cwd=str(project_dir),
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL,
                    ),
                )
                diff_out, _ = await asyncio.wait_for(diff_proc.communicate(), timeout=5)
                head_out, _ = await asyncio.wait_for(head_proc.communicate(), timeout=5)
                head = head_out.decode().strip()
                uncommitted = diff_out.decode()
                if head != old_head or uncommitted != old_diff:
                    await self.bot.request_restart(channel=message.channel)
            except Exception:
                pass


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ClaudePromptCog(bot))
