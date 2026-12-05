import asyncio
import re
import discord
from discord import app_commands
from discord.ext import commands
from pathlib import Path

from core.agents import (
    agent_feature_refusal, agent_held_features, feature_holders, keep_sessions_kwargs,
    load_agents, session_feature_kwargs,
)
from core.bridgecrew_client import report_feature_completed, report_feature_started
from core.state import load_project_state, update_project_state
from discord_cogs import captains_only
from models.feature import Feature


def _list_feature_dicts(project_dir: Path) -> list[dict]:
    """Read all feature JSON files from .claude/features/. Returns list of raw dicts."""
    import json as _json
    features_dir = project_dir / ".claude" / "features"
    result = []
    if features_dir.exists():
        for fp in sorted(features_dir.glob("*.json")):
            try:
                data = _json.loads(fp.read_text(encoding="utf-8"))
                if data.get("name"):
                    result.append(data)
            except Exception:
                pass
    return result


def _fuzzy_score(query: str, name: str) -> float:
    """Score a feature name against a search query. Higher = better match."""
    import difflib
    q, n = query.lower(), name.lower()
    if not q:
        return 1.0
    if n.startswith(q):
        return 1.0
    if q in n:
        return 0.8
    return difflib.SequenceMatcher(None, q, n).ratio()


def feature_autocomplete_choices(project_dir: Path, current: str) -> list[app_commands.Choice[str]]:
    """Fuzzy-matched feature-name choices (active/suspended first), shared by
    /resume-feature and /spawn-agent."""
    _feat_dicts = _list_feature_dicts(project_dir)
    STATUS_ORDER = {"active": 0, "suspended": 1, "completed": 2}
    scored = sorted(
        _feat_dicts,
        key=lambda f: (
            STATUS_ORDER.get(f.get("status", "completed"), 3),
            -_fuzzy_score(current, f.get("name", "")),
        ),
    )
    MIN_SCORE = 0.3
    results = []
    for f in scored:
        feat_name = f.get("name", "")
        score = _fuzzy_score(current, feat_name)
        if current and score < MIN_SCORE:
            continue
        status = f.get("status", "?")
        label = f"{feat_name} [{status}]"[:100]
        results.append(app_commands.Choice(name=label, value=feat_name))
        if len(results) >= 25:
            break
    return results


# ── Repair Project Helpers ─────────────────────────────────────────────────────

def _feature_snake(name: str) -> str:
    snake = name.lower().replace("&", "and")
    snake = re.sub(r"[-\s]+", "_", snake)
    snake = re.sub(r"[^a-z0-9_]", "", snake)
    snake = re.sub(r"_+", "_", snake).strip("_")
    return snake or "unnamed"


def _feature_path(project_dir: Path, name: str) -> Path:
    return project_dir / ".claude" / "features" / f"{_feature_snake(name)}.json"


def _repair_now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def _write_feature_json(feat_path: Path, data: dict) -> bool:
    import json as _json, os as _os
    try:
        _tmp = feat_path.with_suffix(".tmp")
        _tmp.write_text(_json.dumps(data, indent=2), encoding="utf-8")
        _os.replace(_tmp, feat_path)
        return True
    except Exception:
        return False


def _scan_and_autofix_project(project_dir: Path) -> dict:
    """Scan project state for known issues. Auto-fixes safe issues in-place.

    Returns {'multiple_active': [feat_dicts], 'auto_fixed': [description_strings]}.
    """
    import json as _json

    feat_dicts = _list_feature_dicts(project_dir)
    state = load_project_state(project_dir)
    state_dirty = False
    auto_fixed = []

    # Auto-fix 1: "current" placeholder session IDs in active features
    for f in feat_dicts:
        if f.get("status") == "active":
            has_current = any(
                s.get("session_id") == "current" and s.get("status") == "active"
                for s in f.get("sessions", [])
            )
            if has_current:
                feat_path = _feature_path(project_dir, f["name"])
                if feat_path.exists():
                    try:
                        data = _json.loads(feat_path.read_text(encoding="utf-8"))
                        changed = False
                        for s in data.get("sessions", []):
                            if s.get("session_id") == "current" and s.get("status") == "active":
                                s["status"] = "abandoned"
                                s["abandoned_at"] = _repair_now_iso()
                                changed = True
                        if data.get("session_id") == "current":
                            data["session_id"] = None
                            changed = True
                        if changed and _write_feature_json(feat_path, data):
                            auto_fixed.append(f"`{f['name']}`: cleared `\"current\"` placeholder session ID")
                    except Exception:
                        pass

    # Auto-fix 2: feature has completed_at set but status == "active"
    for f in feat_dicts:
        if f.get("status") == "active" and f.get("completed_at"):
            feat_path = _feature_path(project_dir, f["name"])
            if feat_path.exists():
                try:
                    data = _json.loads(feat_path.read_text(encoding="utf-8"))
                    data["completed_at"] = None
                    if _write_feature_json(feat_path, data):
                        auto_fixed.append(f"`{f['name']}`: cleared stale `completed_at` (feature is still active)")
                except Exception:
                    pass

    # Auto-fix 3: active_feature_name in state doesn't match any real active feature
    cleared_active_feat: str | None = None
    active_feat_name = state.get("active_feature_name")
    if active_feat_name:
        matching_active = any(
            f.get("name") == active_feat_name and f.get("status") == "active"
            for f in feat_dicts
        )
        if not matching_active:
            state.pop("active_feature_name", None)
            state.pop("pending_feature_op", None)
            state_dirty = True
            cleared_active_feat = active_feat_name
            auto_fixed.append(f"Cleared stale `active_feature_name` from project state (was `{active_feat_name}`)")

    # Auto-fix 4: stale _session_cost_* accumulators for sessions no longer in active/suspended features
    live_session_ids: set[str] = set()
    for f in feat_dicts:
        if f.get("status") in ("active", "suspended"):
            for s in f.get("sessions", []):
                sid = s.get("session_id")
                if sid and sid != "current":
                    live_session_ids.add(sid)
    stale_cost_keys = [
        k for k in state
        if k.startswith("_session_cost_") and k[len("_session_cost_"):] not in live_session_ids
    ]
    if stale_cost_keys:
        for k in stale_cost_keys:
            state.pop(k, None)
        state_dirty = True
        auto_fixed.append(f"Pruned {len(stale_cost_keys)} stale session-cost accumulator(s)")

    if state_dirty:
        def _apply_autofix(s: dict) -> None:
            if cleared_active_feat is not None and s.get("active_feature_name") == cleared_active_feat:
                s.pop("active_feature_name", None)
                s.pop("pending_feature_op", None)
            for k in stale_cost_keys:
                s.pop(k, None)
        update_project_state(project_dir, _apply_autofix)

    # Re-read after file-level fixes so the multiple_active check sees fresh state
    feat_dicts = _list_feature_dicts(project_dir)
    active_features = [f for f in feat_dicts if f.get("status") == "active"]

    return {"multiple_active": active_features, "auto_fixed": auto_fixed}


