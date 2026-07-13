"""Self-test for U2: SessionGraph + SessionChildRef (no TUI)."""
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
    tmp = Path(tempfile.mkdtemp(prefix="u2-graph-"))
    core.SESSIONS_DIR = tmp
    core.invalidate_spawn_edge_cache()

    # --- Acceptance 1: M → C1 spawn, C2 resume parent=C1 ---
    cwd_m = "%2Ftmp%2Fmainproj"
    cwd_other = "%2Ftmp%2Fother"  # acceptance 2: different cwd_key
    M = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    C1 = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    C2 = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    M2 = "dddddddd-dddd-dddd-dddd-dddddddddddd"  # main with 0 children
    orphan = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"

    _write_sess(
        tmp,
        cwd_m,
        M,
        {
            "generated_title": "Main M",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-05T00:00:00Z",
            "info": {"cwd": "/tmp/mainproj"},
        },
        updates=[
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
                "sessionUpdate": "subagent_finished",
                "subagent_id": C1,
                "child_session_id": C1,
                "status": "completed",
                "duration_ms": 2000,
                "tool_calls": 4,
                "output": "done",
            },
        ],
    )
    # C1 under different cwd_key than M (acceptance 2)
    _write_sess(
        tmp,
        cwd_other,
        C1,
        {
            "session_kind": "subagent",
            "generated_title": "Child C1",
            "created_at": "2026-01-01T01:00:00Z",
            "updated_at": "2026-01-01T01:30:00Z",
            "info": {"cwd": "/tmp/other"},
        },
    )
    _write_sess(
        tmp,
        cwd_other,
        C2,
        {
            "session_kind": "subagent_resume",
            "parent_session_id": C1,
            "generated_title": "Resume C2",
            "created_at": "2026-01-01T02:00:00Z",
            "updated_at": "2026-01-01T02:30:00Z",
        },
    )
    _write_sess(
        tmp,
        cwd_m,
        M2,
        {
            "generated_title": "Lonely main",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-03T00:00:00Z",
            "info": {"cwd": "/tmp/mainproj"},
        },
    )
    _write_sess(
        tmp,
        cwd_m,
        orphan,
        {
            "session_kind": "subagent",
            "generated_title": "Orphan child",
            "created_at": "2026-01-01T03:00:00Z",
            "updated_at": "2026-01-01T03:30:00Z",
        },
    )

    sessions = core.list_sessions()
    graph = core.build_session_graph(sessions)

    # Types
    assert isinstance(graph, core.SessionGraph)
    assert all(isinstance(r, core.SessionChildRef) for refs in graph.children_by_parent.values() for r in refs)

    # Roots: M and M2 only (not C1, C2, orphan)
    root_ids = {r["id"] for r in graph.roots}
    assert root_ids == {M, M2}, root_ids
    assert C1 not in root_ids and C2 not in root_ids and orphan not in root_ids

    # get_children(M) has C1; recursive has C2
    kids_m = core.get_children(graph, M)
    kid_ids = [k.session_id for k in kids_m]
    assert C1 in kid_ids, kid_ids
    assert C2 not in kid_ids  # immediate only
    rec = core.get_children(graph, M, recursive=True)
    rec_ids = [k.session_id for k in rec]
    assert C1 in rec_ids and C2 in rec_ids, rec_ids

    # resolve_root(C2) == M
    assert core.resolve_root_session_id(graph, C2) == M
    assert core.resolve_root_session_id(graph, C1) == M
    assert core.resolve_root_session_id(graph, M) == M
    assert core.resolve_root_session_id(graph, M2) == M2

    # immediate_parent_id for drill-down
    c1_ref = next(k for k in kids_m if k.session_id == C1)
    assert c1_ref.immediate_parent_id == M
    assert c1_ref.edge_source in ("spawn", "both")
    assert c1_ref.status == "completed"
    assert c1_ref.cwd_key == cwd_other  # different cwd still attached
    c2_refs = core.get_children(graph, C1)
    assert len(c2_refs) == 1 and c2_refs[0].session_id == C2
    assert c2_refs[0].immediate_parent_id == C1
    assert c2_refs[0].edge_source in ("summary_parent", "both")

    # Acceptance 3: mains with 0 children still roots
    assert M2 in root_ids
    assert graph.child_count.get(M2, 0) == 0

    # Acceptance 5: descendant_count
    assert graph.descendant_count[M] == 2, graph.descendant_count
    assert graph.descendant_count.get(C1, 0) == 1
    assert graph.descendant_count.get(M2, 0) == 0

    # Orphans
    orphan_ids = {o["id"] for o in graph.orphans}
    assert orphan in orphan_ids
    assert C1 not in orphan_ids

    # parent_by_child
    assert graph.parent_by_child[C1] == M
    assert graph.parent_by_child[C2] == C1

    # list_sessions_rooted
    roots2, g2 = core.list_sessions_rooted(sessions)
    assert {r["id"] for r in roots2} == root_ids
    assert isinstance(g2, core.SessionGraph)

    # show_all
    g_all = core.build_session_graph(sessions, show_all=True)
    assert len(g_all.roots) == len(sessions)

    # --- Acceptance 4: cycles broken deterministically ---
    # Synthetic in-memory graph: A->B->C->A via candidates
    A, B, C = "a-cycle-aaa", "b-cycle-bbb", "c-cycle-ccc"
    fake = [
        {"id": A, "title": "A", "session_kind": None, "is_child_kind": False, "updated_at": "3"},
        {"id": B, "title": "B", "session_kind": "subagent", "is_child_kind": True,
         "parent_session_id": A, "updated_at": "2"},
        {"id": C, "title": "C", "session_kind": "subagent", "is_child_kind": True,
         "parent_session_id": B, "updated_at": "1"},
    ]
    # Force cycle: also make A parent of C via spawn... better: mutual
    # B parent A, C parent B, A parent C via parent_session_id overrides
    fake[0]["parent_session_id"] = C  # A -> C creates cycle with C->B->A if we had B->A
    # Rebuild: A.parent=C, B.parent=A, C.parent=B → cycle
    fake[1]["parent_session_id"] = A
    fake[2]["parent_session_id"] = B
    g_cycle = core.build_session_graph(fake, spawn_edges={})
    # No cycles in parent_by_child
    def has_cycle(pbc: dict) -> bool:
        for start in pbc:
            seen = set()
            cur = start
            while cur in pbc:
                if cur in seen:
                    return True
                seen.add(cur)
                cur = pbc[cur]
        return False

    assert not has_cycle(g_cycle.parent_by_child), g_cycle.parent_by_child
    # resolve still terminates
    for nid in (A, B, C):
        root = core.resolve_root_session_id(g_cycle, nid)
        assert isinstance(root, str)

    # No Textual imports in core module graph path
    import importlib
    import grok_alt.core as cmod
    src = Path(cmod.__file__).read_text(encoding="utf-8")
    assert "textual" not in src.lower() or "textual" not in [
        line for line in src.splitlines() if "import" in line and "textual" in line.lower()
    ]
    # stronger: no textual import statements
    for line in src.splitlines():
        if line.strip().startswith("#"):
            continue
        assert "import textual" not in line
        assert "from textual" not in line

    # --- pure function with explicit spawn_edges (no disk) ---
    pure_sessions = [
        {"id": M, "title": "M", "cwd_key": "k1", "path": "/p/M", "session_kind": None,
         "is_child_kind": False, "updated_at": "2026-02-01", "parent_session_id": None},
        {"id": C1, "title": "C1", "cwd_key": "k2", "path": "/p/C1", "session_kind": "subagent",
         "is_child_kind": True, "updated_at": "2026-02-02", "parent_session_id": None},
        {"id": C2, "title": "C2", "cwd_key": "k2", "path": "/p/C2", "session_kind": "subagent_resume",
         "is_child_kind": True, "updated_at": "2026-02-03", "parent_session_id": C1},
    ]
    pure_edges = {
        M: [{
            "child_session_id": C1,
            "subagent_id": C1,
            "parent_prompt_id": "p1",
            "subagent_type": "explore",
            "description": "d",
            "status": "completed",
            "duration_ms": 10,
            "tool_calls": 1,
        }]
    }
    gp = core.build_session_graph(pure_sessions, spawn_edges=pure_edges, show_all=False)
    assert {r["id"] for r in gp.roots} == {M}
    assert core.resolve_root_session_id(gp, C2) == M
    assert gp.descendant_count[M] == 2

    # --- Residual: defensive non-child-kind guard (bogus main→main spawn) ---
    pure_mains = [
        {"id": M, "title": "M", "cwd_key": "k1", "path": "/p/M", "session_kind": None,
         "is_child_kind": False, "updated_at": "2026-02-01", "parent_session_id": None},
        {"id": M2, "title": "M2", "cwd_key": "k1", "path": "/p/M2", "session_kind": None,
         "is_child_kind": False, "updated_at": "2026-02-02", "parent_session_id": None},
    ]
    bogus_main_edge = {
        M: [{
            "child_session_id": M2,
            "subagent_id": M2,
            "parent_prompt_id": "p-bogus",
            "subagent_type": "general-purpose",
            "description": "should not nest",
            "status": "completed",
        }]
    }
    g_def = core.build_session_graph(pure_mains, spawn_edges=bogus_main_edge)
    root_ids_def = {r["id"] for r in g_def.roots}
    assert root_ids_def == {M, M2}, root_ids_def
    assert M2 not in g_def.parent_by_child
    assert M not in g_def.parent_by_child
    # Dense child_count: every known session id present
    assert g_def.child_count[M] == 0
    assert g_def.child_count[M2] == 0

    # Incomplete child record (kind set, is_child_kind missing) still attaches
    pure_kind_only = [
        {"id": M, "title": "M", "session_kind": None, "is_child_kind": False,
         "updated_at": "1", "parent_session_id": None},
        {"id": C1, "title": "C1", "session_kind": "subagent",  # is_child_kind omitted
         "updated_at": "2", "parent_session_id": None},
    ]
    g_kind = core.build_session_graph(
        pure_kind_only,
        spawn_edges={
            M: [{"child_session_id": C1, "subagent_id": C1, "status": "completed"}]
        },
    )
    assert {r["id"] for r in g_kind.roots} == {M}
    assert g_kind.parent_by_child[C1] == M

    # Ghost child id (not in index) still gets a SessionChildRef
    g_ghost = core.build_session_graph(
        [{"id": M, "title": "M", "session_kind": None, "is_child_kind": False,
          "updated_at": "1"}],
        spawn_edges={
            M: [{"child_session_id": "ghost-child-id", "subagent_id": "ghost-child-id"}]
        },
    )
    ghost_kids = core.get_children(g_ghost, M)
    assert any(k.session_id == "ghost-child-id" for k in ghost_kids)
    assert all(isinstance(k, core.SessionChildRef) for k in ghost_kids)

    # Dense child_count on full synthetic disk graph
    for sid in graph.sessions_by_id:
        assert sid in graph.child_count
    assert graph.child_count[M2] == 0
    assert graph.child_count[M] >= 1

    # list_sessions_rooted(light=True) loads without error (spawn via cache/inject)
    roots_light, g_light = core.list_sessions_rooted(light=True)
    assert isinstance(g_light, core.SessionGraph)
    assert isinstance(roots_light, list)
    assert {r["id"] for r in roots_light} == {M, M2}

    print("test_u2_session_graph: PASS")


if __name__ == "__main__":
    main()
