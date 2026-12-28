"""Feature gate dropdown: fuzzy 'Search features...' option."""
import pytest
from unittest.mock import AsyncMock, MagicMock

from discord_cogs import claude_prompt as cp
from models.feature import Feature


def _gate(tmp_path):
    feats = [Feature(name=n) for n in ("queue-order", "reply-to-prompt", "audio-prompts", "Bugs & Fixes")]
    return cp.FeatureGateSelect(feats, tmp_path, MagicMock())


def test_gate_offers_search_option_within_discord_limit(tmp_path):
    gate = _gate(tmp_path)
    values = [o.value for o in gate.options]
    assert "__search__" in values and "__new__" in values
    assert len(values) <= 25


@pytest.mark.asyncio
async def test_search_modal_shows_fuzzy_matches_and_selecting_applies_it(tmp_path):
    gate = _gate(tmp_path)
    view = cp.FeatureGateView([], tmp_path, MagicMock())
    view.clear_items()
    view.add_item(gate)
    modal = cp.FeatureSearchModal(gate)
    modal.query_input._value = "queu"
    inter = MagicMock()
    inter.response.edit_message = AsyncMock()

    await modal.on_submit(inter)

    shown = inter.response.edit_message.await_args.kwargs["view"]
    results = shown.children[0]
    assert [o.value for o in results.options][0] == "queue-order"

    inter2 = MagicMock()
    inter2.response.edit_message = AsyncMock()
    await gate.apply_choice(inter2, "queue-order")
    assert gate.selected_feature.name == "queue-order"
    assert gate.event.is_set()
