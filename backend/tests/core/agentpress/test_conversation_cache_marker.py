from core.agentpress.prompt_caching import add_cache_control, mark_stable_conversation_prefix


def _marked(message):
    content = message.get("content")
    if isinstance(content, list):
        if any(isinstance(block, dict) and block.get("cache_control") for block in content):
            return True
    for tc in message.get("tool_calls") or []:
        if isinstance(tc, dict) and tc.get("cache_control"):
            return True
    return False


def test_first_turn_has_no_second_marker():
    messages = [
        {"role": "system", "content": "You are Dobby."},
        {"role": "user", "content": "Hello"},
    ]
    assert mark_stable_conversation_prefix(messages) is messages


def test_new_user_message_stays_after_the_marker():
    messages = [
        {"role": "system", "content": "You are Dobby."},
        {"role": "user", "content": "Make a file"},
        {"role": "assistant", "content": "Done."},
        {"role": "user", "content": "Now change it"},
    ]
    marked = mark_stable_conversation_prefix(messages)
    assert _marked(marked[2])
    assert not _marked(marked[3])
    assert marked[3]["content"] == "Now change it"


def test_trailing_tool_results_stay_after_the_marker():
    messages = [
        {"role": "system", "content": "You are Dobby."},
        {"role": "user", "content": "Click the button"},
        {"role": "assistant", "content": "Clicking."},
        {"role": "tool", "tool_call_id": "t1", "content": "old screenshot"},
        {"role": "tool", "tool_call_id": "t2", "content": "new screenshot"},
    ]
    marked = mark_stable_conversation_prefix(messages)
    assert _marked(marked[2])
    assert not _marked(marked[3])
    assert not _marked(marked[4])


def test_tool_call_only_assistant_puts_cache_on_last_tool_call():
    """LiteLLM strips empty text+cache_control; breakpoint must live on tool_calls."""
    marked = add_cache_control({
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": "t1", "type": "function", "function": {"name": "x", "arguments": "{}"}},
            {"id": "t2", "type": "function", "function": {"name": "y", "arguments": "{}"}},
        ],
    })
    assert marked["content"] is None
    assert "cache_control" not in marked["tool_calls"][0]
    assert marked["tool_calls"][1]["cache_control"] == {"type": "ephemeral"}


def test_marker_on_tool_call_assistant_before_new_user_turn():
    messages = [
        {"role": "system", "content": "You are Dobby."},
        {"role": "user", "content": "Edit the bulb"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "t1", "type": "function", "function": {"name": "ask", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": "t1", "content": "Awaiting user response..."},
        {"role": "user", "content": "Okay, revise the bulb"},
    ]
    marked = mark_stable_conversation_prefix(messages)
    assert _marked(marked[2])
    assert marked[2]["tool_calls"][-1]["cache_control"] == {"type": "ephemeral"}
    assert not _marked(marked[3])
    assert not _marked(marked[4])


def test_assistant_with_text_and_tool_calls_marks_last_tool_call():
    marked = add_cache_control({
        "role": "assistant",
        "content": "Working on it.",
        "tool_calls": [
            {"id": "t1", "type": "function", "function": {"name": "edit_file", "arguments": "{}"}},
        ],
    })
    # Breakpoint after toolUse so the call stays inside the cached prefix.
    assert marked["tool_calls"][0]["cache_control"] == {"type": "ephemeral"}
    assert marked["content"] == "Working on it."
