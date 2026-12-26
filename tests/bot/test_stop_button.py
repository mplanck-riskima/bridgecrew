"""Stop button: Stop -> Stopping... -> Stopped once the process has ended."""
import pytest
from unittest.mock import AsyncMock, MagicMock

from core.discord_streamer import DiscordStreamer, StopView


@pytest.mark.asyncio
async def test_cancelled_after_stop_click_resolves_to_stopped():
    streamer = DiscordStreamer(MagicMock(), on_cancel=lambda: True)
    streamer._stop_view = StopView(lambda: True)
    streamer._stop_view.stopping = True  # as set by the button callback
    streamer.current_message = MagicMock(edit=AsyncMock())
    streamer.all_messages = [streamer.current_message]

    await streamer.send_cancelled()

    view = streamer.current_message.edit.await_args.kwargs["view"]
    assert view.stop_button.label == "Stopped"
    assert view.stop_button.disabled


@pytest.mark.asyncio
async def test_cancelled_without_stop_click_removes_button():
    streamer = DiscordStreamer(MagicMock(), on_cancel=lambda: True)
    streamer._stop_view = StopView(lambda: True)
    streamer.current_message = MagicMock(edit=AsyncMock())
    streamer.all_messages = [streamer.current_message]

    await streamer.send_cancelled()

    assert streamer.current_message.edit.await_args.kwargs["view"] is None
