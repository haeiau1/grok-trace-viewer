"""Self-test for U6: nested child exports (d/D/y) — Coder A."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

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


def _parent_updates_with_spawn(
    child_ids: list[str],
    *,
    second_turn_child: str | None = None,
    pre_prompt_child: str | None = None,
):
    """One completed parent turn that spawns child_ids; optional second turn / pre-prompt."""
    updates: list[dict] = []
    # Pre-prompt spawn (prompt_index = -1) — only on full-chat mother children/
    if pre_prompt_child:
        updates.extend(
            [
                {
                    "sessionUpdate": "subagent_spawned",
                    "subagent_id": pre_prompt_child,
                    "parent_session_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                    "parent_prompt_id": "pre-prompt",
                    "child_session_id": pre_prompt_child,
                    "subagent_type": "explore",
                    "description": "Pre-prompt scout",
                    "model": "v9",
                },
                {
                    "sessionUpdate": "subagent_finished",
                    "subagent_id": pre_prompt_child,
                    "child_session_id": pre_prompt_child,
                    "status": "completed",
                    "duration_ms": 100,
                    "tool_calls": 1,
                    "output": "pre done",
                },
            ]
        )
    updates.extend(
        [
            {
                "sessionUpdate": "user_message_chunk",
                "content": {"type": "text", "text": "Please scout the codebase"},
            },
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "Spawning scouts…"},
            },
        ]
    )
    for i, cid in enumerate(child_ids):
        updates.append(
            {
                "sessionUpdate": "subagent_spawned",
                "subagent_id": cid,
                "parent_session_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                "parent_prompt_id": "prompt-1",
                "child_session_id": cid,
                "subagent_type": "general-purpose" if i == 0 else "explore",
                "description": f"Scout {cid[:4]}",
                "model": "v9",
            }
        )
        updates.append(
            {
                "sessionUpdate": "subagent_finished",
                "subagent_id": cid,
                "child_session_id": cid,
                "status": "completed",
                "duration_ms": 1000 + i,
                "tool_calls": 2,
                "output": f"done {cid[:4]}",
            }
        )
    updates.append({"sessionUpdate": "turn_completed"})
    if second_turn_child:
        updates.extend(
            [
                {
                    "sessionUpdate": "user_message_chunk",
                    "content": {"type": "text", "text": "Second prompt"},
                },
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "Another spawn"},
                },
                {
                    "sessionUpdate": "subagent_spawned",
                    "subagent_id": second_turn_child,
                    "parent_session_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                    "parent_prompt_id": "prompt-2",
                    "child_session_id": second_turn_child,
                    "subagent_type": "explore",
                    "description": "Turn2 child",
                },
                {
                    "sessionUpdate": "subagent_finished",
                    "subagent_id": second_turn_child,
                    "child_session_id": second_turn_child,
                    "status": "completed",
                    "duration_ms": 500,
                    "tool_calls": 1,
                    "output": "t2 done",
                },
                {"sessionUpdate": "turn_completed"},
            ]
        )
    return updates


def _child_updates(text: str = "Child did work"):
    return [
        {
            "sessionUpdate": "user_message_chunk",
            "content": {"type": "text", "text": "Child task: explore"},
        },
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": text},
        },
        {"sessionUpdate": "turn_completed"},
    ]


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="u6-export-"))
    export_root = tmp / "exports"
    export_root.mkdir()
    core.SESSIONS_DIR = tmp / "sessions"
    core.SESSIONS_DIR.mkdir()
    core.TURN_EXPORT_DIR = export_root
    core.invalidate_spawn_edge_cache()

    cwd_m = "%2Ftmp%2Fmainproj"
    cwd_c = "%2Ftmp%2Fchildwt"  # different cwd_key
    M = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    C1 = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    C2 = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    C_MISSING = "dddddddd-dddd-dddd-dddd-dddddddddddd"
    C_T2 = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
    C_PRE = "11111111-1111-1111-1111-111111111111"  # pre-prompt / unassigned
    M_SOLO = "ffffffff-ffff-ffff-ffff-ffffffffffff"

    # Parent with two children on turn 0; one missing-on-disk; turn-2 child; pre-prompt
    parent_dir = _write_sess(
        core.SESSIONS_DIR,
        cwd_m,
        M,
        {
            "generated_title": "Parent Main",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-05T00:00:00Z",
            "info": {"cwd": "/tmp/mainproj"},
        },
        updates=_parent_updates_with_spawn(
            [C1, C_MISSING], second_turn_child=C_T2, pre_prompt_child=C_PRE
        ),
    )
    # C1 lives on a *different* cwd_key than parent
    _write_sess(
        core.SESSIONS_DIR,
        cwd_c,
        C1,
        {
            "generated_title": "Child C1",
            "session_kind": "subagent",
            "created_at": "2026-01-02T00:00:00Z",
            "updated_at": "2026-01-02T01:00:00Z",
            "info": {"cwd": "/tmp/childwt"},
        },
        updates=_child_updates("C1 found README"),
    )
    # C_MISSING intentionally absent
    # C_T2 present (same cwd as parent)
    _write_sess(
        core.SESSIONS_DIR,
        cwd_m,
        C_T2,
        {
            "generated_title": "Child T2",
            "session_kind": "subagent",
            "created_at": "2026-01-03T00:00:00Z",
            "updated_at": "2026-01-03T01:00:00Z",
            "info": {"cwd": "/tmp/mainproj"},
        },
        updates=_child_updates("T2 work"),
    )
    # Pre-prompt / unassigned child (present on disk)
    _write_sess(
        core.SESSIONS_DIR,
        cwd_m,
        C_PRE,
        {
            "generated_title": "Child Pre",
            "session_kind": "subagent",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:30:00Z",
            "info": {"cwd": "/tmp/mainproj"},
        },
        updates=_child_updates("UNIQUE_PRE pre-prompt work"),
    )
    # Solo parent (no children)
    solo_dir = _write_sess(
        core.SESSIONS_DIR,
        cwd_m,
        M_SOLO,
        {
            "generated_title": "Solo",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
            "info": {"cwd": "/tmp/mainproj"},
        },
        updates=[
            {
                "sessionUpdate": "user_message_chunk",
                "content": {"type": "text", "text": "Hello solo"},
            },
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "Hi"},
            },
            {"sessionUpdate": "turn_completed"},
        ],
    )

    core.invalidate_spawn_edge_cache()
    graph = core.build_session_graph()

    # --- children_for_prompt: strict window ---
    refs0 = core.children_for_prompt(parent_dir, 0, graph=graph, session_id=M)
    ids0 = {r.session_id for r in refs0}
    assert C1 in ids0, ids0
    assert C_MISSING in ids0, ids0
    assert C_T2 not in ids0, "turn-2 child must not appear on turn 0"
    assert C_PRE not in ids0, "pre-prompt child must not appear on turn 0"
    refs1 = core.children_for_prompt(parent_dir, 1, graph=graph, session_id=M)
    ids1 = {r.session_id for r in refs1}
    assert ids1 == {C_T2}, ids1
    refs_none = core.children_for_prompt(solo_dir, 0, graph=graph, session_id=M_SOLO)
    assert refs_none == []

    # Unassigned / pre-prompt helpers
    assigns = core.child_prompt_assignments(parent_dir)
    assert assigns.get(C_PRE) == -1, assigns
    assert assigns.get(C1) == 0, assigns
    unassigned = core.unassigned_children_for_session(
        parent_dir, graph=graph, session_id=M
    )
    un_ids = {r.session_id for r in unassigned}
    assert C_PRE in un_ids, un_ids
    assert C1 not in un_ids, un_ids

    # C1 ref should resolve path under different cwd
    c1_ref = next(r for r in refs0 if r.session_id == C1)
    assert c1_ref.path and C1 in c1_ref.path
    assert c1_ref.cwd_key == cwd_c or (c1_ref.path and cwd_c in c1_ref.path)

    # --- Single turn export (d) with children ---
    md_path = core.export_turn_to_file(
        parent_dir,
        0,
        session_id=M,
        session_title="Parent Main",
        require_complete=True,
        settle_seconds=0,
        include_children=True,
        graph=graph,
    )
    turn_dir = md_path.parent
    children_dir = turn_dir / "children"
    assert children_dir.is_dir(), f"expected children/ under {turn_dir}"
    assert (children_dir / "INDEX.md").is_file()
    child_folders = [p for p in children_dir.iterdir() if p.is_dir()]
    assert len(child_folders) >= 1, child_folders
    # At least one non-empty child markdown (C1 full-chat)
    md_texts = list(children_dir.rglob("*.md"))
    assert md_texts, "expected child markdown files"
    joined = "\n".join(p.read_text(encoding="utf-8") for p in md_texts)
    assert "C1 found README" in joined or "Child task" in joined or "README" in joined
    # Pre-prompt child must NOT appear on single-turn d
    turn_idx = (children_dir / "INDEX.md").read_text(encoding="utf-8")
    assert C_PRE[:8] not in turn_idx, turn_idx
    assert "UNIQUE_PRE" not in joined
    assert "unassigned" not in turn_idx.lower() or C_PRE[:8] not in turn_idx

    parent_md = md_path.read_text(encoding="utf-8")
    assert "## Child sessions" in parent_md, parent_md[:500]
    assert "children/" in parent_md

    # Missing child noted, not a hard failure
    skip_notes = list(children_dir.rglob("SKIPPED.md"))
    assert skip_notes, "missing child should leave SKIPPED.md"
    assert md_path.is_file(), "parent export must succeed despite missing child"

    # --- Solo parent: no children/ dir required ---
    solo_md = core.export_turn_to_file(
        solo_dir,
        0,
        session_id=M_SOLO,
        session_title="Solo",
        require_complete=True,
        settle_seconds=0,
        include_children=True,
        graph=graph,
    )
    assert not (solo_md.parent / "children").exists(), "no empty children/ for solo"
    assert "## Child sessions" not in solo_md.read_text(encoding="utf-8")

    # --- Full chat export (D) ---
    result = core.export_full_chat(
        parent_dir,
        session_id=M,
        session_title="Parent Main",
        require_complete=True,
        settle_seconds=0,
        include_children=True,
        graph=graph,
    )
    mother = Path(result["mother_dir"])
    assert (mother / "INDEX.md").is_file()
    index_text = (mother / "INDEX.md").read_text(encoding="utf-8")
    assert "## Child sessions" in index_text, index_text
    assert (mother / "children").is_dir()
    assert (mother / "children" / "INDEX.md").is_file()
    # Child content under mother
    mother_child_mds = list((mother / "children").rglob("*.md"))
    assert mother_child_mds
    body = "\n".join(p.read_text(encoding="utf-8") for p in mother_child_mds)
    assert "Child task" in body or "C1 found" in body or "T2 work" in body
    # Unassigned / pre-prompt child present on full-chat mother only
    c_idx_full = (mother / "children" / "INDEX.md").read_text(encoding="utf-8")
    assert C_PRE[:8] in c_idx_full or "Pre-prompt" in c_idx_full, c_idx_full
    assert "unassigned" in c_idx_full.lower() or "unassigned" in index_text.lower()
    assert "UNIQUE_PRE" in body or "Pre-prompt" in c_idx_full
    child_summary = result.get("children") or {}
    assert C_PRE in (child_summary.get("unassigned") or []), child_summary

    # Parent turn md under mother links to children
    turn_mds = [p for p in result["markdown_paths"]]
    assert turn_mds
    any_child_section = any(
        "## Child sessions" in Path(p).read_text(encoding="utf-8") for p in turn_mds
    )
    assert any_child_section, "at least one parent turn md should link children"
    # Turn-0 parent md should not claim the pre-prompt child as its own
    turn0_md = Path(turn_mds[0]).read_text(encoding="utf-8")
    assert C_PRE[:8] not in turn0_md

    # --- export_child_session_into missing ---
    miss_dest = export_root / "miss-child"
    miss_res = core.export_child_session_into(
        miss_dest, C_MISSING, require_complete=True, settle_seconds=0
    )
    assert miss_res.get("missing") is True
    assert miss_res.get("ok") is False
    assert (miss_dest / "SKIPPED.md").is_file()

    # --- export_child_session_into present (diff cwd) ---
    ok_dest = export_root / "ok-child"
    ok_res = core.export_child_session_into(
        ok_dest,
        C1,
        cwd_key=cwd_c,
        require_complete=True,
        settle_seconds=0,
        include_children=False,
    )
    assert ok_res.get("ok") is True, ok_res
    assert ok_res.get("missing") is False
    assert (ok_dest / "INDEX.md").is_file() or list(ok_dest.rglob("*.md"))

    # --- Range export includes only in-range turn children (no unassigned) ---
    range_res = core.export_turn_range(
        parent_dir,
        0,
        0,
        session_id=M,
        session_title="Parent Main",
        require_complete=True,
        settle_seconds=0,
        include_children=True,
        graph=graph,
    )
    r_mother = Path(range_res["mother_dir"])
    r_index = (r_mother / "INDEX.md").read_text(encoding="utf-8")
    # Turn 0 children present; turn-2 child should not be required
    assert (r_mother / "children").is_dir()
    # C_T2 should not be in range-0-only children index (strict)
    c_idx = (r_mother / "children" / "INDEX.md").read_text(encoding="utf-8")
    assert C_T2[:8] not in c_idx, c_idx
    assert C1[:8] in c_idx or "Scout" in c_idx or "bbbbbbbb" in c_idx
    # Range does not attach unassigned / pre-prompt
    assert C_PRE[:8] not in c_idx, c_idx
    assert not (range_res.get("children") or {}).get("unassigned"), range_res.get(
        "children"
    )

    print("OK u6 nested exports")
    print(f"  tmp={tmp}")
    print(f"  single-turn children: {list(children_dir.iterdir())}")
    print(f"  full-chat mother: {mother.name}")
    print(f"  unassigned on full-chat: {child_summary.get('unassigned')}")


if __name__ == "__main__":
    main()
