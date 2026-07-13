"""Self-test for U5: timeline titles, chat markers, overview children (Coder A)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import grok_alt.core as core  # noqa: E402


def _write_sess(base: Path, cwd_key: str, sid: str, summary: dict, updates=None) -> Path:
    d = base / cwd_key / sid
    d.mkdir(parents=True)
    (d / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    if updates is not None:
        lines = [
            json.dumps(
                {
                    "timestamp": i + 1,
                    "method": "_x.ai/session/update",
                    "params": {"sessionId": sid, "update": u},
                }
            )
            for i, u in enumerate(updates)
        ]
        (d / "updates.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return d


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="u5-surface-"))
    core.SESSIONS_DIR = tmp
    core.invalidate_spawn_edge_cache()

    cwd_m = "%2Ftmp%2Fmainproj"
    cwd_c = "%2Ftmp%2Fchildwt"
    M = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    C1 = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    C2 = "cccccccc-cccc-cccc-cccc-cccccccccccc"

    parent_updates = [
        {
            "sessionUpdate": "user_message_chunk",
            "content": {"type": "text", "text": "Please scout the codebase"},
        },
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "Spawning scouts…"},
        },
        {
            "sessionUpdate": "subagent_spawned",
            "subagent_id": C1,
            "parent_session_id": M,
            "parent_prompt_id": "prompt-1",
            "child_session_id": C1,
            "subagent_type": "general-purpose",
            "description": "Scout C1",
            "model": "v9",
        },
        {
            "sessionUpdate": "subagent_spawned",
            "subagent_id": C2,
            "parent_session_id": M,
            "parent_prompt_id": "prompt-1",
            "child_session_id": C2,
            "subagent_type": "explore",
            "description": "Scout C2",
        },
        {
            "sessionUpdate": "subagent_finished",
            "subagent_id": C1,
            "child_session_id": C1,
            "status": "completed",
            "duration_ms": 2000,
            "tool_calls": 4,
            "output": "C1 found README",
        },
        {
            "sessionUpdate": "subagent_finished",
            "subagent_id": C2,
            "child_session_id": C2,
            "status": "completed",
            "duration_ms": 1500,
            "tool_calls": 2,
            "output": "C2 found tests",
        },
        {"sessionUpdate": "turn_completed"},
    ]

    parent_dir = _write_sess(
        tmp,
        cwd_m,
        M,
        {
            "generated_title": "Main M",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-05T00:00:00Z",
            "info": {"cwd": "/tmp/mainproj", "id": M},
        },
        updates=parent_updates,
    )
    child1_dir = _write_sess(
        tmp,
        cwd_c,
        C1,
        {
            "session_kind": "subagent",
            "generated_title": "Child C1",
            "created_at": "2026-01-01T01:00:00Z",
            "updated_at": "2026-01-01T01:30:00Z",
            "info": {"cwd": "/tmp/childwt"},
        },
        updates=[
            {
                "sessionUpdate": "user_message_chunk",
                "content": {"type": "text", "text": "Scout task for C1"},
            },
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "C1 working…"},
            },
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "t1",
                "title": "read_file",
                "kind": "read",
            },
            {"sessionUpdate": "turn_completed"},
        ],
    )
    _write_sess(
        tmp,
        cwd_c,
        C2,
        {
            "session_kind": "subagent",
            "generated_title": "Child C2",
            "created_at": "2026-01-01T01:00:00Z",
            "updated_at": "2026-01-01T01:20:00Z",
            "info": {"cwd": "/tmp/childwt"},
        },
        updates=[
            {
                "sessionUpdate": "user_message_chunk",
                "content": {"type": "text", "text": "Scout task for C2"},
            },
            {"sessionUpdate": "turn_completed"},
        ],
    )

    # --- 1. categorize_update ---
    assert core.categorize_update("subagent_spawned") == "subagent"
    assert core.categorize_update("subagent_finished") == "subagent"
    assert core.categorize_update("subagent_spawned") != "phase"

    # --- 2. Timeline titles readable ---
    items = core.build_timeline(parent_dir, hide_phases=True)
    spawn_items = [it for it in items if it.get("kind") == "subagent_spawned"]
    finish_items = [it for it in items if it.get("kind") == "subagent_finished"]
    assert len(spawn_items) == 2, spawn_items
    assert len(finish_items) == 2, finish_items
    for it in spawn_items + finish_items:
        assert it.get("category") == "subagent", it
        title = it.get("title") or ""
        assert title not in ("subagent_spawned", "subagent_finished"), title
        assert "subagent" in title.lower() or "Scout" in title, title
    assert any("Scout C1" in (it.get("title") or "") for it in spawn_items)
    assert any("completed" in (it.get("title") or "") for it in finish_items)
    assert any("C1 found" in (it.get("detail") or "") for it in finish_items)
    print("OK timeline titles + category")

    # --- 3. list_child_refs + overview children match graph ---
    graph = core.build_session_graph()
    refs = core.list_child_refs_for_session(M, graph=graph)
    assert len(refs) == 2, refs
    ids = {r.session_id for r in refs}
    assert ids == {C1, C2}
    g_children = core.get_children(graph, M)
    assert len(g_children) == len(refs)

    ov_lines = core.build_overview_children_section(parent_dir, M, graph=graph)
    assert ov_lines, "expected children section lines"
    joined = "\n".join(ov_lines)
    assert "Children" in joined
    assert "bbbbbbbb" in joined and "cccccccc" in joined
    assert "Scout C1" in joined or "C1" in joined
    print("OK overview children section", len(ov_lines), "lines")

    # --- 4. iter_subagent_markers ---
    markers = core.iter_subagent_markers(parent_dir)
    assert len(markers) == 4, markers
    assert [m["kind"] for m in markers] == ["spawn", "spawn", "finish", "finish"]
    assert all(m.get("prompt_index") == 0 for m in markers)
    assert markers[0]["child_session_id"] == C1
    assert markers[0]["parent_prompt_id"] == "prompt-1"
    # message_offset present and non-decreasing with chat flush order
    assert all(isinstance(m.get("message_offset"), int) for m in markers)
    assert markers[0]["message_offset"] >= 0
    assert markers[1]["message_offset"] >= markers[0]["message_offset"]
    print("OK markers", len(markers), "offsets", [m["message_offset"] for m in markers])

    # --- 5. build_chat_view injects lightweight subagent blocks ---
    # Default: must NOT open child updates.jsonl (lazy)
    real_build = core.build_chat_view
    child_reads = {"n": 0}

    def tracking_resolve(session_id, cwd_key=None):
        p = core.resolve_session.__wrapped__(session_id, cwd_key) if hasattr(core.resolve_session, "__wrapped__") else None
        # Use real resolve
        result = None
        if not core.SESSIONS_DIR.exists():
            return None
        for cwd_dir in core.SESSIONS_DIR.iterdir():
            if not cwd_dir.is_dir():
                continue
            candidate = cwd_dir / session_id
            if candidate.is_dir():
                result = candidate
                break
        return result

    # Patch build_chat_view to count recursive child calls via embed path:
    # without env, resolve_session should not be needed for embed.
    os.environ.pop("GROK_ALT_EMBED_CHILD_CHATS", None)
    resolve_calls = []
    orig_resolve = core.resolve_session

    def counting_resolve(session_id, cwd_key=None):
        resolve_calls.append(session_id)
        return orig_resolve(session_id, cwd_key)

    with mock.patch.object(core, "resolve_session", side_effect=counting_resolve):
        msgs = core.build_chat_view(parent_dir, full_detail=True, embed_child_chats=False)

    sub_msgs = [m for m in msgs if m.get("role") == "subagent"]
    assert len(sub_msgs) == 4, [m.get("kind") for m in msgs]
    assert any(m.get("kind") == "spawn" and m.get("child_session_id") == C1 for m in sub_msgs)
    assert any(m.get("kind") == "finish" and "C1 found" in (m.get("text") or "") for m in sub_msgs)
    assert all(m.get("embedded") in (None, []) for m in sub_msgs)
    # Selecting parent must not resolve/read all children for embed by default
    assert resolve_calls == [], f"lazy violated: resolve called {resolve_calls}"
    # User prompt still present
    assert any(m.get("role") == "user" for m in msgs)
    print("OK chat lightweight markers (no child resolve)")

    # --- 6. Opt-in embed loads child chat once ---
    with mock.patch.object(core, "resolve_session", side_effect=counting_resolve):
        resolve_calls.clear()
        msgs_emb = core.build_chat_view(
            parent_dir, full_detail=True, embed_child_chats=True
        )
    sub_fin = [
        m
        for m in msgs_emb
        if m.get("role") == "subagent" and m.get("kind") == "finish"
    ]
    assert any(isinstance(m.get("embedded"), list) and m["embedded"] for m in sub_fin), sub_fin
    # Only finish embeds resolve children
    assert C1 in resolve_calls and C2 in resolve_calls
    print("OK embed path", resolve_calls)

    # Env flag works
    os.environ["GROK_ALT_EMBED_CHILD_CHATS"] = "1"
    try:
        msgs_env = core.build_chat_view(parent_dir, full_detail=False)
        assert any(
            m.get("role") == "subagent"
            and isinstance(m.get("embedded"), list)
            and m["embedded"]
            for m in msgs_env
        )
    finally:
        os.environ.pop("GROK_ALT_EMBED_CHILD_CHATS", None)
    print("OK GROK_ALT_EMBED_CHILD_CHATS env")

    # --- 7. phase-hide must not drop subagent timeline items ---
    items_hide = core.build_timeline(parent_dir, hide_phases=True)
    assert any(it.get("kind") == "subagent_spawned" for it in items_hide)
    print("OK phase-hide keeps subagent")

    # --- 8. Finish enrichment from prior spawn (desc/type omitted on finish) ---
    bare_finish_dir = _write_sess(
        tmp,
        cwd_m,
        "dddddddd-dddd-dddd-dddd-dddddddddddd",
        {
            "generated_title": "Bare finish parent",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-05T00:00:00Z",
            "info": {"cwd": "/tmp/mainproj"},
        },
        updates=[
            {
                "sessionUpdate": "user_message_chunk",
                "content": {"type": "text", "text": "go"},
            },
            {
                "sessionUpdate": "subagent_spawned",
                "subagent_id": C1,
                "child_session_id": C1,
                "subagent_type": "general-purpose",
                "description": "Scout C1",
            },
            {
                "sessionUpdate": "subagent_finished",
                "subagent_id": C1,
                "child_session_id": C1,
                "status": "completed",
                "duration_ms": 500,
                # intentionally no description / subagent_type
            },
        ],
    )
    bare_markers = core.iter_subagent_markers(bare_finish_dir)
    assert len(bare_markers) == 2
    fin_m = bare_markers[1]
    assert fin_m["kind"] == "finish"
    assert fin_m.get("description") == "Scout C1", fin_m
    assert fin_m.get("subagent_type") == "general-purpose", fin_m
    bare_msgs = core.build_chat_view(bare_finish_dir, embed_child_chats=False)
    bare_fin = [
        m
        for m in bare_msgs
        if m.get("role") == "subagent" and m.get("kind") == "finish"
    ]
    assert bare_fin and bare_fin[0].get("description") == "Scout C1", bare_fin
    assert "Scout C1" in (bare_fin[0].get("text") or ""), bare_fin[0]
    print("OK finish enrichment from spawn")

    # --- 9. Lazy expand contract (core side): 0 resolve on parent select ---
    # TUI expand is interactive; core path must stay lazy. Two children →
    # build_chat_view(parent) never resolve_session; optional single-child
    # resolve only when explicitly requesting embed for that finish.
    resolve_calls.clear()
    with mock.patch.object(core, "resolve_session", side_effect=counting_resolve):
        _ = core.build_chat_view(parent_dir, embed_child_chats=False)
    assert resolve_calls == [], resolve_calls
    # Simulating expand-one: resolve only that child when loading its chat
    with mock.patch.object(core, "resolve_session", side_effect=counting_resolve):
        resolve_calls.clear()
        _ = core.build_chat_view(child1_dir, embed_child_chats=False)
    # Child build does not resolve further children in this fixture
    print("OK lazy contract (parent 0 resolves; expand path loads one child dir)")

    print("\nALL U5 ACCEPTANCE CHECKS PASSED")
    print(f"fixture: {tmp}")


if __name__ == "__main__":
    main()