class SubdirSelect(discord.ui.Select):
    """Dropdown for picking a subdirectory (or project root)."""

    def __init__(self, subdirs: list[str], feature_name: str, project_dir: Path, bot, agent=None):
        options = [discord.SelectOption(label="Project root", value="__root__", description="Use the project root directory")]
        for d in subdirs[:24]:  # Discord max 25 options total
            options.append(discord.SelectOption(label=d, value=d))
        super().__init__(placeholder="Choose a directory...", options=options)
        self.feature_name = feature_name
        self.project_dir = project_dir
        self.bot = bot
        self.agent = agent

    async def callback(self, interaction: discord.Interaction):
        subdir = self.values[0] if self.values[0] != "__root__" else None

        scope = f"`{subdir}/`" if subdir else "project root"
        await interaction.response.edit_message(
            content=f"Starting feature **`{self.feature_name}`** in {scope}...",
            view=None,
        )

        prompt_cog = self.bot.cogs.get("ClaudePromptCog")
        if prompt_cog:
            queued = await prompt_cog.enqueue_feature_init(
                interaction.channel,
                self.project_dir,
                self.feature_name,
                "start",
                subdir=subdir,
                agent=self.agent,
            )
            if queued:
                try:
                    await interaction.edit_original_response(
                        content=f"Queued: Starting feature **`{self.feature_name}`** in {scope} — will run when current work completes.",
                    )
                except discord.HTTPException:
                    pass


class SubdirView(discord.ui.View):
    def __init__(self, subdirs: list[str], feature_name: str, project_dir: Path, bot, agent=None):
        super().__init__(timeout=60)
        self.add_item(SubdirSelect(subdirs, feature_name, project_dir, bot, agent=agent))


class FeatureSelect(discord.ui.Select):
    """Dropdown for picking a feature to resume."""

    def __init__(self, features: list, project_dir: Path, bot):
        options = []
        for f in features[:25]:
            desc = f"{f.status}"
            if f.subdir:
                desc += f" · {f.subdir}/"
            options.append(discord.SelectOption(label=f.name, value=f.name, description=desc))
        super().__init__(placeholder="Choose a feature...", options=options)
        self.project_dir = project_dir
        self.bot = bot

    async def callback(self, interaction: discord.Interaction):
        name = self.values[0]

        await interaction.response.edit_message(
            content=f"Resuming feature **`{name}`**...",
            view=None,
        )

        prompt_cog = self.bot.cogs.get("ClaudePromptCog")
        if prompt_cog:
            queued = await prompt_cog.enqueue_feature_init(
                interaction.channel,
                self.project_dir,
                name,
                "resume",
            )
            if queued:
                try:
                    await interaction.edit_original_response(
                        content=f"Queued: Resuming feature **`{name}`** — will run when current work completes.",
                    )
                except discord.HTTPException:
                    pass


class FeatureView(discord.ui.View):
    def __init__(self, features: list, project_dir: Path, bot):
        super().__init__(timeout=60)
        self.add_item(FeatureSelect(features, project_dir, bot))


# ── Discard Feature UI ────────────────────────────────────────────────────────

class DiscardFeatureSelect(discord.ui.Select):
    """Dropdown for picking a feature to discard."""

    def __init__(self, features: list, project_dir: Path, bot):
        options = []
        for f in features[:25]:
            desc = f"{f.status}"
            if f.subdir:
                desc += f" · {f.subdir}/"
            options.append(discord.SelectOption(label=f.name, value=f.name, description=desc))
        super().__init__(placeholder="Choose a feature to discard...", options=options)
        self.project_dir = project_dir
        self.bot = bot

    async def callback(self, interaction: discord.Interaction):
        name = self.values[0]
        view = DiscardConfirmView(name, self.project_dir, self.bot)
        await interaction.response.edit_message(
            content=f"**Discard `{name}`?** This removes feature tracking, archives the feature doc, and strips it from CLAUDE.md.",
            view=view,
        )


