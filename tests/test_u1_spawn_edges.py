"""Self-test for U1: session enrichment + SpawnEdgeIndex (no TUI)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

# worktree root on path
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
                    "timestamp": 1,
                    "method": "_x.ai/session/update",
                    "params": {"sessionId": sid, "update": u},
                }
            )
            for u in updates
        ]
        (d / "updates.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return d


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="u1-spawn-"))
    core.SESSIONS_DIR = tmp
    core.invalidate_spawn_edge_cache()

    cwd_key = "%2Ftmp%2Fproj"
    parent_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    child1 = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    child2 = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    orphan = "dddddddd-dddd-dddd-dddd-dddddddddddd"
    resume = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"

    _write_sess(
        tmp,
        cwd_key,
        parent_id,
        {
            "generated_title": "Parent main",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-02T00:00:00Z",
            "info": {"cwd": "/tmp/proj"},
        },
        updates=[
            {
                "sessionUpdate": "subagent_spawned",
                "subagent_id": child1,
                "parent_session_id": parent_id,
                "parent_prompt_id": "prompt-1",
                "child_session_id": child1,
                "subagent_type": "general-purpose",
                "description": "Scout A",
                "model": "v9",
            },
            {
                "sessionUpdate": "subagent_finished",
                "subagent_id": child1,
                "child_session_id": child1,
                "status": "completed",
                "duration_ms": 1000,
                "tool_calls": 2,
                "output": "x" * 300,
            },
            {
                "sessionUpdate": "subagent_spawned",
                "subagent_id": child2,
                "parent_session_id": parent_id,
                "parent_prompt_id": "prompt-2",
                "child_session_id": child2,
                "subagent_type": "explore",
                "description": "Scout B",
                "model": "v9",
            },
        ],
    )
    _write_sess(
        tmp,
        cwd_key,
        child1,
        {
            "session_kind": "subagent",
            "generated_title": "Child 1",
            "created_at": "2026-01-01T01:00:00Z",
            "updated_at": "2026-01-01T01:30:00Z",
        },
    )
    _write_sess(
        tmp,
        cwd_key,
        child2,
        {
            "session_kind": "subagent",
            "generated_title": "Child 2",
            "created_at": "2026-01-01T02:00:00Z",
            "updated_at": "2026-01-01T02:30:00Z",
        },
    )
    _write_sess(
        tmp,
        cwd_key,
        orphan,
        {
            "session_kind": "subagent",
            "generated_title": "Orphan",
            "created_at": "2026-01-01T03:00:00Z",
            "updated_at": "2026-01-01T03:30:00Z",
        },
    )
    _write_sess(
        tmp,
        cwd_key,
        resume,
        {
            "session_kind": "subagent_resume",
            "parent_session_id": child1,
            "fork_parent_prompt_id": "fp1",
            "fork_context_source": "resumed",
            "generated_title": "Resume",
            "created_at": "2026-01-01T04:00:00Z",
            "updated_at": "2026-01-01T04:30:00Z",
        },
    )

    full = core.list_sessions()
    light = core.list_sessions_light()
    assert len(full) == 5 and len(light) == 5
    by_id = {s["id"]: s for s in full}
    assert by_id[child1]["is_child_kind"] is True
    assert by_id[resume]["parent_session_id"] == child1
    assert by_id[parent_id]["is_child_kind"] is False
    assert all(s["updates_count"] == 0 for s in light)

    edges = core.collect_spawn_edges(force=True)
    assert parent_id in edges
    kids = {e["child_session_id"] for e in edges[parent_id]}
    assert child1 in kids and child2 in kids
    e1 = next(e for e in edges[parent_id] if e["child_session_id"] == child1)
    assert e1["status"] == "completed" and e1["duration_ms"] == 1000
    assert e1["output_preview"] and e1["output_preview"].endswith("…")

    edges2 = core.collect_spawn_edges()
    assert core._SPAWN_EDGE_INDEX.last_build_cache_hit is True
    assert core._SPAWN_EDGE_INDEX.last_files_read == 0
    assert edges2 == edges

    edges3 = core.collect_spawn_edges(force=True)
    assert core._SPAWN_EDGE_INDEX.last_build_cache_hit is False

    up = tmp / cwd_key / parent_id / "updates.jsonl"
    os.utime(up, None)
    time.sleep(0.01)
    os.utime(up, None)
    core.collect_spawn_edges()
    assert core._SPAWN_EDGE_INDEX.last_build_cache_hit is False

    idx = core.SpawnEdgeIndex()
    idx.build(full, force=True)
    assert len(idx.get(parent_id)) == 2
    assert isinstance(idx.mtime_map, dict)

    core.invalidate_spawn_edge_cache()
    assert core._SPAWN_EDGE_INDEX._built is False

    assert "subagent" in core.CHILD_SESSION_KINDS

    # --- residual hygiene: dedupe, finished-only, empty→None, coerce/preview ---
    core.invalidate_spawn_edge_cache()
    tmp2 = Path(tempfile.mkdtemp(prefix="u1-spawn-res-"))
    core.SESSIONS_DIR = tmp2
    cwd_key2 = "%2Ftmp%2Fres"
    parent2 = "11111111-1111-1111-1111-111111111111"
    dup_child = "22222222-2222-2222-2222-222222222222"
    fin_only = "33333333-3333-3333-3333-333333333333"
    empty_kind = "44444444-4444-4444-4444-444444444444"

    _write_sess(
        tmp2,
        cwd_key2,
        parent2,
        {
            "generated_title": "Parent residual",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-02T00:00:00Z",
            "info": {"cwd": "/tmp/res"},
        },
        updates=[
            # Duplicate spawn rows for same child → one edge
            {
                "sessionUpdate": "subagent_spawned",
                "subagent_id": dup_child,
                "parent_session_id": parent2,
                "parent_prompt_id": "p-a",
                "child_session_id": dup_child,
                "subagent_type": "general-purpose",
                "description": "First",
                "model": "v9",
            },
            {
                "sessionUpdate": "subagent_spawned",
                "subagent_id": dup_child,
                "parent_session_id": parent2,
                "parent_prompt_id": "p-b",
                "child_session_id": dup_child,
                "subagent_type": "explore",
                "description": "Second",
                "model": "v10",
            },
            # Finished without prior spawn
            {
                "sessionUpdate": "subagent_finished",
                "subagent_id": fin_only,
                "child_session_id": fin_only,
                "parent_session_id": parent2,
                "status": "completed",
                "duration_ms": 1500.7,
                "tool_calls": 3.0,
                "output": "  line1\nline2  ",
            },
        ],
    )
    _write_sess(
        tmp2,
        cwd_key2,
        empty_kind,
        {
            "session_kind": "",
            "parent_session_id": "",
            "fork_parent_prompt_id": "",
            "fork_context_source": "",
            "generated_title": "Empty kind",
            "created_at": "2026-01-01T05:00:00Z",
            "updated_at": "2026-01-01T05:30:00Z",
        },
    )

    sessions2 = core.list_sessions_light()
    by_id2 = {s["id"]: s for s in sessions2}
    assert by_id2[empty_kind]["session_kind"] is None
    assert by_id2[empty_kind]["parent_session_id"] is None
    assert by_id2[empty_kind]["fork_parent_prompt_id"] is None
    assert by_id2[empty_kind]["fork_context_source"] is None
    assert by_id2[empty_kind]["is_child_kind"] is False

    idx2 = core.SpawnEdgeIndex()
    idx2.build(sessions2, force=True)
    parent_edges = idx2.get(parent2)
    assert len(parent_edges) == 2  # deduped spawn + finished-only
    kids2 = {e["child_session_id"]: e for e in parent_edges}
    assert dup_child in kids2 and fin_only in kids2
    assert kids2[dup_child]["description"] == "Second"  # last non-null wins
    assert kids2[dup_child]["parent_prompt_id"] == "p-b"
    fo = kids2[fin_only]
    assert fo["status"] == "completed"
    assert fo["duration_ms"] == 1500
    assert fo["tool_calls"] == 3
    assert fo["output_preview"] == "line1 line2"
    assert "\n" not in (fo["output_preview"] or "")

    d1 = idx2.as_dict()
    d2 = idx2.as_dict()
    assert d1 is d2  # stable cached object until rebuild

    # Flat sessionUpdate row tolerance
    flat = core._extract_session_update(
        {"sessionUpdate": "subagent_spawned", "child_session_id": "x"}
    )
    assert flat is not None and flat.get("sessionUpdate") == "subagent_spawned"

    print("test_u1_spawn_edges: PASS")


if __name__ == "__main__":
    main()
