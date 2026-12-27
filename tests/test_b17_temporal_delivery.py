from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest


def test_runtime_trace_filter():
    from core.prompt_renderers import _build_runtime_prefix
    from core.prompt_request import RuntimeContext

    ctx = RuntimeContext(
        emotions="neutral (5.0 - moderate), happy (2.0 - low), disgust (0.1 - trace), fear (0.1 - trace)"
    )
    text = _build_runtime_prefix(ctx)
    assert "neutral (5.0 - moderate), happy (2.0 - low)" in text and "trace" not in text
    assert "trace" in ctx.emotions
    assert "emotions:" not in _build_runtime_prefix(
        RuntimeContext(emotions="angry (0.1 - trace)")
    )


def test_merge_cleans_each_message():
    from core.message_chain import _join_message_texts

    assert (
        _join_message_texts(
            [
                "[soft tone] Goodnight. [@Dec 27 2026, 04:38]",
                "[@202612270439] [calm] Bye.",
            ]
        )
        == "[soft tone] Goodnight.\n\n[calm] Bye."
    )


@pytest.mark.asyncio
async def test_vox_fallback_cleans_both_sources(monkeypatch):
    from plugins.vox_plugin.vox_plugin import VoxPlugin

    monkeypatch.setattr(
        "core.interface_path_utils.resolve_registered_interface_path", lambda p, **kw: p
    )
    instance = SimpleNamespace(
        refresh_config=lambda: None,
        _active_engine_name="disabled",
        _send_fallback=AsyncMock(),
    )
    for merged in [None, "[happy] Caption. [@Dec 27 2026, 04:38]"]:
        await VoxPlugin.speak(
            instance,
            "[soft tone] Goodnight. [@Dec 27 2026, 04:38]",
            merged_text=merged,
            allow_fallback=True,
            interface_path="telegram_bot/test",
        )
        assert instance._send_fallback.await_args.args[0] == (
            "[happy] Caption." if merged else "[soft tone] Goodnight."
        )


def test_no_explicit_expiry_uses_future_start():
    from core.soul.models import situational_note_from_extraction

    now = datetime(2026, 12, 27, tzinfo=timezone.utc)
    start = now + timedelta(days=5)
    note = situational_note_from_extraction(
        note_type="EVENT", subject="event", summary="plan", now=now, valid_from=start
    )
    assert note.valid_until == start + timedelta(days=1)
    assert (
        not note.is_active(now)
        and note.is_active(start)
        and not note.is_active(note.valid_until)
    )