class DiscardConfirmView(discord.ui.View):
    def __init__(self, feature_name: str, project_dir: Path, bot):
        super().__init__(timeout=60)
        self.feature_name = feature_name
        self.project_dir = project_dir
        self.bot = bot

    @discord.ui.button(label="Discard", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        import json as _json
        import re as _re
        features_dir = self.project_dir / ".claude" / "features"

        # Use snake_case filename convention
        snake = self.feature_name.lower().replace("&", "and")
        snake = _re.sub(r"[-\s]+", "_", snake)
        snake = _re.sub(r"[^a-z0-9_]", "", snake)
        snake = _re.sub(r"_+", "_", snake).strip("_") or "unnamed"
        feat_path = features_dir / f"{snake}.json"

        feat_data = None
        if feat_path.exists():
            try:
                feat_data = _json.loads(feat_path.read_text(encoding="utf-8"))
                feat_path.unlink()
            except Exception:
                pass

        if not feat_data:
            await interaction.response.edit_message(content=f"Feature `{self.feature_name}` not found.", view=None)
            return

        subdir = feat_data.get("subdir")
        results = []

        # Archive feature doc
        archived = _archive_feature_doc(self.project_dir, self.feature_name, subdir)
        if archived:
            results.append(f"Archived `{archived}`")

        # Remove from CLAUDE.md
        removed = _remove_feature_from_claude_md(self.project_dir, self.feature_name)
        if removed:
            results.append("Removed from CLAUDE.md")

        results.append("Removed from feature tracking")

        # Clear the active feature name from project state if it matches the discarded feature
        def _apply_discard(s: dict) -> None:
            if s.get("active_feature_name") == self.feature_name:
                s.pop("active_feature_name", None)
                s.pop("pending_feature_op", None)
        update_project_state(self.project_dir, _apply_discard)

        await interaction.response.edit_message(
            content=f"**Discarded `{self.feature_name}`.**\n" + "\n".join(f"- {r}" for r in results),
            view=None,
        )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content="Discard cancelled.", view=None)


def _archive_feature_doc(project_dir: Path, feature_name: str, subdir: str | None = None) -> str | None:
    """Move features/{name}.md to features/_archived/{name}.md. Returns archived path or None."""
    base = project_dir / subdir if subdir else project_dir
    doc_path = base / "features" / f"{feature_name}.md"
    if not doc_path.exists():
        return None
    archive_dir = base / "features" / "_archived"
    archive_dir.mkdir(parents=True, exist_ok=True)
    dest = archive_dir / f"{feature_name}.md"
    doc_path.rename(dest)
    return str(dest.relative_to(project_dir))


def _remove_feature_from_claude_md(project_dir: Path, feature_name: str) -> bool:
    """Strip the feature's bullet point from ## Features in CLAUDE.md."""
    claude_md = project_dir / "CLAUDE.md"
    if not claude_md.exists():
        return False
    content = claude_md.read_text(encoding="utf-8")
    # Match a bullet line that starts with the feature name (case-insensitive)
    pattern = re.compile(
        rf"^- \*\*{re.escape(feature_name)}\*\*.*$\n?",
        re.MULTILINE | re.IGNORECASE,
    )
    new_content, count = pattern.subn("", content)
    if count > 0:
        claude_md.write_text(new_content, encoding="utf-8")
        return True
    return False


class DiscardFeatureView(discord.ui.View):
    def __init__(self, features: list, project_dir: Path, bot):
        super().__init__(timeout=60)
        self.add_item(DiscardFeatureSelect(features, project_dir, bot))


# ── Resume CLI Session UI ─────────────────────────────────────────────────────

class SessionSelect(discord.ui.Select):
    """Step 1: Pick a CLI session to resume."""

    def __init__(self, sessions: list, project_dir: Path, bot):
        options = []
        for s in sessions[:25]:
            ts = s.timestamp.strftime("%m/%d %H:%M")
            label = f"{ts} — {s.first_message[:60]}"
            feat_tag = f" [{s.feature}]" if s.feature else ""
            desc = f"{s.session_id[:12]}...{feat_tag}"
            options.append(discord.SelectOption(label=label, value=s.session_id, description=desc))
        super().__init__(placeholder="Pick a session...", options=options)
        self.sessions = {s.session_id: s for s in sessions}
        self.project_dir = project_dir
        self.bot = bot

    async def callback(self, interaction: discord.Interaction):
        session_id = self.values[0]
        session_info = self.sessions.get(session_id)

        # Step 2: Pick or create a feature to associate with
        _feat_dicts = _list_feature_dicts(self.project_dir)
        features = [Feature.from_dict(f["name"], f) for f in _feat_dicts]
        view = FeatureForSessionView(features, session_id, self.project_dir, self.bot)
        preview = session_info.first_message[:80] if session_info else session_id[:12]
        await interaction.response.edit_message(
            content=f"Session `{session_id[:12]}...` selected ({preview})\nPick a feature to associate it with, or create a new one:",
            view=view,
        )


class SessionSelectView(discord.ui.View):
    def __init__(self, sessions: list, project_dir: Path, bot):
        super().__init__(timeout=120)
        self.add_item(SessionSelect(sessions, project_dir, bot))


