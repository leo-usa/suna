from collections import deque

from core.agents.pipeline.stateless.state import (
    MAX_LOADED_IMAGES_IN_CONTEXT,
    RunState,
    _is_active_loaded_image,
    _omit_loaded_image_message,
)


def _loaded(path: str, url: str = "https://example.com/x.png") -> dict:
    return {
        "role": "user",
        "message_id": f"id-{path}",
        "_db_type": "image_context",
        "_image_kind": "loaded_image",
        "content": [
            {"type": "text", "text": f"[Image loaded from '{path}']"},
            {"type": "image_url", "image_url": {"url": url}},
        ],
    }


def test_omit_loaded_image_keeps_path_stub():
    omitted = _omit_loaded_image_message(_loaded("out/h_0.0.png"))
    assert not _is_active_loaded_image(omitted)
    text = omitted["content"][0]["text"]
    assert "out/h_0.0.png" in text
    assert "omitted to save tokens" in text


def test_prune_keeps_only_latest_n_with_pixels():
    state = RunState.__new__(RunState)
    state._messages = deque(
        [
            {"role": "user", "content": "start"},
            _loaded("out/a.png"),
            {"role": "assistant", "content": "ok"},
            _loaded("out/b.png"),
            _loaded("out/c.png"),
            _loaded("out/d.png"),
        ]
    )

    pruned = state.prune_loaded_images(keep_latest=2)
    assert len(pruned) == 2
    assert pruned == ["id-out/a.png", "id-out/b.png"]

    active = [m for m in state._messages if _is_active_loaded_image(m)]
    assert len(active) == 2
    assert "out/c.png" in active[0]["content"][0]["text"]
    assert "out/d.png" in active[1]["content"][0]["text"]

    # Earlier frames became text stubs but stay in history for continuity.
    stubs = [
        m
        for m in state._messages
        if isinstance(m.get("content"), list)
        and m["content"]
        and "omitted to save tokens" in str(m["content"][0].get("text", ""))
    ]
    assert len(stubs) == 2


def test_loaded_image_ids_beyond_keep_does_not_mutate_history():
    """Mid-run omit must not rewrite already-sent images (prompt-cache prefix)."""
    state = RunState.__new__(RunState)
    state._messages = deque(
        [
            _loaded("out/a.png"),
            _loaded("out/b.png"),
            _loaded("out/c.png"),
            _loaded("out/d.png"),
        ]
    )
    before = [m["content"] for m in state._messages]

    ids = state.loaded_image_ids_beyond_keep(keep_latest=2)
    assert ids == ["id-out/a.png", "id-out/b.png"]
    assert [m["content"] for m in state._messages] == before
    assert all(_is_active_loaded_image(m) for m in state._messages)


def test_default_cap_matches_constant():
    assert MAX_LOADED_IMAGES_IN_CONTEXT == 3


def test_computer_screenshots_are_not_treated_as_loaded_images():
    screen = {
        "role": "user",
        "content": [
            {"type": "text", "text": "Current Mac screen"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,xx"}},
        ],
    }
    assert not _is_active_loaded_image(screen)