class FeatureForSessionSelect(discord.ui.Select):
    """Step 2: Pick an existing feature to wire the CLI session into."""

    def __init__(self, features: list, cli_session_id: str, project_dir: Path, bot):
        options = []
        for f in features[:24]:
            desc = f.status
            if f.subdir:
                desc += f" · {f.subdir}/"
            options.append(discord.SelectOption(label=f.name, value=f.name, description=desc))
        options.append(discord.SelectOption(label="+ New feature...", value="__new__", description="Create a new feature"))
        super().__init__(placeholder="Choose a feature...", options=options)
        self.cli_session_id = cli_session_id
        self.project_dir = project_dir
        self.bot = bot

    async def callback(self, interaction: discord.Interaction):
        choice = self.values[0]
        if choice == "__new__":
            modal = NewFeatureModal(self.cli_session_id, self.project_dir, self.bot)
            await interaction.response.send_modal(modal)
            return

        # Check feature exists
        _feat_dicts = _list_feature_dicts(self.project_dir)
        if not any(f.get("name") == choice for f in _feat_dicts):
            await interaction.response.edit_message(content=f"Feature `{choice}` not found.", view=None)
            return

        await interaction.response.edit_message(
            content=f"Resuming **`{choice}`** in session `{self.cli_session_id[:12]}...`...",
            view=None,
        )

        prompt_cog = self.bot.cogs.get("ClaudePromptCog")
        if prompt_cog:
            queued = await prompt_cog.enqueue_feature_init(
                interaction.channel,
                self.project_dir,
                choice,
                "resume",
                session_id=self.cli_session_id,
            )
            if queued:
                try:
                    await interaction.edit_original_response(
                        content=f"Queued: Resuming **`{choice}`** — will run when current work completes.",
                    )
                except discord.HTTPException:
                    pass


class FeatureForSessionView(discord.ui.View):
    def __init__(self, features: list, cli_session_id: str, project_dir: Path, bot):
        super().__init__(timeout=120)
        self.add_item(FeatureForSessionSelect(features, cli_session_id, project_dir, bot))


class NewFeatureModal(discord.ui.Modal, title="New Feature"):
    feature_name = discord.ui.TextInput(label="Feature name", placeholder="e.g. add-auth-system", max_length=100)

    def __init__(self, cli_session_id: str, project_dir: Path, bot):
        super().__init__()
        self.cli_session_id = cli_session_id
        self.project_dir = project_dir
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction):
        name = self.feature_name.value.strip()
        if not name:
            await interaction.response.send_message("Feature name cannot be empty.", ephemeral=True)
            return

        await interaction.response.send_message(
            f"Starting **`{name}`** in session `{self.cli_session_id[:12]}...`...",
            ephemeral=True,
        )

        prompt_cog = self.bot.cogs.get("ClaudePromptCog")
        if prompt_cog:
            queued = await prompt_cog.enqueue_feature_init(
                interaction.channel,
                self.project_dir,
                name,
                "start",
                session_id=self.cli_session_id,
            )
            if queued:
                try:
                    await interaction.edit_original_response(
                        content=f"Queued: Starting **`{name}`** — will run when current work completes.",
                    )
                except discord.HTTPException:
                    pass


# ── Complete Suspended Feature UI ────────────────────────────────────────────

class SuspendedFeatureSelect(discord.ui.Select):
    """Dropdown of suspended features to pick one for completion."""

    def __init__(self, features: list[dict], project_dir: Path, bot):
        options = []
        for f in features[:25]:
            suspended_count = sum(1 for s in f.get("sessions", []) if s.get("status") == "suspended")
            desc = f"suspended · {suspended_count} session(s)"
            options.append(discord.SelectOption(label=f["name"], value=f["name"], description=desc))
        super().__init__(placeholder="Choose a feature to complete...", options=options)
        self._feat_map = {f["name"]: f for f in features}
        self.project_dir = project_dir
        self.bot = bot

    async def callback(self, interaction: discord.Interaction):
        name = self.values[0]
        feat_data = self._feat_map.get(name, {})
        sessions = feat_data.get("sessions", [])
        last_suspended = next(
            (s for s in reversed(sessions) if s.get("status") == "suspended"),
            None,
        )
        session_id = (last_suspended or {}).get("session_id") or feat_data.get("session_id")
        if not session_id:
            await interaction.response.edit_message(
                content=f"Feature `{name}` has no session history — cannot complete.", view=None
            )
            return

        await interaction.response.edit_message(
            content=f"Completing suspended feature **`{name}`**...", view=None
        )

        from core.mcp_client import resume_feature_session as _resume
        ok = await _resume(self.project_dir, session_id, name,
                           **keep_sessions_kwargs(self.project_dir, None))
        if not ok:
            await interaction.followup.send(
                f"Failed to re-activate `{name}` in the session store. Try `/abandon-feature-sessions` first.",
                ephemeral=True,
            )
            return

        prompt_cog = self.bot.cogs.get("ClaudePromptCog")
        if prompt_cog:
            queued = await prompt_cog.enqueue_feature_complete(
                interaction.channel, self.project_dir, name, session_id,
            )
            if queued:
                try:
                    await interaction.edit_original_response(
                        content=f"Queued: Completing suspended feature **`{name}`** — will run when current work completes.",
                    )
                except discord.HTTPException:
                    pass


class SuspendedFeatureView(discord.ui.View):
    def __init__(self, features: list[dict], project_dir: Path, bot):
        super().__init__(timeout=60)
        self.add_item(SuspendedFeatureSelect(features, project_dir, bot))


class CompleteAllSuspendedView(discord.ui.View):
    """Confirm button for completing all suspended features in sequence."""

    def __init__(self, features: list[dict], project_dir: Path, bot):
        super().__init__(timeout=60)
        self._features = features
        self.project_dir = project_dir
        self.bot = bot

    @discord.ui.button(label="Complete All", style=discord.ButtonStyle.primary)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        from core.mcp_client import resume_feature_session as _resume

        names = [f["name"] for f in self._features]
        await interaction.response.edit_message(
            content=f"Queuing completion for {len(names)} suspended feature(s): {', '.join(f'`{n}`' for n in names)}",
            view=None,
        )

        prompt_cog = self.bot.cogs.get("ClaudePromptCog")
        queued = 0
        for feat_data in self._features:
            name = feat_data["name"]
            sessions = feat_data.get("sessions", [])
            last_suspended = next(
                (s for s in reversed(sessions) if s.get("status") == "suspended"), None
            )
            session_id = (last_suspended or {}).get("session_id") or feat_data.get("session_id")
            if not session_id:
                continue
            ok = await _resume(self.project_dir, session_id, name,
                               **keep_sessions_kwargs(self.project_dir, None))
            if ok and prompt_cog:
                await prompt_cog.enqueue_feature_complete(
                    interaction.channel, self.project_dir, name, session_id,
                )
                queued += 1

        if queued < len(names):
            await interaction.followup.send(
                f"Note: {len(names) - queued} feature(s) could not be re-activated and were skipped.",
                ephemeral=True,
            )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content="Cancelled.", view=None)


# ── Abandon Feature Sessions UI ──────────────────────────────────────────────

class AbandonSessionsSelect(discord.ui.Select):
    """Dropdown of features that have at least one active session."""

    def __init__(self, features_with_sessions: list[dict], project_dir: Path, bot):
        options = []
        for f in features_with_sessions[:25]:
            active_count = sum(
                1 for s in f.get("sessions", []) if s.get("status") == "active"
            )
            options.append(discord.SelectOption(
                label=f["name"],
                value=f["name"],
                description=f"{active_count} active session(s)",
            ))
        super().__init__(placeholder="Choose a feature...", options=options)
        self.project_dir = project_dir
        self.bot = bot

    async def callback(self, interaction: discord.Interaction):
        name = self.values[0]
        view = AbandonSessionsConfirmView(name, self.project_dir, self.bot)
        await interaction.response.edit_message(
            content=(
                f"Abandon all active sessions for **`{name}`**?\n"
                "The feature stays active and can be resumed without a conflict error."
            ),
            view=view,
        )


class AbandonSessionsSelectView(discord.ui.View):
    def __init__(self, features_with_sessions: list[dict], project_dir: Path, bot):
        super().__init__(timeout=60)
        self.add_item(AbandonSessionsSelect(features_with_sessions, project_dir, bot))


class AbandonSessionsConfirmView(discord.ui.View):
    def __init__(self, feature_name: str, project_dir: Path, bot):
        super().__init__(timeout=60)
        self.feature_name = feature_name
        self.project_dir = project_dir
        self.bot = bot

    @discord.ui.button(label="Abandon Sessions", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        from core.mcp_client import abandon_feature_sessions as _abandon
        count = await _abandon(self.project_dir, self.feature_name)
        if count is not None:
            session_word = "session" if count == 1 else "sessions"
            await interaction.response.edit_message(
                content=f"Abandoned {count} active {session_word} for **`{self.feature_name}`**. You can now resume it cleanly.",
                view=None,
            )
        else:
            await interaction.response.edit_message(
                content="Failed to contact the feature-mcp server. Try again or use `/restart-server`.",
                view=None,
            )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content="Cancelled.", view=None)


# ── Repair Project UI ─────────────────────────────────────────────────────────

class RepairActiveFeatureSelect(discord.ui.Select):
    """Pick which active feature to keep when multiple are active simultaneously."""

    def __init__(self, active_features: list[dict], project_dir: Path, bot):
        options = []
        for f in active_features[:24]:
            active_count = sum(1 for s in f.get("sessions", []) if s.get("status") == "active")
            options.append(discord.SelectOption(
                label=f["name"],
                value=f["name"],
                description=f"active · {active_count} session(s)",
            ))
        options.append(discord.SelectOption(
            label="Suspend all",
            value="__suspend_all__",
            description="Suspend every active feature",
        ))
        super().__init__(placeholder="Pick a feature to keep active...", options=options)
        self.active_features = active_features
        self.project_dir = project_dir
        self.bot = bot

    async def callback(self, interaction: discord.Interaction):
        chosen = self.values[0]
        from core.mcp_client import abandon_feature_sessions as _abandon
        import json as _json

        lines = []
        for f in self.active_features:
            name = f["name"]
            count = await _abandon(self.project_dir, name) or 0
            session_word = "session" if count == 1 else "sessions"

            if chosen == "__suspend_all__" or name != chosen:
                feat_path = _feature_path(self.project_dir, name)
                if feat_path.exists():
                    try:
                        data = _json.loads(feat_path.read_text(encoding="utf-8"))
                        data["status"] = "suspended"
                        data.setdefault("suspended_at", _repair_now_iso())
                        _write_feature_json(feat_path, data)
                    except Exception:
                        pass
                lines.append(f"- `{name}`: suspended ({count} {session_word} cleared)")
            else:
                lines.append(f"- `{name}`: kept active ({count} stale {session_word} cleared — resume to continue)")

        if chosen == "__suspend_all__":
            summary = f"Suspended all {len(self.active_features)} active features."
        else:
            others = len(self.active_features) - 1
            summary = f"Kept `{chosen}` active, suspended {others} other(s)."

        await interaction.response.edit_message(
            content="**Repair complete.**\n" + summary + "\n" + "\n".join(lines),
            view=None,
        )


class RepairActiveFeatureView(discord.ui.View):
    def __init__(self, active_features: list[dict], project_dir: Path, bot):
        super().__init__(timeout=60)
        self.add_item(RepairActiveFeatureSelect(active_features, project_dir, bot))


# ── Cog ───────────────────────────────────────────────────────────────────────

class FeaturesCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def _handle_auto_completed(self, channel, project_dir: Path, feature) -> None:
        """Handle cleanup for auto-completed features: API report + feature summary."""
        asyncio.create_task(self._report_feature_completed(project_dir, feature))
        prompt_cog = self.bot.cogs.get("ClaudePromptCog")
        if prompt_cog:
            # Look up project from thread
            project = None
            if isinstance(channel, discord.Thread):
                project = self.bot.project_manager.get_project_by_thread(channel.id)
            if project:
                asyncio.create_task(
                    prompt_cog.run_feature_summary_prompt(channel, project, feature)
                )

    async def _report_feature_started(self, project_dir: Path, feature) -> None:
        """Report feature start to BridgeCrew API and persist the returned feature_id."""
        state = load_project_state(project_dir)
        bc_project_id = state.get("bridgecrew_project_id", "")
        if not bc_project_id:
            return
        loop = asyncio.get_event_loop()
        feature_id = await loop.run_in_executor(
            None,
            lambda: report_feature_started(
                project_id=bc_project_id,
                feature_name=feature.name,
                session_id=feature.session_id,
                subdir=feature.subdir or "",
            ),
        )
        if feature_id:
            import json as _json
            import re as _re
            import os
            _snake = feature.name.lower().replace("&", "and")
            _snake = _re.sub(r"[-\s]+", "_", _snake)
            _snake = _re.sub(r"[^a-z0-9_]", "", _snake)
            _snake = _re.sub(r"_+", "_", _snake).strip("_") or "unnamed"
            _fp = project_dir / ".claude" / "features" / f"{_snake}.json"
            if _fp.exists():
                try:
                    _fd = _json.loads(_fp.read_text(encoding="utf-8"))
                    _fd["bridgecrew_feature_id"] = feature_id
                    _tmp = _fp.with_suffix(".tmp")
                    _tmp.write_text(_json.dumps(_fd, indent=2), encoding="utf-8")
                    os.replace(_tmp, _fp)
                except Exception:
                    pass

    async def _report_feature_completed(self, project_dir: Path, feature) -> None:
        """Report feature completion to BridgeCrew API."""
        bc_feature_id = feature.bridgecrew_feature_id
        if not bc_feature_id:
            # Try loading from feature file
            import json as _json, re as _re
            _snake = feature.name.lower().replace("&", "and")
            _snake = _re.sub(r"[-\s]+", "_", _snake)
            _snake = _re.sub(r"[^a-z0-9_]", "", _snake)
            _snake = _re.sub(r"_+", "_", _snake).strip("_") or "unnamed"
            _fp = project_dir / ".claude" / "features" / f"{_snake}.json"
            fdata = None
            if _fp.exists():
                try:
                    fdata = _json.loads(_fp.read_text(encoding="utf-8"))
                except Exception:
                    pass
            if fdata:
                bc_feature_id = fdata.get("bridgecrew_feature_id", "")
        if not bc_feature_id:
            return
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(
            None,
            lambda: report_feature_completed(
                feature_id=bc_feature_id,
                total_cost_usd=feature.total_cost_usd,
                total_input_tokens=feature.total_input_tokens,
                total_output_tokens=feature.total_output_tokens,
            ),
        )

    def _resolve_project(self, interaction: discord.Interaction):
        """Resolve (project, project_dir, agent) from the thread context.

        In an agent thread, project/project_dir are the PARENT project's (the feature-mcp
        key and state root) and agent is the active Agent; otherwise agent is None.
        """
        channel = interaction.channel
        if not isinstance(channel, discord.Thread):
            return None, None, None
        pm = self.bot.project_manager
        project = pm.get_project_by_thread(channel.id)
        if not project:
            return None, None, None
        project_dir = pm.get_project_dir(project)
        agent = pm.get_agent_by_thread(channel.id)
        if agent is not None and agent.status != "active":
            agent = None
        return project, project_dir, agent

    @staticmethod
    def _list_subdirs(project_dir: Path) -> list[str]:
        """List immediate subdirectories, excluding hidden and common non-project dirs."""
        exclude = {
            "node_modules", "__pycache__", "dist", "build", "bin", "obj",
            ".git", ".claude", ".claude-bot", ".venv", "venv", "env",
        }
        subdirs = []
        for p in sorted(project_dir.iterdir()):
            if p.is_dir() and not p.name.startswith(".") and p.name not in exclude:
                subdirs.append(p.name)
        return subdirs

    def _check_active_work(self, thread_id: int) -> bool:
        """Check if Claude is actively working in a thread."""
        prompt_cog = self.bot.cogs.get("ClaudePromptCog")
        return prompt_cog and prompt_cog.has_active_work(thread_id)

    @captains_only()
    @app_commands.command(name="start-feature", description="Start a new feature with a fresh Claude session")
    @app_commands.describe(name="Feature name (descriptive, e.g. 'add-auth-system')")
    async def start_feature(self, interaction: discord.Interaction, name: str) -> None:
        project, project_dir, agent = self._resolve_project(interaction)
        if not project:
            await interaction.response.send_message("Use this command inside a project thread.", ephemeral=True)
            return

        refusal = await agent_feature_refusal(project_dir, name, agent)
        if refusal:
            await interaction.response.send_message(refusal, ephemeral=True)
            return

        subdirs = self._list_subdirs(project_dir)
        if subdirs:
            view = SubdirView(subdirs, name, project_dir, self.bot, agent=agent)
            await interaction.response.send_message(
                f"Starting feature **`{name}`** — which directory should it be scoped to?",
                view=view,
                ephemeral=True,
            )
        else:
            # No subdirectories — enqueue or start immediately
            await interaction.response.send_message(
                f"Starting feature **`{name}`**...",
                ephemeral=True,
            )
            prompt_cog = self.bot.cogs.get("ClaudePromptCog")
            if prompt_cog:
                queued = await prompt_cog.enqueue_feature_init(
                    interaction.channel,
                    project_dir,
                    name,
                    "start",
                    agent=agent,
                )
                if queued:
                    try:
                        await interaction.edit_original_response(
                            content=f"Queued: Starting feature **`{name}`** — will run when current work completes.",
                        )
                    except discord.HTTPException:
                        pass

    @app_commands.command(name="resume-feature", description="Resume an existing or completed feature")
    @app_commands.describe(name="Feature name (type to search)")
    @captains_only()
    async def resume_feature(self, interaction: discord.Interaction, name: str) -> None:
        project, project_dir, agent = self._resolve_project(interaction)
        if not project:
            await interaction.response.send_message("Use this command inside a project thread.", ephemeral=True)
            return

        _feat_dicts = _list_feature_dicts(project_dir)
        if not any(f.get("name") == name for f in _feat_dicts):
            await interaction.response.send_message(
                f"Feature **`{name}`** not found. Use `/list-features` to see available features.",
                ephemeral=True,
            )
            return

        refusal = await agent_feature_refusal(project_dir, name, agent)
        if refusal:
            await interaction.response.send_message(refusal, ephemeral=True)
            return

        await interaction.response.send_message(
            f"Resuming feature **`{name}`**...", ephemeral=True
        )
        prompt_cog = self.bot.cogs.get("ClaudePromptCog")
        if prompt_cog:
            queued = await prompt_cog.enqueue_feature_init(
                interaction.channel, project_dir, name, "resume", agent=agent
            )
            if queued:
                try:
                    await interaction.edit_original_response(
                        content=f"Queued: Resuming feature **`{name}`** — will run when current work completes.",
                    )
                except discord.HTTPException:
                    pass

    @resume_feature.autocomplete("name")
    async def resume_feature_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        project, project_dir, agent = self._resolve_project(interaction)
        if not project:
            return []
        return feature_autocomplete_choices(project_dir, current)

    @captains_only()
    @app_commands.command(name="complete-feature", description="Mark a feature as completed")
    @app_commands.describe(name="Feature name to complete (defaults to current active feature)")
    async def complete_feature(self, interaction: discord.Interaction, name: str | None = None) -> None:
        project, project_dir, agent = self._resolve_project(interaction)
        if not project:
            await interaction.response.send_message("Use this command inside a project thread.", ephemeral=True)
            return

        state = load_project_state(project_dir, agent.thread_id if agent is not None else None)
        session_id = state.get("default_session_id")
        if not session_id:
            await interaction.response.send_message(
                "No active Claude session found for this thread. Start a feature first.",
                ephemeral=True,
            )
            return

        # Resolve feature name from MCP store if not explicitly provided
        if name:
            feature_name = name
        else:
            from core.mcp_client import get_session_feature as _get_sf
            feat_dict = await _get_sf(
                project_dir, session_id,
                **await session_feature_kwargs(project_dir, agent.thread_id if agent is not None else None))
            if not feat_dict:
                await interaction.response.send_message(
                    "No active feature found for this session. Use `/start-feature` or `/resume-feature` first.",
                    ephemeral=True,
                )
                return
            feature_name = feat_dict["name"]

        await interaction.response.send_message(
            f"Completing **`{feature_name}`** — Claude will review the work, write the summary, and close out the feature.",
            ephemeral=True,
        )
        prompt_cog = self.bot.cogs.get("ClaudePromptCog")
        if prompt_cog:
            queued = await prompt_cog.enqueue_feature_complete(
                interaction.channel, project_dir, feature_name, session_id, agent=agent,
            )
            if queued:
                try:
                    await interaction.edit_original_response(
                        content=f"Queued: Completing **`{feature_name}`** — will run when current work finishes.",
                    )
                except discord.HTTPException:
                    pass

    @captains_only()
    @app_commands.command(name="resume-session", description="Resume a CLI session from this machine in Discord")
    async def resume_session(self, interaction: discord.Interaction) -> None:
        project, project_dir, agent = self._resolve_project(interaction)
        if not project:
            await interaction.response.send_message("Use this command inside a project thread.", ephemeral=True)
            return

        sessions = self.bot.claude_runner.scan_cli_sessions(project_dir)
        if not sessions:
            await interaction.response.send_message(
                "No recent CLI sessions found for this project (checked last 24 hours).",
                ephemeral=True,
            )
            return

        # Annotate sessions with feature names if already linked
        _feat_dicts = _list_feature_dicts(project_dir)
        _session_to_feature = {}
        for fd in _feat_dicts:
            for sess in fd.get("sessions", []):
                sid = sess.get("session_id")
                if sid:
                    _session_to_feature[sid] = fd.get("name")
        for s in sessions:
            s.feature = _session_to_feature.get(s.session_id)

        view = SessionSelectView(sessions, project_dir, self.bot)
        await interaction.response.send_message(
            f"Found **{len(sessions)}** recent CLI session(s). Pick one to resume:",
            view=view,
            ephemeral=True,
        )

    @captains_only()
    @app_commands.command(name="discard-feature", description="Remove a feature from tracking and archive its docs")
    async def discard_feature(self, interaction: discord.Interaction) -> None:
        project, project_dir, agent = self._resolve_project(interaction)
        if not project:
            await interaction.response.send_message("Use this command inside a project thread.", ephemeral=True)
            return

        _feat_dicts = _list_feature_dicts(project_dir)
        features = [Feature.from_dict(f["name"], f) for f in _feat_dicts]
        if not features:
            await interaction.response.send_message("No features to discard.", ephemeral=True)
            return

        view = DiscardFeatureView(features, project_dir, self.bot)
        await interaction.response.send_message("Pick a feature to discard:", view=view, ephemeral=True)

    @captains_only()
    @app_commands.command(
        name="abandon-feature-sessions",
        description="Clear stale session locks on a feature so it can be resumed without a conflict",
    )
    async def abandon_feature_sessions(self, interaction: discord.Interaction) -> None:
        project, project_dir, agent = self._resolve_project(interaction)
        if not project:
            await interaction.response.send_message(
                "Use this command inside a project thread.", ephemeral=True
            )
            return

        from core.mcp_client import get_features as _get_features
        features = await _get_features(project_dir)
        features_with_sessions = [
            f for f in features
            if any(s.get("status") == "active" for s in f.get("sessions", []))
        ]

        if not features_with_sessions:
            await interaction.response.send_message(
                "No features with active sessions — nothing to abandon.",
                ephemeral=True,
            )
            return

        view = AbandonSessionsSelectView(features_with_sessions, project_dir, self.bot)
        await interaction.response.send_message(
            "Pick a feature to clear its active sessions:",
            view=view,
            ephemeral=True,
        )

    @captains_only()
    @app_commands.command(
        name="complete-suspended",
        description="Complete a suspended feature — Claude reviews the work and writes the summary",
    )
    async def complete_suspended(self, interaction: discord.Interaction) -> None:
        project, project_dir, agent = self._resolve_project(interaction)
        if not project:
            await interaction.response.send_message("Use this command inside a project thread.", ephemeral=True)
            return

        _feat_dicts = _list_feature_dicts(project_dir)
        suspended = [f for f in _feat_dicts if f.get("status") == "suspended"]

        if not suspended:
            await interaction.response.send_message("No suspended features found.", ephemeral=True)
            return

        view = SuspendedFeatureView(suspended, project_dir, self.bot)
        await interaction.response.send_message(
            "Pick a suspended feature to complete:", view=view, ephemeral=True
        )

    @captains_only()
    @app_commands.command(
        name="complete-all-suspended",
        description="Complete every suspended feature in sequence — Claude reviews each and writes the summary",
    )
    async def complete_all_suspended(self, interaction: discord.Interaction) -> None:
        project, project_dir, agent = self._resolve_project(interaction)
        if not project:
            await interaction.response.send_message("Use this command inside a project thread.", ephemeral=True)
            return

        _feat_dicts = _list_feature_dicts(project_dir)
        suspended = [f for f in _feat_dicts if f.get("status") == "suspended"]

        if not suspended:
            await interaction.response.send_message("No suspended features found.", ephemeral=True)
            return

        names = [f["name"] for f in suspended]
        view = CompleteAllSuspendedView(suspended, project_dir, self.bot)
        await interaction.response.send_message(
            f"Complete **{len(suspended)}** suspended feature(s) in sequence?\n"
            + "\n".join(f"- `{n}`" for n in names),
            view=view,
            ephemeral=True,
        )

    @captains_only()
    @app_commands.command(
        name="repair-project",
        description="Diagnose and fix wonky feature state (stale sessions, multiple active features, etc.)",
    )
    async def repair_project(self, interaction: discord.Interaction) -> None:
        project, project_dir, agent = self._resolve_project(interaction)
        if not project:
            await interaction.response.send_message("Use this command inside a project thread.", ephemeral=True)
            return

        issues = _scan_and_autofix_project(project_dir)
        # Agents legitimately run their features concurrently: never count (or offer to
        # suspend) a feature held by an active agent. No-op for projects without agents.
        _agent_held = await agent_held_features(project_dir)
        if _agent_held:
            issues["multiple_active"] = [
                f for f in issues["multiple_active"] if f.get("name") not in _agent_held]

        auto_fixed_block = ""
        if issues["auto_fixed"]:
            auto_fixed_block = "**Auto-fixed:**\n" + "\n".join(f"- {msg}" for msg in issues["auto_fixed"]) + "\n\n"

        if len(issues["multiple_active"]) > 1:
            names = [f["name"] for f in issues["multiple_active"]]
            view = RepairActiveFeatureView(issues["multiple_active"], project_dir, self.bot)
            await interaction.response.send_message(
                f"{auto_fixed_block}**Found {len(names)} features active simultaneously** — only one can be active at a time:\n"
                + "\n".join(f"- `{n}`" for n in names)
                + "\n\nPick which one to keep active (the rest will be suspended):",
                view=view,
                ephemeral=True,
            )
            return

        if issues["auto_fixed"]:
            await interaction.response.send_message(
                "**Repair complete.**\n" + "\n".join(f"- {msg}" for msg in issues["auto_fixed"]),
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                "No issues found — project state looks healthy.", ephemeral=True
            )

    @app_commands.command(name="list-features", description="List all features for this project")
    @captains_only()
    async def list_features(self, interaction: discord.Interaction) -> None:
        project, project_dir, agent = self._resolve_project(interaction)
        if not project:
            await interaction.response.send_message("Use this command inside a project thread.", ephemeral=True)
            return

        _feat_dicts = _list_feature_dicts(project_dir)
        features = [Feature.from_dict(f["name"], f) for f in _feat_dicts]

        if not features:
            await interaction.response.send_message("No features yet. Use `/start-feature` to create one.")
            return

        # Holder annotations only matter once the project has agents (project-only output unchanged)
        has_agents = any(a.status == "active" for a in load_agents(project_dir))
        holders = await feature_holders(project_dir) if has_agents else {}
        lines = [f"**Features for `{project.name}`:**"]
        for f in features:
            marker = " <- active" if f.status == "active" else ""
            scope = f" (`{f.subdir}/`)" if f.subdir else ""
            held = f" - held by {holders[f.name]}" if f.name in holders else ""
            lines.append(f"- `{f.name}` [{f.status}]{scope}{marker}{held}")

        await interaction.response.send_message("\n".join(lines))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(FeaturesCog(bot))
