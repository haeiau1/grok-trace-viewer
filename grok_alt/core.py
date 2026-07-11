"""Shared Grok session/log readers for grok-alt TUI and web viewer."""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

GROK_HOME = Path(os.environ.get("GROK_HOME", Path.home() / ".grok")).expanduser()
SESSIONS_DIR = GROK_HOME / "sessions"
LOGS_DIR = GROK_HOME / "logs"
UNIFIED_LOG = LOGS_DIR / "unified.jsonl"
# Turn exports (d key): default ~/grok-turn-exports — override with GROK_ALT_TURN_EXPORT_DIR
TURN_EXPORT_DIR = Path(
    os.environ.get("GROK_ALT_TURN_EXPORT_DIR", Path.home() / "grok-turn-exports")
).expanduser()

UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.I,
)

# Grok injects these as synthetic user_message_chunk rows (bg task done, hooks, …).
# They must not count as real user turns in chat, prompt nav, export, or diffs.
_SYSTEM_REMINDER_OPEN = re.compile(r"^\s*<system-reminder\b", re.I)
_SYSTEM_REMINDER_ONLY = re.compile(
    r"^\s*(?:<system-reminder\b[\s\S]*?</system-reminder>\s*)+\s*$",
    re.I,
)

DEFAULT_GROK_BIN = Path.home() / ".grok" / "bin" / "grok"


def user_message_chunk_text(update: dict | None) -> str:
    if not isinstance(update, dict):
        return ""
    content = update.get("content")
    if isinstance(content, dict):
        return content.get("text") or ""
    if isinstance(content, str):
        return content
    return ""


def is_system_reminder_text(text: str | None) -> bool:
    """True for Grok ``<system-reminder>…`` injections (not real user prompts)."""
    if not text:
        return False
    s = text.strip()
    if not s:
        return False
    if _SYSTEM_REMINDER_OPEN.match(s):
        return True
    if _SYSTEM_REMINDER_ONLY.match(s):
        return True
    return False


def is_system_reminder_user_update(update: dict | None) -> bool:
    return is_system_reminder_text(user_message_chunk_text(update))


def grok_binary() -> str:
    for candidate in (
        os.environ.get("GROK_BIN"),
        str(DEFAULT_GROK_BIN),
        str(Path.home() / ".local" / "bin" / "grok"),
        "grok",
    ):
        if not candidate:
            continue
        p = Path(candidate)
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
        if candidate == "grok":
            return "grok"
    return "grok"


def decode_cwd_key(key: str) -> str:
    try:
        return unquote(key)
    except Exception:
        return key


def load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None


def iter_jsonl(path: Path, max_lines: int | None = None):
    if not path.exists():
        return
    with path.open("r", encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f):
            if max_lines is not None and i >= max_lines:
                break
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                yield {"_raw": line, "_parse_error": True}


def line_count(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        with path.open("rb") as f:
            return sum(1 for _ in f)
    except Exception:
        return 0


# ---------------------------------------------------------------------------
# Session identity / spawn-edge index (U1)
# ---------------------------------------------------------------------------

CHILD_SESSION_KINDS = frozenset({"subagent", "subagent_resume"})

_SPAWN_OUTPUT_PREVIEW_LEN = 240


def _none_if_empty_str(value) -> str | None:
    """Normalize missing/empty/non-str identity fields to None."""
    if not isinstance(value, str) or not value:
        return None
    return value


def load_session_summary_fields(sess_dir: Path) -> dict:
    """Subset of summary.json fields needed for graph + display."""
    summary = load_json(sess_dir / "summary.json") or {}
    if not isinstance(summary, dict):
        summary = {}
    kind = _none_if_empty_str(summary.get("session_kind"))
    parent = _none_if_empty_str(summary.get("parent_session_id"))
    fork_prompt = _none_if_empty_str(summary.get("fork_parent_prompt_id"))
    fork_src = _none_if_empty_str(summary.get("fork_context_source"))
    return {
        "session_kind": kind,
        "parent_session_id": parent,
        "fork_parent_prompt_id": fork_prompt,
        "fork_context_source": fork_src,
        "is_child_kind": bool(kind and kind in CHILD_SESSION_KINDS),
        "generated_title": summary.get("generated_title"),
        "session_summary": summary.get("session_summary"),
        "created_at": summary.get("created_at"),
        "updated_at": summary.get("updated_at") or summary.get("last_active_at"),
        "current_model_id": summary.get("current_model_id"),
        "agent_name": summary.get("agent_name"),
        "num_messages": summary.get("num_messages"),
        "num_chat_messages": summary.get("num_chat_messages"),
        "info": summary.get("info") if isinstance(summary.get("info"), dict) else {},
    }


def _iter_session_dirs():
    """Yield ``(sess_dir, cwd_key, cwd)`` for every UUID session directory on disk."""
    if not SESSIONS_DIR.exists():
        return
    for cwd_dir in sorted(SESSIONS_DIR.iterdir()):
        if not cwd_dir.is_dir() or cwd_dir.name.startswith("."):
            continue
        if cwd_dir.name == "session_search.sqlite":
            continue
        cwd = decode_cwd_key(cwd_dir.name)
        for sess_dir in sorted(cwd_dir.iterdir(), reverse=True):
            if not sess_dir.is_dir() or not UUID_RE.match(sess_dir.name):
                continue
            yield sess_dir, cwd_dir.name, cwd


def _session_record(
    sess_dir: Path,
    cwd_key: str,
    cwd: str,
    *,
    counts: bool,
) -> dict:
    """Build one session dict for list_sessions / list_sessions_light."""
    fields = load_session_summary_fields(sess_dir)
    info = fields.get("info") or {}
    rec: dict = {
        "id": sess_dir.name,
        "cwd": info.get("cwd") or cwd,
        "cwd_key": cwd_key,
        "title": fields.get("generated_title")
        or fields.get("session_summary")
        or "(untitled)",
        "summary": fields.get("session_summary"),
        "created_at": fields.get("created_at"),
        "updated_at": fields.get("updated_at"),
        "model": fields.get("current_model_id"),
        "agent_name": fields.get("agent_name"),
        "num_messages": fields.get("num_messages"),
        "num_chat_messages": fields.get("num_chat_messages"),
        "path": str(sess_dir),
        "session_kind": fields.get("session_kind"),
        "parent_session_id": fields.get("parent_session_id"),
        "fork_parent_prompt_id": fields.get("fork_parent_prompt_id"),
        "fork_context_source": fields.get("fork_context_source"),
        "is_child_kind": bool(fields.get("is_child_kind")),
    }
    if counts:
        signals = load_json(sess_dir / "signals.json") or {}
        rec["events_count"] = line_count(sess_dir / "events.jsonl")
        rec["updates_count"] = line_count(sess_dir / "updates.jsonl")
        rec["signals"] = signals if isinstance(signals, dict) else {}
    else:
        rec["events_count"] = 0
        rec["updates_count"] = 0
        rec["signals"] = {}
    return rec


def list_sessions() -> list[dict]:
    sessions = [
        _session_record(sess_dir, cwd_key, cwd, counts=True)
        for sess_dir, cwd_key, cwd in _iter_session_dirs()
    ]
    sessions.sort(
        key=lambda s: s.get("updated_at") or s.get("created_at") or "",
        reverse=True,
    )
    return sessions


def list_sessions_light() -> list[dict]:
    """Like list_sessions but skip per-file line counts (faster live poll / sidebar)."""
    sessions = [
        _session_record(sess_dir, cwd_key, cwd, counts=False)
        for sess_dir, cwd_key, cwd in _iter_session_dirs()
    ]
    sessions.sort(
        key=lambda s: s.get("updated_at") or s.get("created_at") or "",
        reverse=True,
    )
    return sessions


def _updates_mtime_ns(sess_dir: Path) -> int:
    try:
        return (sess_dir / "updates.jsonl").stat().st_mtime_ns
    except OSError:
        return 0


def _spawn_cache_fingerprint(sessions: list[dict]) -> str:
    """Full index fingerprint for spawn-edge cache invalidation (not just top-12)."""
    parts = [
        f"{s.get('id')}:{s.get('updated_at') or ''}"
        for s in sorted(sessions, key=lambda x: x.get("id") or "")
    ]
    return "|".join(parts)


def _extract_session_update(row: dict) -> dict | None:
    """Return the inner update dict from an updates.jsonl row, or None."""
    if not isinstance(row, dict) or row.get("_parse_error"):
        return None
    params = row.get("params")
    if isinstance(params, dict):
        update = params.get("update")
        if isinstance(update, dict):
            return update
    update = row.get("update")
    if isinstance(update, dict):
        return update
    # Tolerate flattened / alternate shapes used in tests or older logs.
    if row.get("sessionUpdate"):
        return row
    return None


def _truncate_preview(text: str | None, limit: int = _SPAWN_OUTPUT_PREVIEW_LEN) -> str | None:
    if text is None:
        return None
    if not isinstance(text, str):
        text = str(text)
    text = text.strip().replace("\n", " ")
    if not text:
        return None
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def _coerce_int(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    return None


def _empty_spawn_edge(child_session_id: str) -> dict:
    return {
        "child_session_id": child_session_id,
        "subagent_id": None,
        "parent_prompt_id": None,
        "subagent_type": None,
        "description": None,
        "model": None,
        "status": None,
        "duration_ms": None,
        "tool_calls": None,
        "output_preview": None,
    }


def _edge_from_spawn(update: dict) -> dict:
    child = update.get("child_session_id") or update.get("subagent_id") or ""
    if not isinstance(child, str):
        child = str(child) if child else ""
    edge = _empty_spawn_edge(child)
    sid = update.get("subagent_id")
    if isinstance(sid, str) and sid:
        edge["subagent_id"] = sid
    ppid = update.get("parent_prompt_id")
    if isinstance(ppid, str) and ppid:
        edge["parent_prompt_id"] = ppid
    stype = update.get("subagent_type")
    if isinstance(stype, str) and stype:
        edge["subagent_type"] = stype
    desc = update.get("description")
    if isinstance(desc, str) and desc:
        edge["description"] = desc
    model = update.get("model")
    if isinstance(model, str) and model:
        edge["model"] = model
    return edge


def _merge_spawn_fields(edge: dict, update: dict) -> None:
    """Merge non-null spawn fields into an existing edge (last non-null wins)."""
    new = _edge_from_spawn(update)
    for key in (
        "child_session_id",
        "subagent_id",
        "parent_prompt_id",
        "subagent_type",
        "description",
        "model",
    ):
        if new.get(key) is not None:
            edge[key] = new[key]


def _finished_fields(update: dict, parent_id: str) -> dict:
    status = update.get("status")
    if not isinstance(status, str) or not status:
        status = None
    return {
        "status": status,
        "duration_ms": _coerce_int(update.get("duration_ms")),
        "tool_calls": _coerce_int(update.get("tool_calls")),
        "output_preview": _truncate_preview(update.get("output")),
        "child_session_id": update.get("child_session_id") or update.get("subagent_id"),
        "subagent_id": update.get("subagent_id"),
        # Used only for finished-without-spawn emission; stripped at merge.
        "parent_session_id": parent_id,
    }


def _merge_spawn_finished(spawn_edge: dict, finished: dict | None) -> dict:
    edge = dict(spawn_edge)
    if not finished:
        return edge
    for key in ("status", "duration_ms", "tool_calls", "output_preview"):
        if finished.get(key) is not None:
            edge[key] = finished[key]
    sid = finished.get("subagent_id")
    if edge.get("subagent_id") is None and isinstance(sid, str) and sid:
        edge["subagent_id"] = sid
    return edge


def _lookup_finished(
    finished_by_key: dict[str, dict], edge: dict
) -> dict | None:
    key = edge.get("child_session_id") or edge.get("subagent_id")
    fin = finished_by_key.get(key) if key else None
    if fin is None and edge.get("subagent_id"):
        fin = finished_by_key.get(edge["subagent_id"])
    return fin


class SpawnEdgeIndex:
    """Explicit parent→child spawn edge index with mtime-based cache.

    Spawn edges are keyed by ``(parent_id, child_session_id)`` (one record per
    pair). Finished events live in a separate map and are merged at query time;
    finished-without-spawn still yields an edge.
    """

    def __init__(self) -> None:
        # parent_id -> child_session_id -> edge
        self._spawn_by_parent: dict[str, dict[str, dict]] = {}
        self._finished_by_key: dict[str, dict] = {}
        self._mtime_map: dict[str, int] = {}  # session id -> updates.jsonl mtime_ns
        self._sessions_fp: str | None = None
        self._built: bool = False
        self._as_dict_cache: dict[str, list[dict]] | None = None
        # Cache-hit accounting (for tests / diagnostics)
        self.last_build_cache_hit: bool = False
        self.last_files_read: int = 0

    def invalidate(self) -> None:
        self._spawn_by_parent = {}
        self._finished_by_key = {}
        self._mtime_map = {}
        self._sessions_fp = None
        self._built = False
        self._as_dict_cache = None
        self.last_build_cache_hit = False
        self.last_files_read = 0

    def _resolve_sess_dir(self, session: dict) -> Path | None:
        path = session.get("path")
        if path:
            p = Path(path)
            if p.is_dir():
                return p
        sid = session.get("id")
        if not sid:
            return None
        return resolve_session(sid, session.get("cwd_key"))

    def _collect_mtime_map(self, sessions: list[dict]) -> dict[str, int]:
        mtimes: dict[str, int] = {}
        for s in sessions:
            sid = s.get("id") or ""
            sess_dir = self._resolve_sess_dir(s)
            if sess_dir is None:
                mtimes[sid] = 0
            else:
                mtimes[sid] = _updates_mtime_ns(sess_dir)
        return mtimes

    def build(
        self,
        sessions: list[dict] | None = None,
        *,
        force: bool = False,
    ) -> "SpawnEdgeIndex":
        if sessions is None:
            sessions = list_sessions_light()
        fp = _spawn_cache_fingerprint(sessions)
        mtimes = self._collect_mtime_map(sessions)
        if (
            not force
            and self._built
            and self._sessions_fp == fp
            and self._mtime_map == mtimes
        ):
            self.last_build_cache_hit = True
            self.last_files_read = 0
            return self

        spawn_by_parent: dict[str, dict[str, dict]] = {}
        finished_by_key: dict[str, dict] = {}
        files_read = 0

        for s in sessions:
            sess_dir = self._resolve_sess_dir(s)
            if sess_dir is None:
                continue
            updates_path = sess_dir / "updates.jsonl"
            if not updates_path.exists():
                continue
            files_read += 1
            sess_id = s.get("id") or sess_dir.name
            for row in iter_jsonl(updates_path):
                update = _extract_session_update(row)
                if not update:
                    continue
                su = update.get("sessionUpdate")
                if su == "subagent_spawned":
                    parent_id = update.get("parent_session_id") or sess_id
                    if not isinstance(parent_id, str) or not parent_id:
                        parent_id = sess_id
                    edge = _edge_from_spawn(update)
                    child_id = edge["child_session_id"]
                    if not child_id:
                        continue
                    bucket = spawn_by_parent.setdefault(parent_id, {})
                    existing = bucket.get(child_id)
                    if existing is None:
                        bucket[child_id] = edge
                    else:
                        _merge_spawn_fields(existing, update)
                elif su == "subagent_finished":
                    parent_id = update.get("parent_session_id") or sess_id
                    if not isinstance(parent_id, str) or not parent_id:
                        parent_id = sess_id
                    fin = _finished_fields(update, parent_id)
                    key = fin.get("child_session_id") or fin.get("subagent_id")
                    if key:
                        finished_by_key[str(key)] = fin

        self._spawn_by_parent = spawn_by_parent
        self._finished_by_key = finished_by_key
        # Re-snapshot mtimes after scan so concurrent writes during a long build
        # don't force an immediate thrashing rebuild on the next warm call.
        self._mtime_map = self._collect_mtime_map(sessions)
        self._sessions_fp = fp
        self._built = True
        self._as_dict_cache = None
        self.last_build_cache_hit = False
        self.last_files_read = files_read
        return self

    def _finished_only_edge(self, fin: dict) -> dict:
        child = fin.get("child_session_id") or fin.get("subagent_id") or ""
        if not isinstance(child, str):
            child = str(child) if child else ""
        edge = _empty_spawn_edge(child)
        sid = fin.get("subagent_id")
        if isinstance(sid, str) and sid:
            edge["subagent_id"] = sid
        return _merge_spawn_finished(edge, fin)

    def get(self, parent_id: str) -> list[dict]:
        """Merged edges for one parent (spawn + finished; finished-only included)."""
        by_child = self._spawn_by_parent.get(parent_id) or {}
        out: list[dict] = []
        covered: set[str] = set()
        for child_id, edge in by_child.items():
            covered.add(child_id)
            if edge.get("subagent_id"):
                covered.add(edge["subagent_id"])
            fin = _lookup_finished(self._finished_by_key, edge)
            out.append(_merge_spawn_finished(edge, fin))
        for key, fin in self._finished_by_key.items():
            if fin.get("parent_session_id") != parent_id:
                continue
            child = fin.get("child_session_id") or fin.get("subagent_id") or key
            child_s = str(child) if child is not None else ""
            if child_s in covered or key in covered:
                continue
            if not child_s:
                continue
            covered.add(child_s)
            out.append(self._finished_only_edge(fin))
        return out

    def as_dict(self) -> dict[str, list[dict]]:
        """parent_session_id -> list of merged edge dicts (cached until rebuild)."""
        if self._as_dict_cache is not None:
            return self._as_dict_cache
        parents = set(self._spawn_by_parent)
        for fin in self._finished_by_key.values():
            pid = fin.get("parent_session_id")
            if isinstance(pid, str) and pid:
                parents.add(pid)
        result = {pid: self.get(pid) for pid in parents}
        self._as_dict_cache = result
        return result

    @property
    def mtime_map(self) -> dict[str, int]:
        return dict(self._mtime_map)


_SPAWN_EDGE_INDEX = SpawnEdgeIndex()


def collect_spawn_edges(
    sessions: list[dict] | None = None,
    *,
    force: bool = False,
) -> dict[str, list[dict]]:
    """
    parent_session_id -> list of edge dicts from subagent_spawned (+ finished).

    Cached by full sessions fingerprint + per-session updates.jsonl mtimes.
    Pass force=True to re-scan. Does not write session files.
    """
    return _SPAWN_EDGE_INDEX.build(sessions, force=force).as_dict()


def invalidate_spawn_edge_cache() -> None:
    """Drop the module-level spawn edge index cache."""
    _SPAWN_EDGE_INDEX.invalidate()


# ---------------------------------------------------------------------------
# Session graph API (U2) — pure dataclasses + functions; no TUI imports
# ---------------------------------------------------------------------------


def _env_flag_truthy(name: str) -> bool:
    val = os.environ.get(name)
    if val is None:
        return False
    return val.strip().lower() in ("1", "true", "yes", "on")


# Session graph policies (U2):
# - Multi-parent: when multiple spawn parents claim the same child, keep the
#   lexicographically smallest parent_id (spawn preferred over summary_parent).
# - Cycles: break by dropping the edge whose child_id is the lexicographically
#   largest node on the cycle (pre-check + residual DFS).
# - Defensive mains: never record parent_by_child for a *known* non-child-kind
#   session (not is_child_kind and session_kind not in CHILD_SESSION_KINDS), so a
#   bogus spawn cannot demote a main from roots.
# - Ghost children: edge targets missing from the session index still get a
#   SessionChildRef (export/U6 may skip missing on disk later).
# - Orphans: unattached sessions with is_child_kind or session_kind in
#   CHILD_SESSION_KINDS; mistagged mains without edges stay roots.


def _session_is_child_kind(sess: dict) -> bool:
    """True if session is classified as child-kind (flag or kind set)."""
    if sess.get("is_child_kind"):
        return True
    kind = sess.get("session_kind")
    return isinstance(kind, str) and kind in CHILD_SESSION_KINDS


@dataclass
class SessionChildRef:
    """Light child handle for graph consumers (not a full session dict).

    ``immediate_parent_id`` is the edge parent used for drill-down. Sidebar
    display collapses to the root main via :func:`resolve_root_session_id`;
    this field preserves the real parent when the chain is nested (resumes).
    """

    session_id: str
    cwd_key: str | None = None
    path: str | None = None
    title: str | None = None
    session_kind: str | None = None
    subagent_type: str | None = None
    description: str | None = None
    status: str | None = None  # completed / error / running / unknown
    parent_prompt_id: str | None = None
    duration_ms: int | None = None
    tool_calls: int | None = None
    updated_at: str | None = None
    # link provenance
    edge_source: str = "spawn"  # "spawn" | "summary_parent" | "both"
    # Coder A: keep true parent for drill-down when display parent is root main
    immediate_parent_id: str | None = None


@dataclass
class SessionGraph:
    """Parent/child session graph built from spawn edges + summary parents.

    Roots use **edge reachability**: any id that appears as a child is
    non-root, except known non-child-kind sessions which are never demoted
    by malformed edges (defensive main guard). ``session_kind`` is also used
    for orphan classification.

    ``parent_by_child`` is cycle-free (malformed cycles broken by dropping the
    max child id on the cycle). Multi-parent spawn conflicts keep the
    lexicographically smallest parent_id.
    """

    sessions_by_id: dict[str, dict]
    children_by_parent: dict[str, list[SessionChildRef]]  # immediate children
    parent_by_child: dict[str, str]  # child_id -> immediate parent_id
    roots: list[dict]  # top-level session dicts (sorted like list_sessions)
    orphans: list[dict]  # child-kind with no known parent
    child_count: dict[str, int] = field(default_factory=dict)
    descendant_count: dict[str, int] = field(default_factory=dict)


def _spawn_edge_lookup(
    spawn_edges: dict[str, list[dict]],
) -> dict[str, tuple[str, dict]]:
    """child_id -> (parent_id, edge_dict) preferring first parent in sorted order."""
    by_child: dict[str, list[tuple[str, dict]]] = {}
    for parent_id, edges in spawn_edges.items():
        if not isinstance(parent_id, str) or not parent_id:
            continue
        if not isinstance(edges, list):
            continue
        for edge in edges:
            if not isinstance(edge, dict):
                continue
            child = edge.get("child_session_id") or edge.get("subagent_id")
            if not isinstance(child, str) or not child:
                continue
            if child == parent_id:
                continue  # self-loop
            by_child.setdefault(child, []).append((parent_id, edge))
    chosen: dict[str, tuple[str, dict]] = {}
    for child, candidates in by_child.items():
        # Deterministic: prefer lexicographically smallest parent_id
        candidates.sort(key=lambda t: t[0])
        chosen[child] = candidates[0]
    return chosen


def _would_create_cycle(parent_by_child: dict[str, str], child: str, parent: str) -> bool:
    """True if setting parent_by_child[child]=parent would introduce a cycle."""
    if child == parent:
        return True
    seen: set[str] = set()
    cur: str | None = parent
    while cur is not None:
        if cur == child:
            return True
        if cur in seen:
            return True  # pre-existing cycle; treat as unsafe
        seen.add(cur)
        cur = parent_by_child.get(cur)
    return False


def _break_cycles_in_parent_map(parent_by_child: dict[str, str]) -> None:
    """Remove edges that close cycles, deterministically (drop highest child id).

    Walks every node; when a cycle is found, deletes the edge for the
    lexicographically largest node id on the cycle so the map is a forest.
    """
    visiting: set[str] = set()
    visited: set[str] = set()

    def dfs(node: str, stack: list[str]) -> None:
        if node in visited:
            return
        if node in visiting:
            # Cycle: stack segment from first occurrence of node
            try:
                idx = stack.index(node)
            except ValueError:
                return
            cycle_nodes = stack[idx:]
            # Drop parent edge of the max id on the cycle
            drop = max(cycle_nodes)
            parent_by_child.pop(drop, None)
            return
        visiting.add(node)
        stack.append(node)
        p = parent_by_child.get(node)
        if p is not None:
            dfs(p, stack)
        stack.pop()
        visiting.discard(node)
        visited.add(node)

    for nid in list(parent_by_child.keys()):
        if nid not in visited:
            dfs(nid, [])


def _child_ref_from_session(
    sess: dict,
    *,
    parent_id: str,
    edge_source: str,
    spawn_meta: dict | None = None,
) -> SessionChildRef:
    meta = spawn_meta or {}
    status = meta.get("status")
    if status is None:
        status = None
    elif not isinstance(status, str):
        status = str(status) if status else None
    return SessionChildRef(
        session_id=sess["id"],
        cwd_key=sess.get("cwd_key"),
        path=sess.get("path"),
        title=sess.get("title"),
        session_kind=sess.get("session_kind"),
        subagent_type=meta.get("subagent_type"),
        description=meta.get("description"),
        status=status,
        parent_prompt_id=meta.get("parent_prompt_id") or sess.get("fork_parent_prompt_id"),
        duration_ms=_coerce_int(meta.get("duration_ms")),
        tool_calls=_coerce_int(meta.get("tool_calls")),
        updated_at=sess.get("updated_at"),
        edge_source=edge_source,
        immediate_parent_id=parent_id,
    )


def _child_ref_unknown(
    child_id: str,
    *,
    parent_id: str,
    edge_source: str,
    spawn_meta: dict | None = None,
) -> SessionChildRef:
    """Child id referenced by an edge but missing from the session index."""
    meta = spawn_meta or {}
    status = meta.get("status")
    if status is not None and not isinstance(status, str):
        status = str(status) if status else None
    return SessionChildRef(
        session_id=child_id,
        cwd_key=None,
        path=None,
        title=meta.get("description") or child_id,
        session_kind=None,
        subagent_type=meta.get("subagent_type"),
        description=meta.get("description"),
        status=status if isinstance(status, str) or status is None else None,
        parent_prompt_id=meta.get("parent_prompt_id"),
        duration_ms=_coerce_int(meta.get("duration_ms")),
        tool_calls=_coerce_int(meta.get("tool_calls")),
        updated_at=None,
        edge_source=edge_source,
        immediate_parent_id=parent_id,
    )


def build_session_graph(
    sessions: list[dict] | None = None,
    *,
    spawn_edges: dict[str, list[dict]] | None = None,
    show_all: bool | None = None,
) -> SessionGraph:
    """
    Build a :class:`SessionGraph` from session records and spawn edges.

    ``show_all``: if True (or env ``GROK_ALT_SHOW_ALL_SESSIONS`` truthy), roots
    are all sessions (flat debug). Default False: roots exclude any id that
    appears as a child (edge reachability) **and** exclude unresolved
    child-kind orphans from roots (orphans listed separately). Known
    non-child-kind sessions are never demoted by bad edges (defensive guard).

    Edge sources (union):
      - spawn: parent ``subagent_spawned`` / finished edges
      - summary_parent: ``summary.parent_session_id`` when parent id is known

    When both agree on the same parent, ``edge_source`` is ``\"both\"``.
    Prefer spawn parent when they disagree. Multi-parent spawn conflicts keep
    the lexicographically smallest parent_id. Cycles are broken by dropping
    the max child id on the cycle (see :func:`_break_cycles_in_parent_map`).

    Ghost children (edge target missing from index) still get a light
    :class:`SessionChildRef`. Display parent collapses to the root main via
    :func:`resolve_root_session_id`; each ref carries ``immediate_parent_id``.
    """
    if sessions is None:
        sessions = list_sessions()
    if spawn_edges is None:
        spawn_edges = collect_spawn_edges(sessions)

    if show_all is None:
        show_all = _env_flag_truthy("GROK_ALT_SHOW_ALL_SESSIONS")

    sessions_by_id: dict[str, dict] = {}
    for s in sessions:
        sid = s.get("id")
        if isinstance(sid, str) and sid:
            sessions_by_id[sid] = s

    spawn_by_child = _spawn_edge_lookup(spawn_edges)

    # candidate immediate parent per child: prefer spawn over summary when conflict
    # child -> (parent_id, edge_source, spawn_meta|None)
    candidates: dict[str, tuple[str, str, dict | None]] = {}

    for child_id, (parent_id, edge) in spawn_by_child.items():
        # Attach even when parent is missing from index (parent may be known only
        # as id); still record edge. Root filtering uses parent_by_child keys.
        if parent_id not in sessions_by_id and child_id not in sessions_by_id:
            # Neither endpoint known — skip noise
            continue
        # Defensive: never demote a known main / non-child-kind via a bad edge.
        child_sess = sessions_by_id.get(child_id)
        if child_sess is not None and not _session_is_child_kind(child_sess):
            continue
        candidates[child_id] = (parent_id, "spawn", edge)

    for child_id, sess in sessions_by_id.items():
        # Defensive: same guard for summary parent links
        if not _session_is_child_kind(sess):
            # Non-child-kind: only merge "both" if already candidate via spawn
            # (spawn path already skipped mains, so nothing to do here).
            continue
        summary_parent = sess.get("parent_session_id")
        if not isinstance(summary_parent, str) or not summary_parent:
            continue
        if summary_parent == child_id:
            continue
        # Only link when parent exists in the session index (known session)
        if summary_parent not in sessions_by_id:
            continue
        if child_id in candidates:
            cur_parent, cur_src, meta = candidates[child_id]
            if cur_parent == summary_parent:
                candidates[child_id] = (cur_parent, "both", meta)
            # else keep spawn (preferred)
            continue
        candidates[child_id] = (summary_parent, "summary_parent", None)

    # Assign parents in deterministic order; skip edges that would cycle
    parent_by_child: dict[str, str] = {}
    edge_meta: dict[str, tuple[str, dict | None]] = {}  # child -> (source, spawn_meta)

    for child_id in sorted(candidates.keys()):
        parent_id, source, meta = candidates[child_id]
        # Re-check defensive guard (candidates should already be clean)
        child_sess = sessions_by_id.get(child_id)
        if child_sess is not None and not _session_is_child_kind(child_sess):
            continue
        if _would_create_cycle(parent_by_child, child_id, parent_id):
            continue
        parent_by_child[child_id] = parent_id
        edge_meta[child_id] = (source, meta)

    _break_cycles_in_parent_map(parent_by_child)
    # Drop meta for any edges removed by cycle break
    for child_id in list(edge_meta.keys()):
        if child_id not in parent_by_child:
            del edge_meta[child_id]

    # Build SessionChildRef lists (immediate children only)
    children_by_parent: dict[str, list[SessionChildRef]] = {}
    for child_id, parent_id in parent_by_child.items():
        source, meta = edge_meta.get(child_id, ("spawn", None))
        if child_id in sessions_by_id:
            ref = _child_ref_from_session(
                sessions_by_id[child_id],
                parent_id=parent_id,
                edge_source=source,
                spawn_meta=meta,
            )
        else:
            # Ghost: edge target missing from index — still keep a light ref
            ref = _child_ref_unknown(
                child_id,
                parent_id=parent_id,
                edge_source=source,
                spawn_meta=meta,
            )
        children_by_parent.setdefault(parent_id, []).append(ref)

    # Sort children under each parent: newest first (like list_sessions), then id
    def _child_sort_key(ref: SessionChildRef) -> tuple:
        return (ref.updated_at or "", ref.session_id)

    for parent_id, refs in children_by_parent.items():
        refs.sort(key=_child_sort_key, reverse=True)

    child_ids = set(parent_by_child.keys())

    # Orphans: child-kind sessions with no known parent edge
    orphans: list[dict] = []
    for sid, sess in sessions_by_id.items():
        if sid in child_ids:
            continue
        if _session_is_child_kind(sess):
            orphans.append(sess)
    orphans.sort(
        key=lambda s: s.get("updated_at") or s.get("created_at") or "",
        reverse=True,
    )
    orphan_ids = {s["id"] for s in orphans if s.get("id")}

    # Roots: edge reachability — not a child; hide unresolved child-kind orphans
    if show_all:
        roots = list(sessions)  # already sorted like list_sessions
    else:
        roots = [
            s
            for s in sessions
            if s.get("id") not in child_ids and s.get("id") not in orphan_ids
        ]

    # Counts — dense zeros so badges can index without .get
    child_count = {pid: len(refs) for pid, refs in children_by_parent.items()}
    for sid in sessions_by_id:
        child_count.setdefault(sid, 0)

    descendant_count: dict[str, int] = {}

    def _desc_count(node_id: str, stack: set[str]) -> int:
        if node_id in descendant_count:
            return descendant_count[node_id]
        if node_id in stack:
            descendant_count[node_id] = 0
            return 0
        stack.add(node_id)
        total = 0
        for ref in children_by_parent.get(node_id, []):
            total += 1 + _desc_count(ref.session_id, stack)
        stack.discard(node_id)
        descendant_count[node_id] = total
        return total

    for sid in sessions_by_id:
        _desc_count(sid, set())
    # Also count for parents that only appear as edge endpoints
    for pid in children_by_parent:
        _desc_count(pid, set())

    return SessionGraph(
        sessions_by_id=sessions_by_id,
        children_by_parent=children_by_parent,
        parent_by_child=parent_by_child,
        roots=roots,
        orphans=orphans,
        child_count=child_count,
        descendant_count=descendant_count,
    )


def resolve_root_session_id(graph: SessionGraph, session_id: str) -> str:
    """Walk ``parent_by_child`` until root; identity if already root / unknown.

    Cycle-safe: if a cycle is encountered (should not happen after build),
    returns the lexicographically smallest id seen on the walk.
    """
    if not session_id:
        return session_id
    seen: list[str] = []
    seen_set: set[str] = set()
    cur = session_id
    while cur in graph.parent_by_child:
        if cur in seen_set:
            # Malformed residual cycle — break deterministically
            return min(seen_set)
        seen.append(cur)
        seen_set.add(cur)
        cur = graph.parent_by_child[cur]
    return cur


def get_children(
    graph: SessionGraph,
    parent_id: str,
    *,
    recursive: bool = False,
) -> list[SessionChildRef]:
    """Immediate children of ``parent_id``, or full subtree if ``recursive``.

    Recursive walk is cycle-safe and returns each descendant at most once
    (pre-order: parent’s immediate children left-to-right, then their trees).
    """
    immediate = list(graph.children_by_parent.get(parent_id) or [])
    if not recursive:
        return immediate

    out: list[SessionChildRef] = []
    seen: set[str] = set()

    def walk(pid: str) -> None:
        for ref in graph.children_by_parent.get(pid) or []:
            cid = ref.session_id
            if cid in seen:
                continue
            seen.add(cid)
            out.append(ref)
            walk(cid)

    walk(parent_id)
    return out


def list_child_refs_for_session(
    session_id: str,
    graph: SessionGraph | None = None,
) -> list[SessionChildRef]:
    """Immediate children of ``session_id`` as light :class:`SessionChildRef` list.

    Builds a graph from disk when ``graph`` is omitted (uses spawn-edge cache).
    """
    if not session_id:
        return []
    if graph is None:
        graph = build_session_graph()
    return get_children(graph, session_id, recursive=False)


def _rich_escape_text(text: str | None) -> str:
    """Escape ``[`` / ``]`` so Rich markup does not treat agent labels as tags.

    Dual-code descriptions are often ``[planner] Dual-code plan`` — unescaped
    that opens a fake style and later ``[/dim]`` raises MarkupError.
    """
    if not text:
        return ""
    return str(text).replace("[", "\\[").replace("]", "\\]")


def build_overview_children_section(
    sess_dir: Path,
    session_id: str,
    graph: SessionGraph | None = None,
) -> list[str]:
    """Rich-markup lines for the Overview **Children** section.

    Lists immediate children (id8, type, description, status, link meta).
    Empty list when the session has no children (caller may skip the section).
    Does not read child ``updates.jsonl`` bodies — only graph / spawn-edge data.

    All dynamic fields are escaped for Rich (bracket-heavy dual-code titles).
    """
    refs = list_child_refs_for_session(session_id, graph=graph)
    if not refs:
        return []

    lines: list[str] = [
        f"[bold]Children[/bold]  ({len(refs)} immediate)",
    ]
    for i, ref in enumerate(refs, 1):
        id8 = _rich_escape_text((ref.session_id or "")[:8])
        stype = _rich_escape_text(ref.subagent_type or ref.session_kind or "—")
        desc = (ref.description or ref.title or "").strip() or "—"
        if len(desc) > 72:
            desc = desc[:71] + "…"
        desc = _rich_escape_text(desc)
        status = _rich_escape_text(ref.status or "unknown")
        # Use parentheses for type — square brackets would be style tags.
        bits = [f"  {i}. [cyan]{id8}[/cyan]", f"({stype})", status]
        dur = format_duration_ms(ref.duration_ms)
        if dur:
            bits.append(_rich_escape_text(dur))
        if ref.tool_calls is not None:
            bits.append(f"{ref.tool_calls} tools")
        lines.append(" · ".join(bits))
        lines.append(f"     {desc}")
        meta_bits: list[str] = []
        if ref.edge_source:
            meta_bits.append(f"via {_rich_escape_text(ref.edge_source)}")
        if ref.parent_prompt_id:
            meta_bits.append(f"prompt={_rich_escape_text(ref.parent_prompt_id[:12])}")
        if ref.immediate_parent_id and ref.immediate_parent_id != session_id:
            meta_bits.append(
                f"parent={_rich_escape_text((ref.immediate_parent_id or '')[:8])}"
            )
        if not ref.path:
            meta_bits.append("missing on disk")
        if meta_bits:
            lines.append(f"     [dim]{' · '.join(meta_bits)}[/dim]")
    return lines


def _remember_spawn_meta(
    spawn_meta: dict[str, dict],
    *,
    child: str | None,
    sid: str | None,
    description: str | None,
    subagent_type: str | None,
    model: str | None = None,
) -> None:
    meta = {
        "description": description,
        "subagent_type": subagent_type,
        "model": model,
    }
    if isinstance(child, str) and child:
        spawn_meta[child] = meta
    if isinstance(sid, str) and sid and sid not in spawn_meta:
        spawn_meta[sid] = meta


def _lookup_spawn_meta(
    spawn_meta: dict[str, dict],
    *,
    child: str | None,
    sid: str | None,
) -> dict:
    if isinstance(child, str) and child and child in spawn_meta:
        return spawn_meta[child]
    if isinstance(sid, str) and sid and sid in spawn_meta:
        return spawn_meta[sid]
    return {}


def _enrich_finish_fields(
    update: dict,
    prior: dict,
) -> tuple[str | None, str | None, str | None]:
    """Return (description, subagent_type, model), filling gaps from spawn prior."""
    desc = update.get("description")
    if not isinstance(desc, str) or not desc.strip():
        desc = prior.get("description")
    if not isinstance(desc, str) or not desc.strip():
        desc = None
    elif isinstance(desc, str):
        desc = desc.strip()

    stype = update.get("subagent_type")
    if not isinstance(stype, str) or not stype.strip():
        stype = prior.get("subagent_type")
    if not isinstance(stype, str) or not stype.strip():
        stype = None

    model = update.get("model")
    if not isinstance(model, str) or not model.strip():
        model = prior.get("model")
    if not isinstance(model, str) or not model.strip():
        model = None
    return desc, stype, model


def iter_subagent_markers(sess_dir: Path) -> list[dict]:
    """Ordered spawn/finish markers from a parent session's ``updates.jsonl``.

    Each marker is a dict with at least:
      - ``kind``: ``\"spawn\"`` | ``\"finish\"``
      - ``sessionUpdate``: ``subagent_spawned`` | ``subagent_finished``
      - ``child_session_id``: str | None
      - ``parent_prompt_id``: str | None
      - ``subagent_id``, ``subagent_type``, ``description``, ``status``,
        ``duration_ms``, ``tool_calls``, ``output_preview`` (when present)
      - ``update_index``: 0-based line index in updates.jsonl
      - ``prompt_index``: 0-based user prompt index active when marker fired
        (-1 if before any real user prompt)
      - ``message_offset``: count of chat blocks flushed by :func:`build_chat_view`
        logic *before* this marker (insert/position index in the chat stream)

    Finish markers inherit ``description`` / ``subagent_type`` from a prior spawn
    for the same child when the finish update omits them.

    Only reads the **parent** session stream — never opens child session dirs
    (lazy for large fan-out).
    """
    markers: list[dict] = []
    prompt_index = -1
    update_index = -1
    # Mirror build_chat_view flush accounting so message_offset aligns with chat blocks.
    msg_count = 0
    has_user_buf = False
    has_agent_buf = False
    open_tool_count = 0
    spawn_meta: dict[str, dict] = {}

    def flush_user() -> None:
        nonlocal msg_count, has_user_buf
        if has_user_buf:
            msg_count += 1
            has_user_buf = False

    def flush_agent() -> None:
        nonlocal msg_count, has_agent_buf
        if has_agent_buf:
            msg_count += 1
            has_agent_buf = False

    def flush_all_tools() -> None:
        nonlocal msg_count, open_tool_count
        msg_count += open_tool_count
        open_tool_count = 0

    for up in iter_jsonl(sess_dir / "updates.jsonl"):
        update_index += 1
        if up.get("_parse_error"):
            continue
        update = ((up.get("params") or {}).get("update")) or {}
        if not isinstance(update, dict):
            continue
        su = update.get("sessionUpdate")
        if su == "user_message_chunk":
            if is_system_reminder_user_update(update):
                continue
            # Next user turn: seal prior tools + agent (same as build_chat_view)
            flush_all_tools()
            flush_agent()
            prompt_index += 1
            has_user_buf = True
            continue
        if su == "agent_message_chunk":
            flush_user()
            has_agent_buf = True
            continue
        if su == "tool_call":
            flush_user()
            flush_agent()
            open_tool_count += 1
            continue
        if su == "tool_call_update":
            # Orphan update without open tool still emits one block in chat view
            if open_tool_count == 0 and not update.get("toolCallId"):
                flush_user()
                flush_agent()
                msg_count += 1
            continue
        if su == "turn_completed":
            flush_all_tools()
            flush_user()
            flush_agent()
            msg_count += 1  # system "— turn completed —"
            continue
        if su not in ("subagent_spawned", "subagent_finished"):
            continue

        # Same as emit_subagent_marker: flush user/agent, keep tools open
        flush_user()
        flush_agent()
        message_offset = msg_count

        child = _subagent_child_id(update)
        ppid = update.get("parent_prompt_id")
        if not isinstance(ppid, str) or not ppid:
            ppid = None
        sid = update.get("subagent_id")
        if not isinstance(sid, str) or not sid:
            sid = None
        model = update.get("model") if isinstance(update.get("model"), str) else None
        status = update.get("status")
        if not isinstance(status, str) or not status:
            status = None

        if su == "subagent_spawned":
            stype = update.get("subagent_type")
            if not isinstance(stype, str) or not stype:
                stype = None
            desc = update.get("description")
            if not isinstance(desc, str) or not desc:
                desc = None
            _remember_spawn_meta(
                spawn_meta,
                child=child,
                sid=sid,
                description=desc,
                subagent_type=stype,
                model=model,
            )
            kind = "spawn"
            title_src = update
        else:
            prior = _lookup_spawn_meta(spawn_meta, child=child, sid=sid)
            desc, stype, model = _enrich_finish_fields(update, prior)
            kind = "finish"
            # Use enriched fields for title/detail when finish omits them
            title_src = dict(update)
            if desc and not (isinstance(update.get("description"), str) and update.get("description")):
                title_src["description"] = desc
            if stype and not (isinstance(update.get("subagent_type"), str) and update.get("subagent_type")):
                title_src["subagent_type"] = stype

        markers.append(
            {
                "kind": kind,
                "sessionUpdate": su,
                "child_session_id": child,
                "parent_prompt_id": ppid,
                "subagent_id": sid,
                "subagent_type": stype,
                "description": desc,
                "status": status,
                "duration_ms": _coerce_int(update.get("duration_ms")),
                "tool_calls": _coerce_int(update.get("tool_calls")),
                "output_preview": (
                    _truncate_preview(update.get("output"))
                    if su == "subagent_finished"
                    else None
                ),
                "model": model,
                "update_index": update_index,
                "prompt_index": prompt_index,
                "message_offset": message_offset,
                "title": format_update_title(title_src, su),
                "detail": summarize_update(title_src, su),
            }
        )
        # role=subagent block itself is one chat message
        msg_count += 1
    return markers


def list_sessions_rooted(
    sessions: list[dict] | None = None,
    *,
    spawn_edges: dict[str, list[dict]] | None = None,
    show_all: bool | None = None,
    light: bool = False,
) -> tuple[list[dict], SessionGraph]:
    """Convenience: ``list_sessions()`` + :func:`build_session_graph`.

    Returns ``(roots, graph)``. When ``sessions`` is omitted, loads from disk
    via :func:`list_sessions` or :func:`list_sessions_light` when
    ``light=True`` (U3 poll path). Spawn edges still come from cache / inject.
    """
    if sessions is None:
        sessions = list_sessions_light() if light else list_sessions()
    graph = build_session_graph(
        sessions, spawn_edges=spawn_edges, show_all=show_all
    )
    return graph.roots, graph


def list_sessions_for_ui(
    sessions: list[dict] | None = None,
    *,
    show_all: bool | None = None,
    light: bool = False,
) -> list[dict]:
    """Roots only unless ``show_all`` / ``GROK_ALT_SHOW_ALL_SESSIONS``.

    Each returned dict is a shallow copy of the session record with:
      - ``child_count``: immediate children (int)
      - ``descendant_count``: full subtree size (int)

    Does not mutate the underlying session records. Uses
    :func:`list_sessions_rooted` / :func:`build_session_graph` (spawn-edge
    cache) — no reimplemented edge logic.

    Note: TUI still uses :func:`list_sessions` / light for U3; U4 should switch
    sidebar refresh to this helper (or ``list_sessions_rooted``) so nesting is
    not half-broken before expand/inspect lands.
    """
    roots, graph = list_sessions_rooted(
        sessions, show_all=show_all, light=light
    )
    out: list[dict] = []
    for s in roots:
        entry = dict(s)
        sid = s.get("id")
        if isinstance(sid, str) and sid:
            entry["child_count"] = int(graph.child_count.get(sid, 0) or 0)
            entry["descendant_count"] = int(
                graph.descendant_count.get(sid, 0) or 0
            )
        else:
            entry["child_count"] = 0
            entry["descendant_count"] = 0
        out.append(entry)
    return out


def resolve_session(session_id: str, cwd_key: str | None = None) -> Path | None:
    if not UUID_RE.match(session_id):
        return None
    if cwd_key:
        candidate = SESSIONS_DIR / cwd_key / session_id
        if candidate.is_dir():
            return candidate
    if not SESSIONS_DIR.exists():
        return None
    for cwd_dir in SESSIONS_DIR.iterdir():
        if not cwd_dir.is_dir():
            continue
        candidate = cwd_dir / session_id
        if candidate.is_dir():
            return candidate
    return None


def session_fingerprint(sess_dir: Path | None) -> str:
    """Cheap change detector: mtimes + sizes of key session files."""
    if not sess_dir or not sess_dir.is_dir():
        return ""
    parts: list[str] = []
    for name in (
        "events.jsonl",
        "updates.jsonl",
        "summary.json",
        "signals.json",
        "chat_history.jsonl",
    ):
        p = sess_dir / name
        try:
            st = p.stat()
            parts.append(f"{name}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            parts.append(f"{name}:0:0")
    return "|".join(parts)


def sessions_index_fingerprint(sessions: list[dict] | None = None) -> str:
    """Detect new/updated sessions without fully re-rendering every tick.

    First 12 newest entries are enough for live-follow in tmux. When entries
    carry ``child_count`` (e.g. from :func:`list_sessions_for_ui`), it is
    included so the sidebar can refresh when children appear under a root
    without re-scanning spawn edges here (cheap string field only).
    """
    if sessions is None:
        sessions = list_sessions()
    parts = []
    for s in sessions[:12]:
        # Prefer cheap metadata over line counts (list_sessions may still count lines once)
        cc = s.get("child_count")
        cc_part = "" if cc is None else str(cc)
        parts.append(
            f"{s.get('id')}:{s.get('updated_at') or ''}:{s.get('events_count')}:"
            f"{s.get('updates_count')}:{cc_part}"
        )
    return "|".join(parts)


def prefer_session_for_cwd(sessions: list[dict], cwd: str | None = None) -> dict | None:
    """Pick the most recently updated session for a working directory.

    Ignores child-kind sessions when choosing the live-follow target so a pure
    subagent never wins over a main/root for the same cwd. If the caller
    already passes a roots-only list (e.g. from :func:`list_sessions_for_ui`),
    filtering is a no-op and behavior is unchanged. If every entry is
    child-kind, falls back to the full list so something is still selected.
    """
    if not sessions:
        return None
    eligible = [s for s in sessions if not _session_is_child_kind(s)]
    pool = eligible if eligible else sessions
    target = os.path.realpath(cwd or os.getcwd())
    matches: list[dict] = []
    for s in pool:
        scwd = s.get("cwd") or ""
        try:
            if os.path.realpath(scwd) == target:
                matches.append(s)
        except OSError:
            if scwd == cwd:
                matches.append(s)
    if matches:
        return matches[0]  # sessions / pool are sorted newest-first
    return pool[0]


def categorize_event(etype: str) -> str:
    if etype in ("turn_started", "turn_ended", "loop_started"):
        return "turn"
    if etype in ("tool_started", "tool_completed"):
        return "tool"
    if etype.startswith("permission"):
        return "permission"
    if etype == "phase_changed":
        return "phase"
    if etype == "first_token":
        return "stream"
    return "other"


def categorize_update(su: str) -> str:
    if su == "user_message_chunk":
        return "user"
    if su == "agent_message_chunk":
        return "agent"
    if su in ("tool_call", "tool_call_update"):
        return "tool"
    if su == "turn_completed":
        return "turn"
    if su in ("subagent_spawned", "subagent_finished"):
        # Distinct from "phase" so phase-hide does not drop child markers.
        return "subagent"
    if su in ("plan", "session_recap"):
        return "meta"
    return "other"


def format_event_title(ev: dict) -> str:
    etype = ev.get("type", "event")
    if etype == "tool_started":
        return f"▶ tool start: {ev.get('tool_name') or ev.get('name') or '?'}"
    if etype == "tool_completed":
        status = ev.get("status") or ev.get("result_status") or "done"
        return f"■ tool done ({status}): {ev.get('tool_name') or ev.get('name') or '?'}"
    if etype == "turn_started":
        return f"━━ turn {ev.get('turn_number', '?')} started · {ev.get('model_id', '')}"
    if etype == "turn_ended":
        return f"━━ turn {ev.get('turn_number', '?')} ended"
    if etype == "phase_changed":
        return f"phase → {ev.get('phase') or ev.get('to') or ev.get('new_phase') or '?'}"
    if etype == "permission_requested":
        return f"permission requested: {ev.get('tool_name') or ev.get('permission_type') or '?'}"
    if etype == "permission_resolved":
        return f"permission {ev.get('resolution') or ev.get('decision') or 'resolved'}"
    if etype == "first_token":
        return "first token"
    if etype == "loop_started":
        return f"loop {ev.get('loop_index', 0)} started"
    return etype


def summarize_event(ev: dict) -> str:
    parts = []
    for k in ("tool_name", "name", "phase", "to", "status", "error", "turn_number", "model_id"):
        if ev.get(k) is not None:
            if k in ("tool_name", "name") and ev.get("type") in ("tool_started", "tool_completed"):
                continue
            parts.append(f"{k}={ev[k]}")
    for k in ("input", "args", "tool_input"):
        if isinstance(ev.get(k), (dict, list, str)):
            preview = json.dumps(ev[k], ensure_ascii=False)
            if len(preview) > 200:
                preview = preview[:200] + "…"
            parts.append(preview)
            break
    return " · ".join(parts)


def format_duration_ms(ms: int | None) -> str:
    """Human duration from milliseconds (empty string if unknown)."""
    if ms is None:
        return ""
    try:
        n = int(ms)
    except (TypeError, ValueError):
        return ""
    if n < 0:
        return ""
    if n < 1000:
        return f"{n}ms"
    secs = n / 1000.0
    if secs < 60:
        return f"{secs:.1f}s".replace(".0s", "s")
    mins = int(secs // 60)
    rem = secs - mins * 60
    if mins < 60:
        return f"{mins}m{int(rem)}s" if rem >= 1 else f"{mins}m"
    hours = mins // 60
    mins = mins % 60
    return f"{hours}h{mins}m"


def _subagent_child_id(update: dict) -> str | None:
    for key in ("child_session_id", "subagent_id"):
        val = update.get(key)
        if isinstance(val, str) and val:
            return val
    return None


def _subagent_label(update: dict) -> str:
    """Best short human label for a subagent spawn/finish update."""
    desc = update.get("description")
    if isinstance(desc, str) and desc.strip():
        return desc.strip()
    stype = update.get("subagent_type")
    if isinstance(stype, str) and stype.strip():
        return stype.strip()
    child = _subagent_child_id(update)
    if child:
        return child[:8]
    return "subagent"


def format_update_title(update: dict, su: str) -> str:
    if su == "user_message_chunk":
        text = user_message_chunk_text(update)
        if is_system_reminder_text(text):
            preview = text.strip().replace("\n", " ")[:80]
            return f"⚙ system-reminder: {preview}"
        text = text[:100]
        return f"👤 user: {text}" if text else "👤 user message"
    if su == "agent_message_chunk":
        text = ((update.get("content") or {}).get("text") or "")[:100]
        return f"🤖 agent: {text}" if text else "🤖 agent message"
    if su == "tool_call":
        title = update.get("title") or update.get("toolName") or update.get("name") or "tool"
        return f"🔧 tool_call: {title}"
    if su == "tool_call_update":
        status = update.get("status") or ""
        title = update.get("title") or update.get("toolCallId") or "tool"
        return f"🔧 tool_update [{status}]: {title}" if status else f"🔧 tool_update: {title}"
    if su == "turn_completed":
        return "✓ turn completed"
    if su == "plan":
        return "📋 plan update"
    if su == "session_recap":
        return "📝 session recap"
    if su == "subagent_spawned":
        label = _subagent_label(update)
        stype = update.get("subagent_type")
        child = _subagent_child_id(update)
        parts = [f"🐣 subagent spawned: {label}"]
        if isinstance(stype, str) and stype.strip() and stype.strip() != label:
            parts.append(f"[{stype.strip()}]")
        if child:
            parts.append(f"· {child[:8]}")
        return " ".join(parts)
    if su == "subagent_finished":
        label = _subagent_label(update)
        status = update.get("status") or "done"
        if not isinstance(status, str):
            status = str(status) if status else "done"
        dur = format_duration_ms(_coerce_int(update.get("duration_ms")))
        child = _subagent_child_id(update)
        icon = "✓" if status in ("completed", "success", "ok", "done") else "■"
        parts = [f"{icon} subagent finished ({status}): {label}"]
        if dur:
            parts.append(f"· {dur}")
        if child:
            parts.append(f"· {child[:8]}")
        return " ".join(parts)
    return su


def summarize_update(update: dict, su: str) -> str:
    if su in ("user_message_chunk", "agent_message_chunk"):
        return ((update.get("content") or {}).get("text") or "")[:400]
    if su in ("tool_call", "tool_call_update"):
        # Prefer human-readable tool summary (see format_tool_block)
        block = format_tool_block_from_update(update, phase="start" if su == "tool_call" else "result")
        if block.get("summary"):
            return block["summary"][:400]
        return ""
    if su == "subagent_spawned":
        bits: list[str] = []
        desc = update.get("description")
        if isinstance(desc, str) and desc.strip():
            bits.append(desc.strip())
        stype = update.get("subagent_type")
        if isinstance(stype, str) and stype.strip():
            bits.append(f"type={stype.strip()}")
        model = update.get("model")
        if isinstance(model, str) and model.strip():
            bits.append(f"model={model.strip()}")
        child = _subagent_child_id(update)
        if child:
            bits.append(f"child={child[:8]}")
        ppid = update.get("parent_prompt_id")
        if isinstance(ppid, str) and ppid:
            bits.append(f"prompt={ppid[:12]}")
        return " · ".join(bits)[:400]
    if su == "subagent_finished":
        bits = []
        status = update.get("status")
        if isinstance(status, str) and status:
            bits.append(f"status={status}")
        dur = format_duration_ms(_coerce_int(update.get("duration_ms")))
        if dur:
            bits.append(f"duration={dur}")
        tc = _coerce_int(update.get("tool_calls"))
        if tc is not None:
            bits.append(f"tools={tc}")
        turns = _coerce_int(update.get("turns"))
        if turns is not None:
            bits.append(f"turns={turns}")
        child = _subagent_child_id(update)
        if child:
            bits.append(f"child={child[:8]}")
        out = update.get("output")
        if isinstance(out, str) and out.strip():
            preview = _truncate_preview(out, limit=200) or ""
            if preview:
                bits.append(preview)
        return " · ".join(bits)[:400]
    return ""


# ── Tool trace formatting (readable traces) ─────────────────────────

# Display limits (env-overridable for power users)
# Preview = legacy glance mode (rarely used). Full = UI expand + turn export (default).
TOOL_PREVIEW_LINES = int(os.environ.get("GROK_ALT_TOOL_PREVIEW_LINES", "24"))
TOOL_PREVIEW_CHARS = int(os.environ.get("GROK_ALT_TOOL_PREVIEW_CHARS", "3500"))
# Full fidelity for collapsible tool bodies and exports (high ceiling; not chat "snippet" mode).
TOOL_FULL_LINES = int(os.environ.get("GROK_ALT_TOOL_FULL_LINES", "500000"))
TOOL_FULL_CHARS = int(os.environ.get("GROK_ALT_TOOL_FULL_CHARS", "2000000"))
# Back-compat aliases (export path and older callers)
TOOL_EXPORT_LINES = int(os.environ.get("GROK_ALT_TOOL_EXPORT_LINES", str(TOOL_FULL_LINES)))
TOOL_EXPORT_CHARS = int(os.environ.get("GROK_ALT_TOOL_EXPORT_CHARS", str(TOOL_FULL_CHARS)))
DIFF_CONTEXT_LINES = int(os.environ.get("GROK_ALT_DIFF_CONTEXT_LINES", "4"))
# How many updates.jsonl lines to scan (0 = no limit)
CHAT_VIEW_MAX_LINES = int(os.environ.get("GROK_ALT_CHAT_VIEW_MAX_LINES", "0"))
# Brief pause after turn_completed before treating outputs as final (seconds; used by TUI/export)
TURN_SETTLE_SECONDS = float(os.environ.get("GROK_ALT_TURN_SETTLE_SECONDS", "1.0"))

# Map Grok tool titles → (kind, variant) when ACP omits kind on streaming updates
_TITLE_KIND_HINTS: dict[str, tuple[str, str]] = {
    "run_terminal_command": ("execute", "Bash"),
    "bash": ("execute", "Bash"),
    "shell": ("execute", "Bash"),
    "read_file": ("read", "ReadFile"),
    "readfile": ("read", "ReadFile"),
    "grep": ("search", "Grep"),
    "grepsearch": ("search", "GrepSearch"),
    "search_replace": ("edit", "SearchReplace"),
    "searchreplace": ("edit", "SearchReplace"),
    "str_replace": ("edit", "SearchReplace"),
    "list_dir": ("other", "ListDir"),
    "listdir": ("other", "ListDir"),
    "todo_write": ("think", "TodoWrite"),
    "todowrite": ("think", "TodoWrite"),
    "web_search": ("search", "WebSearch"),
    "web_fetch": ("read", "WebFetch"),
    "write": ("edit", "Write"),
    "delete": ("delete", "Delete"),
}


def _short_path(path: str | None, max_len: int = 64) -> str:
    if not path:
        return "?"
    p = str(path)
    home = str(Path.home())
    if p.startswith(home):
        p = "~" + p[len(home) :]
    if len(p) <= max_len:
        return p
    return "…" + p[-(max_len - 1) :]


def _bytes_or_str(val) -> str:
    """Decode Grok tool payloads that sometimes store stdout as int byte arrays."""
    if val is None:
        return ""
    if isinstance(val, str):
        return val
    if isinstance(val, (bytes, bytearray)):
        return val.decode("utf-8", errors="replace")
    # Empty list is not useful output (common on in_progress Bash payloads)
    if isinstance(val, list) and not val:
        return ""
    if isinstance(val, list) and val and all(isinstance(x, int) for x in val):
        try:
            return bytes(val).decode("utf-8", errors="replace")
        except Exception:
            pass
    if isinstance(val, list):
        # list of strings / chunks
        if all(isinstance(x, str) for x in val):
            return "\n".join(val)
        parts = [_bytes_or_str(x) for x in val]
        return "\n".join(p for p in parts if p)
    if isinstance(val, dict):
        for k in ("text", "content", "output", "stdout", "message", "output_for_prompt"):
            if k in val and val[k] not in (None, "", [], {}):
                return _bytes_or_str(val[k])
        return json.dumps(val, ensure_ascii=False, indent=2)
    return str(val)


def _infer_kind_variant(title: str | None, tool_name: str | None, ri: dict, ro: dict) -> tuple[str | None, str | None]:
    """Best-effort kind/variant when streaming updates omit them."""
    for key in (title, tool_name):
        if not key:
            continue
        hint = _TITLE_KIND_HINTS.get(str(key).strip().lower().replace("-", "_"))
        if hint:
            return hint
        # snake_case title already
        hint = _TITLE_KIND_HINTS.get(str(key).strip().lower())
        if hint:
            return hint
    ro_type = ro.get("type") if isinstance(ro, dict) else None
    if isinstance(ro_type, str) and ro_type:
        mapped = {
            "Bash": ("execute", "Bash"),
            "ReadFile": ("read", "ReadFile"),
            "GrepSearch": ("search", "GrepSearch"),
            "SearchReplace": ("edit", "SearchReplace"),
            "ListDir": ("other", "ListDir"),
            "Todo": ("think", "TodoWrite"),
        }.get(ro_type)
        if mapped:
            return mapped
    if ri.get("command") is not None:
        return "execute", "Bash"
    if ri.get("target_file") or ri.get("path") and ri.get("offset") is not None:
        return "read", "ReadFile"
    if ri.get("pattern") is not None:
        return "search", "Grep"
    if ri.get("old_string") is not None or (ri.get("file_path") and ri.get("new_string") is not None):
        return "edit", "SearchReplace"
    if ri.get("target_directory"):
        return "other", "ListDir"
    if ri.get("todos") is not None:
        return "think", "TodoWrite"
    return None, None


def _enrich_raw_input(ri: dict, ro: dict, update: dict) -> dict:
    """Fill missing input fields from rawOutput / update (in_progress streams often only have RO)."""
    out = dict(ri) if isinstance(ri, dict) else {}
    if not isinstance(ro, dict):
        ro = {}
    # Shell: command lives on RO while running
    if not out.get("command") and ro.get("command"):
        out["command"] = ro.get("command")
    if not out.get("description") and ro.get("description"):
        out["description"] = ro.get("description")
    if not out.get("description") and update.get("description"):
        out["description"] = update.get("description")
    # Paths sometimes only on locations
    locs = update.get("locations") or []
    if locs and isinstance(locs, list) and isinstance(locs[0], dict):
        path = locs[0].get("path")
        if path:
            if not out.get("target_file") and not out.get("file_path") and not out.get("path"):
                # prefer target_file for read-like
                if out.get("old_string") is not None or out.get("new_string") is not None:
                    out.setdefault("file_path", path)
                else:
                    out.setdefault("target_file", path)
            out.setdefault("target_directory", path if "target_directory" in (ri or {}) else out.get("target_directory"))
    # cwd for shell context
    if ro.get("current_dir") and not out.get("cwd"):
        out["cwd"] = ro.get("current_dir")
    return out


def _read_text_file_capped(path: Path, *, max_chars: int) -> str | None:
    """Read a text-ish file; return None if missing/unreadable. Cap at max_chars."""
    try:
        if not path.is_file():
            return None
        # Avoid slurping huge binaries into traces
        size = path.stat().st_size
        if size <= 0:
            return ""
        # Heuristic: skip obvious binaries by extension
        if path.suffix.lower() in {
            ".png",
            ".jpg",
            ".jpeg",
            ".gif",
            ".webp",
            ".mp4",
            ".mov",
            ".pdf",
            ".zip",
            ".tar",
            ".gz",
            ".tgz",
            ".dmg",
            ".exe",
            ".bin",
            ".woff",
            ".woff2",
        }:
            return None
        data = path.read_bytes()
        # If mostly non-text, don't embed
        sample = data[:4096]
        if sample and sum(1 for b in sample if b < 9 or (13 < b < 32 and b not in (9, 10, 13))) > len(sample) * 0.15:
            return None
        text = data.decode("utf-8", errors="replace")
        if max_chars > 0 and len(text) > max_chars:
            return text[:max_chars] + f"\n… truncated at {max_chars} chars (file {path})"
        return text
    except OSError:
        return None


def _resolve_output_file_path(
    of: str,
    *,
    sess_dir: Path | None = None,
    tool_call_id: str | None = None,
) -> Path | None:
    """Map Grok output_file / terminal log references to a real path."""
    candidates: list[Path] = []
    raw = (of or "").strip()
    if raw:
        p = Path(raw).expanduser()
        candidates.append(p)
        if not p.is_absolute() and sess_dir is not None:
            candidates.append(sess_dir / p)
            candidates.append(sess_dir / "terminal" / p.name)
    if tool_call_id and sess_dir is not None:
        candidates.append(sess_dir / "terminal" / f"{tool_call_id}.log")
    for c in candidates:
        try:
            if c.is_file():
                return c
        except OSError:
            continue
    return None


def _bash_output_text(
    ro: dict,
    update: dict,
    *,
    sess_dir: Path | None = None,
    tool_call_id: str | None = None,
    read_output_files: bool = True,
    max_file_chars: int = TOOL_PREVIEW_CHARS,
) -> str:
    """Prefer the richest stdout field available during streaming.

    When Grok streams large shell output to session terminal/*.log (output_file),
    optionally read that file so traces/exports aren't just a path stub.
    """
    if not isinstance(ro, dict):
        ro = {}
    for key in ("output_for_prompt", "output", "stdout"):
        text = _bytes_or_str(ro.get(key))
        if text.strip():
            return text
    # Incremental byte deltas while still running
    delta = _bytes_or_str(ro.get("output_delta"))
    if delta.strip():
        return delta
    # Content blocks (often empty text while streaming — still try)
    text = _content_blocks_text(update.get("content"))
    if text.strip():
        return text
    # Terminal log file — read when present so exports include full command output
    of = ro.get("output_file")
    tid = tool_call_id or update.get("toolCallId")
    path = _resolve_output_file_path(
        of if isinstance(of, str) else "",
        sess_dir=sess_dir,
        tool_call_id=tid if isinstance(tid, str) else None,
    )
    if path is not None and read_output_files:
        file_text = _read_text_file_capped(path, max_chars=max_file_chars)
        if file_text is not None and file_text.strip():
            return file_text
    if of and isinstance(of, str) and of.strip():
        return f"(output streaming to file: {of})"
    if path is not None:
        return f"(output file: {path})"
    return ""


def _generic_input_dump(ri: dict, *, max_chars: int = 8000) -> str | None:
    if not ri:
        return None
    try:
        blob = json.dumps(ri, ensure_ascii=False, indent=2)
    except Exception:
        blob = str(ri)
    if len(blob) > max_chars:
        return blob[:max_chars] + "\n…"
    return blob


def _truncate_text(text: str, max_lines: int = TOOL_PREVIEW_LINES, max_chars: int = TOOL_PREVIEW_CHARS) -> tuple[str, str]:
    """Return (body, note). note is empty if not truncated."""
    if not text:
        return "", ""
    lines = text.splitlines()
    note_parts = []
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        note_parts.append(f"{max_lines} lines shown")
    body = "\n".join(lines)
    if len(body) > max_chars:
        body = body[:max_chars].rstrip() + "\n…"
        note_parts.append(f"{max_chars} chars")
    if note_parts and (len(text.splitlines()) > max_lines or len(text) > max_chars):
        total_lines = len(text.splitlines())
        note = f"… truncated ({total_lines} lines total; showing {', '.join(note_parts)})"
        return body, note
    return body, ""


def _strip_line_numbers(text: str) -> str:
    """Remove Grok read_file line prefixes like '12→' for cleaner display."""
    if not text or "→" not in text[:80]:
        # still try line-by-line
        pass
    out = []
    for line in text.splitlines():
        if "→" in line[:12]:
            # e.g. "  12→code" or "12→code"
            idx = line.find("→")
            if idx != -1 and line[:idx].strip().isdigit():
                out.append(line[idx + 1 :])
                continue
        out.append(line)
    return "\n".join(out)


def _unified_diff(old: str, new: str, path: str = "", context: int = DIFF_CONTEXT_LINES) -> str:
    """Build a compact unified diff for SearchReplace edits."""
    import difflib

    old_lines = (old or "").splitlines()
    new_lines = (new or "").splitlines()
    if old_lines == new_lines:
        return "(no textual change)"
    header = _short_path(path) if path else "file"
    diff = difflib.unified_diff(
        old_lines,
        new_lines,
        fromfile=f"a/{header}",
        tofile=f"b/{header}",
        lineterm="",
        n=context,
    )
    lines = list(diff)
    if not lines:
        # Fallback: show added/removed line counts only
        return f"~{len(old_lines)} lines → {len(new_lines)} lines (diff unavailable)"
    body = "\n".join(lines)
    # Diffs used in full-detail tool blocks — keep high ceiling (preview callers rarely hit this alone)
    body, note = _truncate_text(body, max_lines=TOOL_FULL_LINES, max_chars=TOOL_FULL_CHARS)
    if note:
        body += f"\n{note}"
    return body


def _content_blocks_text(content) -> str:
    """Extract plain text from ACP content block lists."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if content.get("type") == "diff":
            return _unified_diff(content.get("oldText") or "", content.get("newText") or "", content.get("path") or "")
        inner = content.get("content")
        if isinstance(inner, dict) and inner.get("text") is not None:
            return _bytes_or_str(inner.get("text"))
        if content.get("text") is not None:
            return _bytes_or_str(content.get("text"))
        return json.dumps(content, ensure_ascii=False)
    if isinstance(content, list):
        parts = []
        for block in content:
            if not isinstance(block, dict):
                parts.append(str(block))
                continue
            btype = block.get("type")
            if btype == "diff":
                parts.append(
                    _unified_diff(block.get("oldText") or "", block.get("newText") or "", block.get("path") or "")
                )
            elif btype == "content":
                inner = block.get("content") or {}
                if isinstance(inner, dict):
                    parts.append(_bytes_or_str(inner.get("text")))
                else:
                    parts.append(_bytes_or_str(inner))
            else:
                t = block.get("text")
                if t:
                    parts.append(_bytes_or_str(t))
        return "\n".join(p for p in parts if p)
    return _bytes_or_str(content)


def _tool_label(kind: str | None, variant: str | None, title: str | None) -> str:
    k = (kind or "").lower()
    v = (variant or "").lower()
    icons = {
        "read": "📖",
        "search": "🔎",
        "edit": "✏️",
        "execute": "💻",
        "think": "🧠",
        "other": "📎",
        "delete": "🗑",
        "move": "📦",
    }
    names = {
        "readfile": "read_file",
        "grepsearch": "grep",
        "searchreplace": "search_replace",
        "bash": "shell",
        "listdir": "list_dir",
        "todowrite": "todo",
        "webfetch": "web_fetch",
        "websearch": "web_search",
    }
    icon = icons.get(k, "🔧")
    if v in names:
        return f"{icon} {names[v]}"
    if k in icons:
        pretty = {
            "read": "read_file",
            "search": "grep/search",
            "edit": "edit",
            "execute": "shell",
            "think": "plan/todo",
            "other": "tool",
        }.get(k, k)
        return f"{icon} {pretty}"
    if title:
        # Prefer friendly names for Grok tool titles (run_terminal_command → shell)
        hint = _TITLE_KIND_HINTS.get(str(title).strip().lower().replace("-", "_"))
        if hint:
            ik, iv = hint
            return _tool_label(ik, iv, None)
        return f"🔧 {title[:48]}"
    return "🔧 tool"


def format_tool_block_from_update(
    update: dict,
    *,
    phase: str = "result",
    sess_dir: Path | None = None,
    max_output_file_chars: int | None = None,
    full_detail: bool = True,
) -> dict:
    """Turn a single tool_call / tool_call_update into a structured display block.

    Works for start, streaming in_progress, and completed — including Grok payloads
    where kind/title are missing on updates and stdout lives in output_for_prompt.

    full_detail=True (default): high line/char budgets for UI expand + export accuracy.
    full_detail=False: legacy short previews only.
    """
    ri_raw = update.get("rawInput") or update.get("input") or {}
    if not isinstance(ri_raw, dict):
        ri_raw = {}
    ro = update.get("rawOutput")
    if not isinstance(ro, dict):
        ro = {} if ro is None else {"_raw": ro}

    title = update.get("title") or update.get("toolName") or ""
    status = update.get("status") or ""
    locations = update.get("locations") or []
    if full_detail:
        body_lines = TOOL_FULL_LINES
        body_chars = TOOL_FULL_CHARS if max_output_file_chars is None else max_output_file_chars
        file_cap = body_chars
    else:
        body_lines = TOOL_PREVIEW_LINES
        body_chars = TOOL_PREVIEW_CHARS
        file_cap = TOOL_PREVIEW_CHARS if max_output_file_chars is None else max_output_file_chars

    def _cap(text: str, *, lines: int | None = None, chars: int | None = None) -> tuple[str, str]:
        return _truncate_text(
            text,
            max_lines=body_lines if lines is None else lines,
            max_chars=body_chars if chars is None else chars,
        )

    # Infer missing ACP metadata from title / RO type / input keys
    kind = update.get("kind")  # read | search | edit | execute | think | other
    variant = ri_raw.get("variant") or (ro.get("type") if isinstance(ro, dict) else "") or ""
    if not kind or not variant:
        ik, iv = _infer_kind_variant(title, update.get("toolName"), ri_raw, ro if isinstance(ro, dict) else {})
        kind = kind or ik
        variant = variant or iv or ""

    ri = _enrich_raw_input(ri_raw, ro if isinstance(ro, dict) else {}, update)

    # Always try to render input when we have any signal (not only on start/merged)
    show_input = phase in ("start", "merged", "result") and (
        ri
        or title
        or (isinstance(ro, dict) and (ro.get("command") or ro.get("type")))
    )

    label = _tool_label(kind, variant if isinstance(variant, str) else "", title)
    sections: list[dict] = []  # {heading, body, style}
    summary_bits: list[str] = []

    # ── Input / request side ──
    if show_input:
        if variant in ("ReadFile",) or kind == "read" or ri.get("target_file"):
            path = ri.get("target_file") or ri.get("path")
            if locations and not path:
                path = (locations[0] or {}).get("path")
            off = ri.get("offset")
            lim = ri.get("limit")
            rng = ""
            if off is not None or lim is not None:
                rng = f"  lines {off or 1}–{(off or 1) + (lim or 0) - 1 if lim else '…'}"
            summary_bits.append(f"read {_short_path(path)}{rng}")
            sections.append(
                {
                    "heading": "file",
                    "body": f"file: {_short_path(path, 120)}{rng}",
                    "style": "meta",
                    "meta": {"path": path, "start_line": off or 1},
                }
            )
        elif variant in ("Grep", "GrepSearch") or kind == "search" or ri.get("pattern"):
            pat = ri.get("pattern") or title
            where = ri.get("path") or ri.get("glob") or "(workspace)"
            extra = []
            if ri.get("glob"):
                extra.append(f"glob={ri['glob']}")
            if ri.get("head_limit"):
                extra.append(f"limit={ri['head_limit']}")
            if ri.get("type"):
                extra.append(f"type={ri['type']}")
            if ri.get("-i") or ri.get("case_insensitive"):
                extra.append("ignore_case")
            extra_s = f"  ({', '.join(extra)})" if extra else ""
            summary_bits.append(f"grep /{pat}/ in {_short_path(str(where))}{extra_s}")
            sections.append(
                {
                    "heading": "pattern",
                    "body": f"pattern: {pat}",
                    "style": "meta",
                    "meta": {"pattern": pat},
                }
            )
            sections.append(
                {
                    "heading": "scope",
                    "body": f"scope: {where}{extra_s}",
                    "style": "meta",
                    "meta": {"path": where if isinstance(where, str) and "/" in str(where) else None},
                }
            )
        elif variant in ("SearchReplace", "Write") or kind == "edit" or (
            ri.get("file_path") and (ri.get("old_string") is not None or ri.get("new_string") is not None)
        ):
            path = ri.get("file_path") or (locations[0] or {}).get("path") if locations else None
            summary_bits.append(f"edit {_short_path(path)}")
            sections.append(
                {
                    "heading": "file",
                    "body": f"file: {_short_path(path, 120)}",
                    "style": "meta",
                    "meta": {"path": path},
                }
            )
            if ri.get("replace_all"):
                sections.append({"heading": "mode", "body": "replace_all", "style": "dim"})
            # Show intended edit even while in_progress (before RO has a diff)
            if ri.get("old_string") is not None or ri.get("new_string") is not None:
                diff_text = _unified_diff(
                    ri.get("old_string") or "",
                    ri.get("new_string") or "",
                    path or "",
                )
                if diff_text:
                    sections.append(
                        {
                            "heading": "diff (requested)",
                            "body": diff_text,
                            "style": "diff",
                            "meta": {"path": path},
                        }
                    )
        elif variant in ("Bash",) or kind == "execute" or ri.get("command"):
            cmd = ri.get("command") or (ro.get("command") if isinstance(ro, dict) else "") or ""
            desc = ri.get("description") or (ro.get("description") if isinstance(ro, dict) else "") or ""
            cwd = ri.get("cwd") or (ro.get("current_dir") if isinstance(ro, dict) else "") or ""
            one = " ".join(str(cmd).split())
            if len(one) > 120:
                one = one[:117] + "…"
            summary_bits.append(f"$ {one}" if one else (desc or title or "shell"))
            if desc:
                sections.append({"heading": "why", "body": str(desc), "style": "dim"})
            if cwd:
                sections.append({"heading": "cwd", "body": _short_path(str(cwd), 120), "style": "meta"})
            if cmd:
                # Show full command in export-friendly size (truncate only extreme)
                cmd_body, note = _truncate_text(str(cmd), max_lines=40, max_chars=8000)
                sections.append(
                    {"heading": "command", "body": cmd_body + (f"\n{note}" if note else ""), "style": "cmd"}
                )
            # Extra shell args (timeout, background, …)
            extras = {
                k: ri[k]
                for k in ("timeout", "background", "block_until_ms", "working_directory")
                if ri.get(k) is not None
            }
            if extras:
                sections.append(
                    {
                        "heading": "options",
                        "body": json.dumps(extras, ensure_ascii=False),
                        "style": "meta",
                    }
                )
        elif variant in ("ListDir",) or ri.get("target_directory"):
            d = ri.get("target_directory") or (locations[0] or {}).get("path") if locations else "?"
            summary_bits.append(f"list {_short_path(d)}")
            sections.append({"heading": "dir", "body": _short_path(d, 120), "style": "meta"})
        elif variant in ("TodoWrite",) or kind == "think":
            todos = ri.get("todos") or []
            summary_bits.append(f"todos ({len(todos)} items)")
            lines = []
            for t in todos[:20]:
                if not isinstance(t, dict):
                    continue
                st = t.get("status") or "?"
                mark = {"completed": "✓", "in_progress": "…", "pending": "·", "cancelled": "✗"}.get(st, "·")
                lines.append(f"  {mark} [{st}] {t.get('content') or t.get('id')}")
            if len(todos) > 20:
                lines.append(f"  … +{len(todos) - 20} more")
            sections.append({"heading": "todos", "body": "\n".join(lines) or "(empty)", "style": "meta"})
        elif ri:
            # Unknown tool shape — dump full args so progress is never a blank label
            dump = _generic_input_dump(ri)
            if dump:
                summary_bits.append(title[:120] if title else "tool input")
                sections.append({"heading": "input", "body": dump, "style": "code"})
        elif title:
            summary_bits.append(title[:120])

    # ── Result / output side (including partial in_progress output) ──
    if phase in ("result", "merged", "start"):
        ro_type = ro.get("type") if isinstance(ro, dict) else None
        # Treat missing RO type using inferred kind
        if not ro_type and kind == "execute":
            ro_type = "Bash"
        if not ro_type and kind == "read":
            ro_type = "ReadFile"
        if not ro_type and kind == "search":
            ro_type = "GrepSearch"
        if not ro_type and kind == "edit":
            ro_type = "SearchReplace"

        if ro_type == "ReadFile" or (kind == "read" and status in ("completed", "in_progress", "")):
            fc = (ro.get("FileContent") or {}) if isinstance(ro, dict) else {}
            raw = fc.get("content") or fc.get("content_concise") or ""
            if not raw:
                raw = _content_blocks_text(update.get("content"))
            cleaned = _strip_line_numbers(_bytes_or_str(raw))
            body, note = _cap(cleaned)
            if body:
                rpath = ri.get("target_file") or (locations[0] or {}).get("path") if locations else None
                sections.append(
                    {
                        "heading": "contents",
                        "body": body + (f"\n{note}" if note else ""),
                        "style": "code",
                        "meta": {
                            "path": rpath,
                            "start_line": ri.get("offset") or 1,
                            "line_numbers": True,
                        },
                    }
                )
            if not summary_bits:
                path = ri.get("target_file") or (locations[0] or {}).get("path") if locations else "?"
                summary_bits.append(f"read {_short_path(path)} ({len(cleaned.splitlines())} lines)")

        elif ro_type == "GrepSearch" or kind == "search":
            stdout = _bytes_or_str(ro.get("stdout")) if isinstance(ro, dict) else ""
            if not stdout:
                stdout = _bytes_or_str(ro.get("output_for_prompt")) if isinstance(ro, dict) else ""
            if not stdout:
                stdout = _content_blocks_text(update.get("content"))
            matches = ro.get("match_count") if isinstance(ro, dict) else None
            files = ro.get("file_matches") if isinstance(ro, dict) else None
            meta = []
            if matches is not None:
                meta.append(f"{matches} match(es)")
            if isinstance(files, list) and files:
                meta.append(f"{len(files)} file(s)")
            if meta:
                sections.append({"heading": "stats", "body": " · ".join(meta), "style": "meta"})
            body, note = _cap(stdout)
            if body.strip():
                sections.append(
                    {
                        "heading": "matches",
                        "body": body + (f"\n{note}" if note else ""),
                        "style": "grep",
                        "meta": {"pattern": ri.get("pattern") or title},
                    }
                )
            elif status == "completed":
                sections.append({"heading": "matches", "body": "(no output / no matches)", "style": "dim"})
            if not summary_bits:
                pat = ri.get("pattern") or title or "?"
                summary_bits.append(f"grep /{pat}/ → {matches if matches is not None else '?'} hits")

        elif ro_type == "SearchReplace" or kind == "edit":
            # Prefer diff block from content
            diff_text = ""
            for block in update.get("content") or []:
                if isinstance(block, dict) and block.get("type") == "diff":
                    diff_text = _unified_diff(
                        block.get("oldText") or "",
                        block.get("newText") or "",
                        block.get("path") or ri.get("file_path") or "",
                    )
                    break
            if not diff_text and isinstance(ro, dict):
                edits = ro.get("EditsApplied") or ro.get("edits") or {}
                if isinstance(edits, dict) and (edits.get("old_string") is not None or edits.get("oldText") is not None):
                    diff_text = _unified_diff(
                        edits.get("old_string") or edits.get("oldText") or "",
                        edits.get("new_string") or edits.get("newText") or "",
                        ri.get("file_path") or "",
                    )
            # Avoid duplicating the "diff (requested)" section if identical
            has_req_diff = any(s.get("heading") == "diff (requested)" for s in sections)
            if diff_text and not has_req_diff:
                sections.append(
                    {
                        "heading": "diff",
                        "body": diff_text,
                        "style": "diff",
                        "meta": {"path": ri.get("file_path")},
                    }
                )
            elif diff_text and has_req_diff and status == "completed":
                # Rename requested → applied result is same; keep one
                pass
            if not summary_bits:
                summary_bits.append(f"edit {_short_path(ri.get('file_path'))}")

        elif ro_type == "Bash" or kind == "execute":
            out = _bash_output_text(
                ro if isinstance(ro, dict) else {},
                update,
                sess_dir=sess_dir,
                tool_call_id=update.get("toolCallId"),
                max_file_chars=file_cap,
            )
            err = _bytes_or_str(ro.get("stderr")) if isinstance(ro, dict) else ""
            code = ro.get("exit_code") if isinstance(ro, dict) else None
            timed_out = ro.get("timed_out") if isinstance(ro, dict) else None
            truncated = ro.get("truncated") if isinstance(ro, dict) else None
            total_bytes = ro.get("total_bytes") if isinstance(ro, dict) else None
            of_path = _resolve_output_file_path(
                (ro.get("output_file") if isinstance(ro, dict) else None) or "",
                sess_dir=sess_dir,
                tool_call_id=update.get("toolCallId"),
            )
            # Prefer full terminal log over short "Background task started" stubs
            if of_path is not None and (not out or len(out) < 200 or out.startswith("Background task")):
                file_text = _read_text_file_capped(of_path, max_chars=file_cap)
                if file_text is not None and file_text.strip() and len(file_text) > len(out or ""):
                    out = file_text
            if status == "in_progress" and not (out and len(out) > 200):
                sections.append({"heading": "progress", "body": "running… (partial output below)", "style": "dim"})
            if code is not None and status == "completed":
                sections.append({"heading": "exit", "body": str(code), "style": "meta" if code == 0 else "err"})
            elif code is not None and status == "in_progress":
                # Grok sometimes pre-fills exit_code=0 while still streaming — show as tentative
                sections.append({"heading": "exit (tentative)", "body": str(code), "style": "dim"})
            meta_bits = []
            if timed_out:
                meta_bits.append("timed_out")
            if truncated:
                meta_bits.append("truncated")
            if total_bytes is not None:
                meta_bits.append(f"{total_bytes} bytes")
            if of_path is not None:
                meta_bits.append(f"log={of_path}")
                sections.append(
                    {
                        "heading": "output_file",
                        "body": str(of_path),
                        "style": "meta",
                        "meta": {"path": str(of_path), "artifact": True},
                    }
                )
            if meta_bits:
                sections.append({"heading": "stream", "body": " · ".join(meta_bits), "style": "meta"})
            if out:
                body, note = _cap(out)
                sections.append(
                    {
                        "heading": "stdout" if status == "completed" else "stdout (live)",
                        "body": body + (f"\n{note}" if note else ""),
                        "style": "shell",
                    }
                )
            elif status == "in_progress":
                sections.append(
                    {
                        "heading": "stdout (live)",
                        "body": "(no output yet — command still running)",
                        "style": "dim",
                    }
                )
            if err and err.strip():
                body, note = _cap(err)
                sections.append({"heading": "stderr", "body": body + (f"\n{note}" if note else ""), "style": "err"})

        elif ro_type == "ListDir":
            lc = (ro.get("Content") or {}) if isinstance(ro, dict) else {}
            listing = lc.get("content") or _content_blocks_text(update.get("content"))
            if not listing and isinstance(ro, dict):
                listing = ro.get("output_for_prompt") or ""
            body, note = _cap(_bytes_or_str(listing))
            if body:
                sections.append({"heading": "listing", "body": body + (f"\n{note}" if note else ""), "style": "code"})

        elif ro_type == "Todo" or variant in ("TodoWrite",):
            pass  # todos already rendered from input; skip noisy JSON echo
        else:
            # Generic payload — always surface something useful while running
            extra = _content_blocks_text(update.get("content"))
            if not extra and isinstance(ro, dict):
                extra = _bytes_or_str(ro.get("output_for_prompt")) or _bytes_or_str(ro.get("output"))
            if not extra and ro:
                extra = json.dumps(ro, ensure_ascii=False, indent=2) if isinstance(ro, dict) else _bytes_or_str(ro)
            if extra and extra.strip() and extra.strip() not in ("{'type': 'text', 'text': ''}", "[]", "{}"):
                body, note = _cap(extra)
                if body.strip():
                    sections.append(
                        {
                            "heading": "output" if status == "completed" else "output (live)",
                            "body": body + (f"\n{note}" if note else ""),
                            "style": "code",
                        }
                    )

    # Last resort: never leave an in_progress tool as only a label
    if not sections and (status == "in_progress" or phase == "merged"):
        dump = _generic_input_dump(ri) or _generic_input_dump(
            {k: update.get(k) for k in ("title", "toolName", "toolCallId", "status", "kind") if update.get(k)}
        )
        if dump:
            sections.append({"heading": "raw", "body": dump, "style": "code"})
        if isinstance(ro, dict) and ro:
            try:
                ro_dump = json.dumps(ro, ensure_ascii=False, indent=2)
            except Exception:
                ro_dump = str(ro)
            if len(ro_dump) > 12000:
                ro_dump = ro_dump[:12000] + "\n…"
            sections.append({"heading": "rawOutput", "body": ro_dump, "style": "code"})

    summary = " · ".join(summary_bits) if summary_bits else (title[:100] if title else label)
    # Avoid summary == label noise for in_progress (user's complaint case)
    if summary == label and ri.get("command"):
        one = " ".join(str(ri["command"]).split())
        summary = f"$ {one[:117]}…" if len(one) > 120 else f"$ {one}"
    return {
        "role": "tool",
        "label": label,
        "kind": kind or (variant.lower() if isinstance(variant, str) else "") or "tool",
        "variant": variant,
        "title": title,
        "status": status,
        "summary": summary,
        "sections": sections,
        "tool_call_id": update.get("toolCallId"),
        "phase": phase,
        "raw_input": ri,
        "raw_output": ro if isinstance(ro, dict) else {},
    }


def _ro_type(update: dict | None) -> str:
    if not update or not isinstance(update, dict):
        return ""
    ro = update.get("rawOutput")
    if isinstance(ro, dict):
        return str(ro.get("type") or "")
    return ""


def _is_background_start_update(update: dict | None) -> bool:
    """Grok marks background shell handoff as status=completed with this RO type — not final output."""
    return _ro_type(update) == "BackgroundTaskStarted"


def merge_tool_trace(
    start_update: dict | None,
    result_updates: list[dict],
    *,
    sess_dir: Path | None = None,
    max_output_file_chars: int | None = None,
    full_detail: bool = True,
) -> dict:
    """Merge tool_call + subsequent tool_call_update(s) into one readable block.

    Does not treat BackgroundTaskStarted as a final result; prefers richest Bash /
    terminal-log payload so long-running tools get one accurate block.
    """
    # Prefer real completed results; ignore "completed" background handoffs
    best = None
    bg_start = None
    in_progress_list: list[dict] = []
    for u in result_updates:
        if _is_background_start_update(u):
            bg_start = u
            # Still useful for output_file / command, but not as primary "done" status
            in_progress_list.append(u)
            continue
        if u.get("status") == "completed":
            best = u
        elif u.get("status") == "in_progress" or u.get("rawOutput") or u.get("content"):
            in_progress_list.append(u)
        elif u.get("kind") or u.get("rawInput"):
            in_progress_list.append(u)

    def _richness(u: dict) -> int:
        score = 0
        ro = u.get("rawOutput")
        if isinstance(ro, dict):
            score += 10
            if ro.get("type") == "BackgroundTaskStarted":
                score -= 50  # never win on richness alone
            for k in ("output_for_prompt", "output", "stdout", "FileContent", "Content", "stderr", "command"):
                v = ro.get(k)
                if v not in (None, "", [], {}):
                    score += 5 + min(len(_bytes_or_str(v)), 50000) // 200
            of = ro.get("output_file")
            if of and sess_dir is not None:
                path = _resolve_output_file_path(
                    of if isinstance(of, str) else "",
                    sess_dir=sess_dir,
                    tool_call_id=u.get("toolCallId") if isinstance(u.get("toolCallId"), str) else None,
                )
                if path is not None:
                    try:
                        score += 20 + min(path.stat().st_size, 500_000) // 500
                    except OSError:
                        score += 5
        if u.get("content"):
            score += 3
        if u.get("rawInput"):
            score += 4
        if u.get("title"):
            score += 1
        if u.get("status") == "completed" and not _is_background_start_update(u):
            score += 15
        return score

    richest_ip = max(in_progress_list, key=_richness) if in_progress_list else None
    # Prefer true completed; else richest stream; never prefer bg-start alone if we have Bash chunks
    if best is not None:
        primary = best
    elif richest_ip is not None:
        primary = richest_ip
    elif result_updates:
        primary = result_updates[-1]
    else:
        primary = {}
    # Overlay start input onto primary for full context
    merged = dict(primary)
    if start_update:
        ri = start_update.get("rawInput") or start_update.get("input")
        # Prefer start's full input; streaming updates often omit it
        if ri:
            merged["rawInput"] = ri
        if start_update.get("title"):
            # Prefer non-empty title from start (updates often have title="")
            if not (merged.get("title") or "").strip():
                merged["title"] = start_update.get("title")
        if start_update.get("toolName") and not merged.get("toolName"):
            merged["toolName"] = start_update.get("toolName")
        if start_update.get("kind") and not merged.get("kind"):
            merged["kind"] = start_update.get("kind")
        if start_update.get("locations") and not merged.get("locations"):
            merged["locations"] = start_update.get("locations")
        if start_update.get("toolCallId") and not merged.get("toolCallId"):
            merged["toolCallId"] = start_update.get("toolCallId")

    # Carry richest streaming / bg-start fields when primary is sparse or is still bg-start
    donors = [u for u in (richest_ip, bg_start) if u and u is not primary]
    for donor in donors:
        if not merged.get("kind") and donor.get("kind"):
            merged["kind"] = donor.get("kind")
        if not merged.get("rawInput") and donor.get("rawInput"):
            merged["rawInput"] = donor.get("rawInput")
        if not (merged.get("title") or "").strip() and donor.get("title"):
            merged["title"] = donor.get("title")
        if not merged.get("locations") and donor.get("locations"):
            merged["locations"] = donor.get("locations")
        if donor.get("content"):
            if not any(
                isinstance(b, dict) and b.get("type") == "diff" for b in (merged.get("content") or [])
            ):
                if any(
                    isinstance(b, dict) and b.get("type") == "diff" for b in (donor.get("content") or [])
                ):
                    merged["content"] = donor.get("content")
        mro = merged.get("rawOutput") if isinstance(merged.get("rawOutput"), dict) else {}
        dro = donor.get("rawOutput") if isinstance(donor.get("rawOutput"), dict) else {}
        if not dro:
            continue
        # Prefer Bash (or any non-BackgroundTaskStarted) RO over handoff-only RO
        if _ro_type(merged) == "BackgroundTaskStarted" and dro.get("type") not in (
            None,
            "",
            "BackgroundTaskStarted",
        ):
            combo = dict(mro)
            combo.update(dro)
            merged["rawOutput"] = combo
            continue
        if dro and (
            not mro
            or _ro_type(merged) == "BackgroundTaskStarted"
            or (
                not _bytes_or_str(mro.get("output_for_prompt") or mro.get("output") or mro.get("stdout"))
                and _bytes_or_str(dro.get("output_for_prompt") or dro.get("output") or dro.get("stdout"))
            )
        ):
            combo = dict(dro)
            combo.update({k: v for k, v in mro.items() if v not in (None, "", [], {})})
            a = _bytes_or_str(mro.get("output_for_prompt") or mro.get("output") or mro.get("stdout"))
            b = _bytes_or_str(dro.get("output_for_prompt") or dro.get("output") or dro.get("stdout"))
            if len(b) > len(a):
                for k in ("output_for_prompt", "output", "stdout"):
                    if dro.get(k) not in (None, "", [], {}):
                        combo[k] = dro.get(k)
                        break
            # Preserve output_file from bg start if missing
            if not combo.get("output_file") and mro.get("output_file"):
                combo["output_file"] = mro.get("output_file")
            if not combo.get("output_file") and dro.get("output_file"):
                combo["output_file"] = dro.get("output_file")
            merged["rawOutput"] = combo

    # Promote to Bash for formatting when we have shell signals but RO type is still handoff
    mro = merged.get("rawOutput") if isinstance(merged.get("rawOutput"), dict) else {}
    if mro.get("type") == "BackgroundTaskStarted" or (
        not mro.get("type")
        and (
            mro.get("output_file")
            or (start_update or {}).get("title") in ("run_terminal_command", "bash", "shell")
            or ((start_update or {}).get("rawInput") or {}).get("command")
        )
    ):
        mro = dict(mro)
        if mro.get("type") == "BackgroundTaskStarted":
            # Keep output_file; present as Bash so stdout path + log read runs
            mro["type"] = "Bash"
            if not merged.get("kind"):
                merged["kind"] = "execute"
        elif not mro.get("type") and (
            mro.get("output_file") or ((start_update or {}).get("rawInput") or {}).get("command")
        ):
            mro["type"] = "Bash"
            if not merged.get("kind"):
                merged["kind"] = "execute"
        merged["rawOutput"] = mro

    # Terminal log size (for status): if we have real log bytes, treat as completed once
    # the turn assembler flushes (we only merge at turn boundaries now).
    log_bytes = 0
    tid_for_log = merged.get("toolCallId") or (start_update or {}).get("toolCallId")
    of_raw = mro.get("output_file") if isinstance(mro, dict) else None
    if sess_dir is not None:
        log_path = _resolve_output_file_path(
            of_raw if isinstance(of_raw, str) else "",
            sess_dir=sess_dir,
            tool_call_id=tid_for_log if isinstance(tid_for_log, str) else None,
        )
        if log_path is not None:
            try:
                log_bytes = log_path.stat().st_size
            except OSError:
                log_bytes = 0

    # Status: true completed wins; else if we have a non-trivial terminal log, seal as completed
    # (background tools often never emit a second completed). Else keep stream status.
    if best is not None:
        merged["status"] = "completed"
    elif log_bytes > 64:
        merged["status"] = "completed"
    elif best is None and bg_start is not None and richest_ip is bg_start and log_bytes <= 64:
        merged["status"] = "in_progress"
    elif richest_ip is not None and not merged.get("status"):
        merged["status"] = richest_ip.get("status") or "in_progress"

    # Only start exists (tool just kicked off)
    if not result_updates and start_update:
        merged = dict(start_update)
        if not merged.get("status"):
            merged["status"] = "in_progress"

    file_cap = TOOL_FULL_CHARS if max_output_file_chars is None else max_output_file_chars
    block = format_tool_block_from_update(
        merged,
        phase="merged",
        sess_dir=sess_dir,
        max_output_file_chars=file_cap,
        full_detail=full_detail,
    )
    block["kind_phase"] = "trace"
    return block


def build_timeline(sess_dir: Path, limit: int = 5000, hide_phases: bool = True) -> list[dict]:
    items: list[dict] = []

    for ev in iter_jsonl(sess_dir / "events.jsonl", max_lines=limit):
        if ev.get("_parse_error"):
            continue
        etype = ev.get("type", "event")
        cat = categorize_event(etype)
        if hide_phases and cat == "phase":
            continue
        items.append(
            {
                "source": "events",
                "ts": ev.get("ts"),
                "sort_key": ev.get("ts") or "",
                "kind": etype,
                "category": cat,
                "title": format_event_title(ev),
                "detail": summarize_event(ev),
                "raw": ev,
            }
        )

    for up in iter_jsonl(sess_dir / "updates.jsonl", max_lines=limit):
        if up.get("_parse_error"):
            continue
        params = up.get("params") or {}
        update = params.get("update") or {}
        su = update.get("sessionUpdate") or update.get("kind") or up.get("method", "update")
        meta = params.get("_meta") or {}
        agent_ms = meta.get("agentTimestampMs") or (update.get("_meta") or {}).get("agentTimestampMs")
        ts_iso = None
        if agent_ms:
            try:
                ts_iso = datetime.fromtimestamp(agent_ms / 1000, tz=timezone.utc).isoformat()
            except Exception:
                pass
        if not ts_iso and up.get("timestamp"):
            try:
                ts = up["timestamp"]
                if ts > 1e12:
                    ts = ts / 1000
                ts_iso = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
            except Exception:
                pass
        # Synthetic injections — not real user turns (hide from timeline)
        if su == "user_message_chunk" and is_system_reminder_user_update(update):
            continue
        cat = categorize_update(su)
        items.append(
            {
                "source": "updates",
                "ts": ts_iso,
                "sort_key": ts_iso or str(up.get("timestamp") or ""),
                "kind": su,
                "category": cat,
                "title": format_update_title(update, su),
                "detail": summarize_update(update, su),
                "raw": up,
            }
        )

    items.sort(key=lambda x: x.get("sort_key") or "")
    return items


def _subagent_chat_block(
    update: dict,
    su: str,
    *,
    description: str | None = None,
    subagent_type: str | None = None,
    model: str | None = None,
) -> dict:
    """Lightweight chat marker for spawn/finish (summary + child id only).

    Optional ``description`` / ``subagent_type`` / ``model`` override the update
    (used to fill finish gaps from a prior spawn).
    """
    # Work on a shallow copy so enrichment does not mutate the stream update
    src = dict(update)
    if description is not None:
        src["description"] = description
    if subagent_type is not None:
        src["subagent_type"] = subagent_type
    if model is not None:
        src["model"] = model

    child = _subagent_child_id(src)
    title = format_update_title(src, su)
    detail = summarize_update(src, su)
    text = title
    if detail:
        # Avoid repeating the whole title when detail is mostly redundant
        text = f"{title}\n{detail}" if detail not in title else title
    # Cap block text so 87 children stay cheap to render
    if len(text) > 600:
        text = text[:599] + "…"
    ppid = src.get("parent_prompt_id")
    if not isinstance(ppid, str) or not ppid:
        ppid = None
    stype = src.get("subagent_type")
    if not isinstance(stype, str) or not stype:
        stype = None
    desc = src.get("description")
    if not isinstance(desc, str) or not desc:
        desc = None
    status = src.get("status")
    if not isinstance(status, str) or not status:
        status = None
    model_out = src.get("model")
    if not isinstance(model_out, str) or not model_out:
        model_out = None
    return {
        "role": "subagent",
        "text": text,
        "kind": "spawn" if su == "subagent_spawned" else "finish",
        "sessionUpdate": su,
        "child_session_id": child,
        "parent_prompt_id": ppid,
        "subagent_type": stype,
        "description": desc,
        "model": model_out,
        "status": status,
        "duration_ms": _coerce_int(src.get("duration_ms")),
        "tool_calls": _coerce_int(src.get("tool_calls")),
        "output_preview": (
            _truncate_preview(src.get("output"))
            if su == "subagent_finished"
            else None
        ),
        # Placeholder for optional full child embed (see build_chat_view)
        "embedded": None,
    }


def build_chat_view(
    sess_dir: Path,
    limit: int | None = None,
    *,
    max_output_file_chars: int | None = None,
    full_detail: bool = True,
    embed_child_chats: bool | None = None,
    _embed_depth: int = 0,
) -> list[dict]:
    """Build readable chat + tool traces from updates.jsonl.

    Tool calls are merged by toolCallId into **one block per tool**, finalized only
    when the turn completes (turn_completed), the next user prompt starts, or the
    stream ends — never on the first status=completed (background handoffs).

    full_detail=True keeps full tool bodies for UI expand and exports.

    Subagent spawn/finish become lightweight ``role=subagent`` markers (summary +
    child id) so parent chat does not drop child work. Full child chat bodies are
    **not** loaded by default (lazy — parents with 87 children stay cheap). Set
    ``embed_child_chats=True`` or env ``GROK_ALT_EMBED_CHILD_CHATS=1`` to nest
    ``build_chat_view(child_dir)`` under finish markers (depth-capped).
    """
    if limit is None:
        limit = CHAT_VIEW_MAX_LINES if CHAT_VIEW_MAX_LINES > 0 else None
    # iter_jsonl: None max_lines = no limit
    max_lines = limit if limit and limit > 0 else None
    file_cap = TOOL_FULL_CHARS if max_output_file_chars is None else max_output_file_chars
    if embed_child_chats is None:
        embed_child_chats = _env_flag_truthy("GROK_ALT_EMBED_CHILD_CHATS")
    # Never re-embed recursively beyond one level (and never when depth already >0
    # unless explicitly requested via env on the top-level call only).
    do_embed = bool(embed_child_chats) and _embed_depth < 1

    messages: list[dict] = []
    buf_user: list[str] = []
    buf_agent: list[str] = []
    # toolCallId -> {"start": update|None, "updates": [update, ...]}
    open_tools: dict[str, dict] = {}
    tool_order: list[str] = []  # preserve first-seen order for orphan flushes
    # Finish markers inherit description/type from prior spawn (same child)
    spawn_meta: dict[str, dict] = {}

    def flush_user():
        nonlocal buf_user
        if buf_user:
            messages.append({"role": "user", "text": "".join(buf_user)})
            buf_user = []

    def flush_agent():
        nonlocal buf_agent
        if buf_agent:
            messages.append({"role": "assistant", "text": "".join(buf_agent)})
            buf_agent = []

    def flush_tool(tid: str) -> None:
        slot = open_tools.pop(tid, None)
        if not slot:
            return
        if tid in tool_order:
            tool_order.remove(tid)
        block = merge_tool_trace(
            slot.get("start"),
            slot.get("updates") or [],
            sess_dir=sess_dir,
            max_output_file_chars=file_cap,
            full_detail=full_detail,
        )
        messages.append(block)

    def flush_all_tools():
        for tid in list(tool_order):
            flush_tool(tid)
        open_tools.clear()
        tool_order.clear()

    def emit_subagent_marker(update: dict, su: str) -> None:
        # Keep open tools across subagent lifecycle (child is separate session).
        flush_user()
        flush_agent()
        child = _subagent_child_id(update)
        sid = update.get("subagent_id")
        if not isinstance(sid, str) or not sid:
            sid = None
        if su == "subagent_spawned":
            desc = update.get("description")
            if not isinstance(desc, str) or not desc:
                desc = None
            stype = update.get("subagent_type")
            if not isinstance(stype, str) or not stype:
                stype = None
            model = update.get("model") if isinstance(update.get("model"), str) else None
            _remember_spawn_meta(
                spawn_meta,
                child=child,
                sid=sid,
                description=desc,
                subagent_type=stype,
                model=model,
            )
            block = _subagent_chat_block(update, su)
        else:
            prior = _lookup_spawn_meta(spawn_meta, child=child, sid=sid)
            desc, stype, model = _enrich_finish_fields(update, prior)
            block = _subagent_chat_block(
                update,
                su,
                description=desc,
                subagent_type=stype,
                model=model,
            )
        # Optional full child embed (opt-in only — never default for large fan-out).
        if do_embed and su == "subagent_finished":
            child_id = block.get("child_session_id")
            if isinstance(child_id, str) and child_id:
                child_dir = resolve_session(child_id)
                if child_dir is not None and child_dir.is_dir():
                    try:
                        block["embedded"] = build_chat_view(
                            child_dir,
                            limit=limit,
                            max_output_file_chars=file_cap,
                            full_detail=full_detail,
                            embed_child_chats=False,
                            _embed_depth=_embed_depth + 1,
                        )
                    except Exception:
                        block["embedded"] = None
        messages.append(block)

    for up in iter_jsonl(sess_dir / "updates.jsonl", max_lines=max_lines):
        if up.get("_parse_error"):
            continue
        update = ((up.get("params") or {}).get("update")) or {}
        su = update.get("sessionUpdate")
        if su == "user_message_chunk":
            chunk = user_message_chunk_text(update)
            # Background-task / hook injections — not real user turns
            if is_system_reminder_text(chunk):
                continue
            # Next user turn: seal prior tools with everything collected so far
            flush_all_tools()
            flush_agent()
            buf_user.append(chunk)
        elif su == "agent_message_chunk":
            # Keep tools open across agent text within the same turn (accuracy > live partials)
            flush_user()
            buf_agent.append(((update.get("content") or {}).get("text")) or "")
        elif su == "tool_call":
            flush_user()
            flush_agent()
            tid = update.get("toolCallId") or f"_anon_{len(tool_order)}"
            if tid not in open_tools:
                open_tools[tid] = {"start": update, "updates": []}
                tool_order.append(tid)
            else:
                # Same id again: keep accumulating (do not emit a second block)
                open_tools[tid]["start"] = update
        elif su == "tool_call_update":
            tid = update.get("toolCallId") or (tool_order[-1] if tool_order else None)
            if not tid:
                flush_user()
                flush_agent()
                messages.append(
                    format_tool_block_from_update(
                        update,
                        phase="result",
                        sess_dir=sess_dir,
                        max_output_file_chars=file_cap,
                        full_detail=full_detail,
                    )
                )
                continue
            if tid not in open_tools:
                open_tools[tid] = {"start": None, "updates": []}
                tool_order.append(tid)
            open_tools[tid]["updates"].append(update)
            # Do NOT flush on status=completed — wait for turn_completed / next user / EOF
        elif su in ("subagent_spawned", "subagent_finished"):
            emit_subagent_marker(update, su)
        elif su == "turn_completed":
            flush_all_tools()
            flush_user()
            flush_agent()
            messages.append({"role": "system", "text": "— turn completed —"})

    flush_all_tools()
    flush_user()
    flush_agent()

    # Drop any user rows that are only system-reminder (belt-and-suspenders)
    messages = [
        m
        for m in messages
        if not (
            m.get("role") == "user"
            and is_system_reminder_text(m.get("text") or "")
        )
    ]

    if messages:
        return messages

    for row in iter_jsonl(sess_dir / "chat_history.jsonl", max_lines=max_lines):
        if row.get("_parse_error"):
            continue
        role = row.get("type") or row.get("role") or "unknown"
        content = row.get("content")
        if isinstance(content, list):
            texts = []
            for block in content:
                if isinstance(block, dict) and block.get("text"):
                    texts.append(block["text"])
                elif isinstance(block, str):
                    texts.append(block)
            content = "\n".join(texts)
        elif not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False) if content is not None else ""
        if role in ("user", "human") and is_system_reminder_text(content):
            continue
        messages.append({"role": role, "text": content})
    return messages


def prompt_turn_status(sess_dir: Path, prompt_index: int, *, limit: int | None = None) -> dict:
    """Whether a user prompt/turn has finished in updates.jsonl.

    A turn is complete when we have seen ``turn_completed`` after that prompt and
    before the next user prompt, **or** a later user prompt has started (prior turn
    was sealed). The latest turn is incomplete until ``turn_completed`` (or EOF with
    no open tools — still treated incomplete if tools were in flight without turn_completed).

    Returns dict: complete (bool), reason (str), saw_turn_completed (bool), has_later_user (bool).
    """
    if limit is None:
        limit = CHAT_VIEW_MAX_LINES if CHAT_VIEW_MAX_LINES > 0 else None
    max_lines = limit if limit and limit > 0 else None

    current_prompt = -1
    in_user_chunk = False
    saw_turn_completed_for_target = False
    has_later_user = False
    open_tools_after_target = False
    tool_ids_open: set[str] = set()

    for up in iter_jsonl(sess_dir / "updates.jsonl", max_lines=max_lines):
        if up.get("_parse_error"):
            continue
        update = ((up.get("params") or {}).get("update")) or {}
        su = update.get("sessionUpdate")
        if su == "user_message_chunk":
            if is_system_reminder_user_update(update):
                continue
            if not in_user_chunk:
                current_prompt += 1
                in_user_chunk = True
                if current_prompt > prompt_index:
                    has_later_user = True
                    break
            continue
        if su:
            in_user_chunk = False
        if current_prompt < prompt_index:
            continue
        if current_prompt > prompt_index:
            has_later_user = True
            break
        # current_prompt == prompt_index
        if su == "tool_call":
            tid = update.get("toolCallId")
            if tid:
                tool_ids_open.add(tid)
        elif su == "tool_call_update":
            tid = update.get("toolCallId")
            if tid:
                tool_ids_open.add(tid)
            # BackgroundTaskStarted is not "tools done"
            if (
                update.get("status") == "completed"
                and not _is_background_start_update(update)
                and tid
            ):
                pass  # still wait for turn_completed for accuracy
        elif su == "turn_completed":
            saw_turn_completed_for_target = True
            tool_ids_open.clear()

    if has_later_user:
        return {
            "complete": True,
            "reason": "later_user_prompt",
            "saw_turn_completed": saw_turn_completed_for_target,
            "has_later_user": True,
        }
    if saw_turn_completed_for_target:
        return {
            "complete": True,
            "reason": "turn_completed",
            "saw_turn_completed": True,
            "has_later_user": False,
        }
    open_tools_after_target = bool(tool_ids_open)
    return {
        "complete": False,
        "reason": "turn_in_progress" if (current_prompt >= prompt_index) else "prompt_not_found",
        "saw_turn_completed": False,
        "has_later_user": False,
        "open_tool_ids": len(tool_ids_open),
    }


class TurnIncompleteError(RuntimeError):
    """Raised when exporting a turn that has not finished yet."""

    def __init__(self, prompt_index: int, status: dict):
        self.prompt_index = prompt_index
        self.status = status
        super().__init__(
            f"Turn {prompt_index + 1} is still in progress "
            f"({status.get('reason', 'unknown')}). Wait until the agent finishes, then export."
        )


def session_overview(sess_dir: Path) -> dict:
    summary = load_json(sess_dir / "summary.json") or {}
    signals = load_json(sess_dir / "signals.json") or {}
    event_types: dict[str, int] = {}
    for ev in iter_jsonl(sess_dir / "events.jsonl", max_lines=10000):
        if ev.get("_parse_error"):
            continue
        t = ev.get("type", "?")
        event_types[t] = event_types.get(t, 0) + 1
    update_types: dict[str, int] = {}
    for up in iter_jsonl(sess_dir / "updates.jsonl", max_lines=10000):
        if up.get("_parse_error"):
            continue
        su = ((up.get("params") or {}).get("update") or {}).get("sessionUpdate") or up.get("method") or "?"
        update_types[su] = update_types.get(su, 0) + 1
    return {
        "summary": summary,
        "signals": signals,
        "event_types": dict(sorted(event_types.items(), key=lambda x: -x[1])),
        "update_types": dict(sorted(update_types.items(), key=lambda x: -x[1])),
        "path": str(sess_dir),
        "files": sorted(p.name for p in sess_dir.iterdir() if p.is_file()),
    }


def search_unified_log(
    q: str = "",
    msg: str = "",
    src: str = "",
    sid: str = "",
    limit: int = 200,
) -> list[dict]:
    if not UNIFIED_LOG.exists():
        return []
    q_l = q.lower().strip()
    msg_l = msg.lower().strip()
    src_l = src.lower().strip()
    sid_l = sid.strip()
    lines = UNIFIED_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    hits: list[dict] = []
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if sid_l and (obj.get("sid") or "") != sid_l:
            continue
        if src_l and src_l not in (obj.get("src") or "").lower():
            continue
        if msg_l and msg_l not in (obj.get("msg") or "").lower():
            continue
        if q_l and q_l not in json.dumps(obj, ensure_ascii=False).lower():
            continue
        hits.append(obj)
        if len(hits) >= limit:
            break
    hits.reverse()
    return hits


def fmt_time(ts: str | None) -> str:
    if not ts:
        return "—"
    try:
        d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return d.strftime("%H:%M:%S")
    except Exception:
        return str(ts)[11:19] if len(str(ts)) > 19 else str(ts)[:8]


def fmt_date(ts: str | None) -> str:
    if not ts:
        return ""
    try:
        d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return d.strftime("%b %d %H:%M")
    except Exception:
        return str(ts)[:16]


def iter_prompt_turn_updates(sess_dir: Path, limit: int = 5000):
    """Yield (prompt_index, update_dict, sessionUpdate) for each updates.jsonl row.

    prompt_index matches build_chat_view user prompts: 0 = first user message,
    1 = second, …  -1 = before any user prompt (rare system/setup only).
    """
    current_prompt = -1
    in_user_chunk = False
    for up in iter_jsonl(sess_dir / "updates.jsonl", max_lines=limit):
        if up.get("_parse_error"):
            continue
        update = ((up.get("params") or {}).get("update")) or {}
        su = update.get("sessionUpdate")
        if su == "user_message_chunk":
            if is_system_reminder_user_update(update):
                # Keep prior turn index; do not open a fake user turn
                yield current_prompt, update, su
                continue
            if not in_user_chunk:
                current_prompt += 1
                in_user_chunk = True
        elif su:
            in_user_chunk = False
        yield current_prompt, update, su


def build_session_file_changes(
    sess_dir: Path,
    limit: int = 5000,
    *,
    prompt_index: int | None = None,
) -> dict:
    """Collect code edits grouped by file.

    Args:
        prompt_index: If set (0-based), only edits that happened *after* that user
            prompt and *before* the next user prompt (one chat turn). If None,
            include the whole session.

    Returns dict with files[], totals, plus prompt_index / prompt_count metadata.
    """
    by_path: dict[str, list[dict]] = {}
    order: list[str] = []
    hunk_i = 0
    max_prompt_seen = -1

    def _add_hunk(
        path: str | None,
        old: str,
        new: str,
        tool_call_id: str | None = None,
        *,
        turn: int = -1,
    ) -> None:
        nonlocal hunk_i
        if prompt_index is not None and turn != prompt_index:
            return
        if not path:
            path = "(unknown file)"
        path = str(path)
        if old == new:
            return
        hunk_i += 1
        diff = _unified_diff(old or "", new or "", path)
        if path not in by_path:
            by_path[path] = []
            order.append(path)
        by_path[path].append(
            {
                "index": hunk_i,
                "old": old or "",
                "new": new or "",
                "diff": diff,
                "tool_call_id": tool_call_id,
                "prompt_index": turn,
            }
        )

    for turn, update, su in iter_prompt_turn_updates(sess_dir, limit=limit):
        if turn > max_prompt_seen:
            max_prompt_seen = turn
        if su not in ("tool_call", "tool_call_update"):
            continue
        tid = update.get("toolCallId")
        ri = update.get("rawInput") or {}
        if not isinstance(ri, dict):
            ri = {}
        ro = update.get("rawOutput")
        if not isinstance(ro, dict):
            ro = {}

        # Direct search_replace input on tool_call
        if su == "tool_call" and ri.get("old_string") is not None and ri.get("file_path"):
            _add_hunk(
                ri.get("file_path"),
                ri.get("old_string") or "",
                ri.get("new_string") or "",
                tid,
                turn=turn,
            )
            continue

        if su != "tool_call_update":
            continue

        # Diff blocks in content (preferred for applied edits)
        for block in update.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "diff":
                _add_hunk(
                    block.get("path") or ri.get("file_path"),
                    block.get("oldText") or "",
                    block.get("newText") or "",
                    tid,
                    turn=turn,
                )

        # Completed SearchReplace payload
        if ro.get("type") == "SearchReplace":
            edits = ro.get("EditsApplied") or ro.get("edits") or {}
            if isinstance(edits, dict):
                _add_hunk(
                    ri.get("file_path"),
                    edits.get("old_string") or edits.get("oldText") or "",
                    edits.get("new_string") or edits.get("newText") or "",
                    tid,
                    turn=turn,
                )
        elif ri.get("variant") in ("SearchReplace",) or update.get("kind") == "edit":
            if ri.get("old_string") is not None and ri.get("file_path"):
                has_diff_block = any(
                    isinstance(b, dict) and b.get("type") == "diff" for b in (update.get("content") or [])
                )
                if not has_diff_block:
                    _add_hunk(
                        ri.get("file_path"),
                        ri.get("old_string") or "",
                        ri.get("new_string") or "",
                        tid,
                        turn=turn,
                    )

    files_out: list[dict] = []
    total_added = total_removed = 0
    for path in order:
        hunks = by_path[path]
        # Dedupe identical consecutive hunks (call + update duplicates)
        deduped: list[dict] = []
        seen_sig: set[str] = set()
        for h in hunks:
            sig = f"{h['old']!r}||{h['new']!r}"
            if sig in seen_sig:
                continue
            seen_sig.add(sig)
            deduped.append(h)
        added = removed = 0
        for h in deduped:
            for line in (h.get("diff") or "").splitlines():
                if line.startswith("+") and not line.startswith("+++"):
                    added += 1
                elif line.startswith("-") and not line.startswith("---"):
                    removed += 1
        total_added += added
        total_removed += removed
        files_out.append(
            {
                "path": path,
                "short_path": _short_path(path, 64),
                "hunks": deduped,
                "hunk_count": len(deduped),
                "lines_added": added,
                "lines_removed": removed,
            }
        )

    prompt_count = max_prompt_seen + 1 if max_prompt_seen >= 0 else 0
    return {
        "files": files_out,
        "total_hunks": sum(f["hunk_count"] for f in files_out),
        "total_files": len(files_out),
        "total_added": total_added,
        "total_removed": total_removed,
        "prompt_index": prompt_index,
        "prompt_count": prompt_count,
        "scoped": prompt_index is not None,
    }


_ABS_PATH_RE = re.compile(
    r"(?:^|[\s\"'`=\(\[\{,])("
    r"/(?:Users|home|tmp|var|opt|private|Library)[^\s\"'<>|]+"
    r"|~/(?:[^\s\"'<>|]+))"
)


def _candidate_paths_from_text(text: str) -> list[str]:
    if not text:
        return []
    found: list[str] = []
    for m in _ABS_PATH_RE.finditer(text):
        p = m.group(1).rstrip(".,;:)]}'\"")
        if p:
            found.append(p)
    for m in re.finditer(r"(/(?:Users|home|tmp|var|opt)[^\s\"'<>|]{3,})", text):
        p = m.group(1).rstrip(".,;:)]}'\"")
        if p and p not in found:
            found.append(p)
    return found


def _is_downloadish_path(path: Path | str) -> bool:
    """True for user-facing outputs / media, not arbitrary source we merely read."""
    try:
        p = Path(str(path)).expanduser()
        s = str(p).lower()
        name = p.name.lower()
    except Exception:
        return False
    # Always keep session terminal logs
    if "/terminal/" in s and s.endswith(".log"):
        return True
    # User download / desktop / temp media
    location_ok = any(
        x in s
        for x in (
            "/downloads/",
            "/desktop/",
            "/tmp/",
            "/var/folders/",
            "/grok-turn-exports/",
            "/trace-exports/",
            "/.grok/trace-exports/",
        )
    )
    media_ext = name.endswith(
        (
            ".png",
            ".jpg",
            ".jpeg",
            ".webp",
            ".gif",
            ".mp4",
            ".mov",
            ".webm",
            ".pdf",
            ".tar.gz",
            ".tgz",
            ".zip",
            ".csv",
            ".xlsx",
            ".docx",
            ".pptx",
            ".opus",
            ".mp3",
            ".wav",
        )
    )
    # Explicit export markdown from prior runs is fine; don't vacuum all .md sources
    if name.startswith("turn-") and name.endswith(".md"):
        return True
    if location_ok and (media_ext or name.endswith((".log", ".json", ".txt", ".md", ".html"))):
        return True
    if media_ext and location_ok:
        return True
    # Generated images often land under /var/folders or tmp without "downloads"
    if media_ext and ("/var/folders/" in s or "/tmp/" in s or "/private/var/" in s):
        return True
    return False


def collect_turn_artifacts(sess_dir: Path, tools: list[dict]) -> list[dict]:
    """Filesystem artifacts produced/downloaded this turn (logs + user-facing outputs).

    Intentionally skips source files that were only *read* (skills, repo paths, etc.).
    """
    seen: set[str] = set()
    artifacts: list[dict] = []

    def add(path: Path | str | None, *, kind: str, source: str, force: bool = False) -> None:
        if not path:
            return
        try:
            p = Path(str(path)).expanduser()
            if not p.is_file():
                return
            if not force and not _is_downloadish_path(p):
                return
            # Terminal logs always allowed
            if force or (sess_dir / "terminal") in p.parents or p.parent == (sess_dir / "terminal"):
                pass
            key = str(p.resolve())
        except OSError:
            return
        if key in seen:
            return
        try:
            size = p.stat().st_size
        except OSError:
            return
        if size > 50 * 1024 * 1024:
            return
        seen.add(key)
        artifacts.append(
            {
                "path": key,
                "name": p.name,
                "kind": kind,
                "source": source,
                "size": size,
            }
        )

    for block in tools:
        tid = block.get("tool_call_id")
        if tid:
            add(
                sess_dir / "terminal" / f"{tid}.log",
                kind="terminal_log",
                source=f"tool:{tid}",
                force=True,
            )
        ro = block.get("raw_output") if isinstance(block.get("raw_output"), dict) else {}
        of = ro.get("output_file") if isinstance(ro, dict) else None
        resolved = _resolve_output_file_path(
            of if isinstance(of, str) else "",
            sess_dir=sess_dir,
            tool_call_id=tid if isinstance(tid, str) else None,
        )
        if resolved is not None:
            add(resolved, kind="output_file", source=f"tool:{tid or '?'}", force=True)
        blobs: list[str] = []
        ri = block.get("raw_input")
        if isinstance(ri, dict):
            try:
                blobs.append(json.dumps(ri, ensure_ascii=False))
            except Exception:
                blobs.append(str(ri))
        for sec in block.get("sections") or []:
            if not isinstance(sec, dict):
                continue
            meta = sec.get("meta") or {}
            # Only explicit artifact markers (output_file section), not every read path
            if meta.get("artifact") and sec.get("body"):
                add(sec.get("body"), kind="artifact", source=sec.get("heading") or "section", force=True)
            body = sec.get("body") or ""
            if body:
                blobs.append(body)
        for blob in blobs:
            for cand in _candidate_paths_from_text(blob):
                add(cand, kind="referenced", source=f"tool:{tid or block.get('label') or '?'}")

    return artifacts


def build_turn_bundle(
    sess_dir: Path,
    prompt_index: int,
    *,
    limit: int | None = None,
    require_complete: bool = False,
) -> dict:
    """One user turn as Prompt + Trace (tools/events) + Response + artifacts.

    prompt_index is 0-based and matches build_chat_view user messages and
    build_session_file_changes(prompt_index=…).

    If require_complete is True and the turn has not finished, raises TurnIncompleteError.
    """
    status = prompt_turn_status(sess_dir, prompt_index, limit=limit)
    if require_complete and not status.get("complete"):
        raise TurnIncompleteError(prompt_index, status)

    # Full fidelity: no line-scan default cap; full tool bodies
    msgs = build_chat_view(
        sess_dir,
        limit=limit,
        max_output_file_chars=TOOL_FULL_CHARS,
        full_detail=True,
    )
    prompt_text = ""
    response_parts: list[str] = []
    tools: list[dict] = []
    user_i = -1
    in_turn = False
    for m in msgs:
        role = m.get("role")
        if role == "user":
            user_i += 1
            if user_i == prompt_index:
                in_turn = True
                prompt_text = m.get("text") or ""
                response_parts = []
                tools = []
                continue
            if in_turn and user_i > prompt_index:
                break
        if not in_turn:
            continue
        if role in ("assistant", "agent"):
            t = m.get("text") or ""
            if t:
                response_parts.append(t)
        elif role == "tool":
            tools.append(m)
        elif role == "subagent":
            # Keep child work visible in turn exports (summary marker only by default)
            t = m.get("text") or ""
            if t:
                response_parts.append(t)

    timeline_lines: list[str] = []
    ev_limit = limit if limit and limit > 0 else None
    for ev in iter_jsonl(sess_dir / "events.jsonl", max_lines=ev_limit):
        if ev.get("_parse_error"):
            continue
        tn = ev.get("turn_number")
        if tn is not None:
            try:
                if int(tn) - 1 == prompt_index:
                    timeline_lines.append(
                        f"{fmt_time(ev.get('timestamp') or ev.get('ts'))}  "
                        f"{format_event_title(ev)}"
                    )
            except (TypeError, ValueError):
                pass

    trace_sections: list[str] = []
    for i, block in enumerate(tools, 1):
        label = block.get("label") or block.get("tool_name") or block.get("title") or "tool"
        tool_status = block.get("status") or ""
        summary = block.get("summary") or block.get("title") or ""
        head = f"### Tool {i}: {label}"
        if tool_status:
            head += f" [{tool_status}]"
        lines = [head]
        if summary and summary != label:
            lines.append(summary)
        sections = list(block.get("sections") or [])
        if len(sections) <= 1 and block.get("raw_input"):
            dump = _generic_input_dump(block["raw_input"], max_chars=TOOL_FULL_CHARS)
            if dump and not any(s.get("heading") == "input" for s in sections):
                sections.append({"heading": "input (full)", "body": dump, "style": "code"})
        for sec in sections:
            h = sec.get("heading") or sec.get("style") or "section"
            body = sec.get("body") or ""
            if body and len(body) > TOOL_FULL_CHARS:
                body = body[:TOOL_FULL_CHARS] + f"\n… truncated at {TOOL_FULL_CHARS} chars"
            lines.append(f"\n#### {h}")
            if body:
                style = sec.get("style") or ""
                if style in ("cmd", "shell", "code", "diff", "grep") or "\n" in body:
                    fence = "diff" if style == "diff" else ("bash" if style in ("cmd", "shell") else "")
                    lines.append(f"```{fence}".rstrip())
                    lines.append(body)
                    lines.append("```")
                else:
                    lines.append(body)
        if block.get("content") is not None and not sections:
            content = block.get("content")
            if not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False, indent=2)
            lines.append("\n#### content")
            lines.append("```")
            lines.append(content if len(content) < TOOL_FULL_CHARS else content[:TOOL_FULL_CHARS] + "\n…")
            lines.append("```")
        if tool_status == "in_progress" and len(lines) <= 2:
            lines.append("\n_(tool still running — partial args/output above if available)_")
        trace_sections.append("\n".join(lines))

    if timeline_lines:
        trace_sections.append("### Timeline events\n" + "\n".join(timeline_lines))

    fc_limit = limit if limit and limit > 0 else 50000
    file_changes = build_session_file_changes(sess_dir, prompt_index=prompt_index, limit=fc_limit)
    if file_changes.get("files"):
        fc_lines = ["### File changes this turn"]
        for f in file_changes["files"]:
            path = f.get("path") or "?"
            a = f.get("lines_added") or 0
            r = f.get("lines_removed") or 0
            fc_lines.append(f"- {path}  (+{a} / -{r})")
            for hunk in (f.get("hunks") or [])[:20]:
                diff = hunk.get("diff") or hunk.get("unified") or ""
                if diff:
                    fc_lines.append("```diff")
                    fc_lines.append(diff if len(diff) < 12000 else diff[:12000] + "\n…")
                    fc_lines.append("```")
        trace_sections.append("\n".join(fc_lines))

    artifacts = collect_turn_artifacts(sess_dir, tools)
    response_text = "\n\n".join(response_parts).strip()
    trace_text = "\n\n".join(trace_sections).strip()
    prompt_count = sum(1 for m in msgs if m.get("role") == "user")

    files_md = ""
    if artifacts:
        fl = ["## Files", ""]
        fl.append("Artifacts referenced or produced this turn (copied beside this markdown on export):")
        fl.append("")
        for a in artifacts:
            fl.append(f"- `{a['name']}` — {a['kind']} ({a['size']} bytes)  \n  `{a['path']}`")
        files_md = "\n".join(fl) + "\n\n"

    markdown = (
        f"# Turn {prompt_index + 1}"
        f"{f' / {prompt_count}' if prompt_count else ''}\n\n"
        f"## Prompt\n\n{prompt_text or '_(empty)_'}\n\n"
        f"## Trace\n\n{trace_text or '_(no tool / event trace for this turn)_'}\n\n"
        f"{files_md}"
        f"## Response\n\n{response_text or '_(no agent response yet)_'}\n"
    )

    return {
        "prompt_index": prompt_index,
        "prompt_count": prompt_count,
        "prompt": prompt_text,
        "trace": trace_text,
        "response": response_text,
        "tools": tools,
        "file_changes": file_changes,
        "artifacts": artifacts,
        "markdown": markdown,
        "turn_status": status,
    }


def default_turn_export_dir() -> Path:
    """Directory for turn exports (d key). Default: ~/grok-turn-exports."""
    return TURN_EXPORT_DIR


_SLUG_RE = re.compile(r"[^a-zA-Z0-9]+")


def slugify(text: str | None, *, max_len: int = 36, fallback: str = "session") -> str:
    """Filesystem-safe short slug for export folder/file names."""
    s = " ".join((text or "").split()).strip().lower()
    s = _SLUG_RE.sub("-", s).strip("-")
    if not s:
        s = fallback
    if len(s) > max_len:
        s = s[:max_len].rstrip("-")
    return s or fallback


def session_context_slug(
    sess_dir: Path,
    *,
    session_id: str | None = None,
    session_title: str | None = None,
) -> str:
    """``{title-slug}_{sid8}`` for human-navigable export paths."""
    sid = (session_id or sess_dir.name or "unknown").strip()
    sid8 = sid[:8] if sid else "unknown"
    title = session_title
    if not title:
        try:
            summary_path = sess_dir / "summary.json"
            if summary_path.is_file():
                data = json.loads(summary_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    title = data.get("generated_title") or data.get("title")
        except Exception:
            title = None
    return f"{slugify(title, fallback='session')}_{sid8}"


def turn_folder_name(
    session_slug: str,
    prompt_index: int,
    prompt_text: str | None = None,
) -> str:
    """One folder per turn: ``{session_slug}_turn-NNN_{prompt-slug}``."""
    pslug = slugify(prompt_text, max_len=28, fallback="prompt")
    return f"{session_slug}_turn-{prompt_index + 1:03d}_{pslug}"


def turn_markdown_name(session_slug: str, prompt_index: int) -> str:
    return f"{session_slug}_turn-{prompt_index + 1:03d}.md"


def _unique_child_dir(parent: Path, name: str) -> Path:
    """Return parent/name, or parent/name-2, … if the path already exists."""
    parent.mkdir(parents=True, exist_ok=True)
    candidate = parent / name
    if not candidate.exists():
        return candidate
    n = 2
    while True:
        alt = parent / f"{name}-{n}"
        if not alt.exists():
            return alt
        n += 1


def child_export_folder_name(ref: SessionChildRef) -> str:
    """``{title-or-type-slug}_{sid8}`` for nested child export folders."""
    label = ref.description or ref.subagent_type or ref.title or "child"
    sid8 = (ref.session_id or "unknown")[:8]
    return f"{slugify(str(label), max_len=28, fallback='child')}_{sid8}"


def _append_child_sessions_section(
    md: str,
    entries: list[dict],
    *,
    path_prefix: str = "children",
) -> str:
    """Insert a ``## Child sessions`` section with relative links into turn markdown.

    Each entry: label, rel_path (under path_prefix), optional skipped/reason.
    """
    if not entries:
        return md
    lines = ["## Child sessions", ""]
    for e in entries:
        label = e.get("label") or e.get("session_id") or "child"
        if e.get("skipped"):
            reason = e.get("reason") or "skipped"
            lines.append(f"- {label}: **skipped** ({reason})")
            continue
        rel = e.get("rel_path") or ""
        if path_prefix and not rel.startswith(path_prefix):
            link = f"{path_prefix}/{rel}".replace("//", "/")
        else:
            link = rel
        lines.append(f"- [{label}](./{link})")
        note = e.get("note")
        if note:
            lines.append(f"  - {note}")
    lines.append("")
    section = "\n".join(lines) + "\n"
    if "## Response\n" in md:
        return md.replace("## Response\n", section + "## Response\n", 1)
    return md.rstrip() + "\n\n" + section


def children_for_prompt(
    sess_dir: Path,
    prompt_index: int,
    *,
    graph: SessionGraph | None = None,
    session_id: str | None = None,
) -> list[SessionChildRef]:
    """Children whose **spawn** falls in the given parent prompt turn (strict).

    Association uses :func:`iter_subagent_markers` ``prompt_index`` (stream window
    between this user prompt and the next) — the same ordering as
    :func:`iter_prompt_turn_updates`. Only ``kind==\"spawn\"`` markers assign a
    child to a turn; finish markers do not re-assign.

    Does **not** attach unassigned / pre-prompt children (``prompt_index < 0``);
    those belong only on full-chat mother ``children/`` via
    :func:`unassigned_children_for_session` + ``attach_unassigned_children``.

    When a :class:`SessionGraph` is available, refs reuse graph metadata
    (path, cwd_key, status, …). Ghost / unresolved children still appear so
    export can skip-with-note rather than crash.
    """
    if prompt_index < 0:
        return []
    sid = session_id or sess_dir.name
    markers = iter_subagent_markers(sess_dir)
    ordered_ids: list[str] = []
    marker_by_id: dict[str, dict] = {}
    for m in markers:
        if m.get("kind") != "spawn":
            continue
        if m.get("prompt_index") != prompt_index:
            continue
        cid = m.get("child_session_id")
        if not isinstance(cid, str) or not cid:
            continue
        if cid not in marker_by_id:
            ordered_ids.append(cid)
            marker_by_id[cid] = m

    if not ordered_ids:
        return []

    graph_by_id: dict[str, SessionChildRef] = {}
    if graph is None and sid:
        try:
            graph = build_session_graph()
        except Exception:
            graph = None
    if graph is not None:
        # Immediate + recursive: spawn edges attach to the spawning session id
        for ref in get_children(graph, sid, recursive=True):
            graph_by_id[ref.session_id] = ref

    refs: list[SessionChildRef] = []
    for cid in ordered_ids:
        m = marker_by_id[cid]
        if cid in graph_by_id:
            refs.append(graph_by_id[cid])
            continue
        refs.append(
            _light_child_ref_from_marker(cid, m, parent_id=sid, markers=markers)
        )
    return refs


def child_prompt_assignments(sess_dir: Path) -> dict[str, int]:
    """Map ``child_session_id`` → first spawn ``prompt_index`` in the parent stream.

    Uses :func:`iter_subagent_markers`. ``prompt_index`` is ``-1`` when the spawn
    occurred before any user prompt.
    """
    out: dict[str, int] = {}
    for m in iter_subagent_markers(sess_dir):
        if m.get("kind") != "spawn":
            continue
        cid = m.get("child_session_id")
        if not isinstance(cid, str) or not cid or cid in out:
            continue
        pi = m.get("prompt_index")
        try:
            out[cid] = int(pi) if pi is not None else -1
        except (TypeError, ValueError):
            out[cid] = -1
    return out


def _light_child_ref_from_marker(
    cid: str,
    m: dict,
    *,
    parent_id: str,
    markers: list[dict] | None = None,
) -> SessionChildRef:
    """Build a :class:`SessionChildRef` from a spawn marker + optional disk resolve."""
    path = resolve_session(cid)
    cwd_key = None
    title = m.get("description") or cid
    session_kind = None
    updated_at = None
    if path is not None:
        cwd_key = path.parent.name
        try:
            fields = load_session_summary_fields(path)
            title = (
                fields.get("generated_title")
                or fields.get("session_summary")
                or title
            )
            session_kind = fields.get("session_kind")
            updated_at = fields.get("updated_at") or fields.get("created_at")
        except Exception:
            pass
    status = None
    if markers:
        for fm in markers:
            if fm.get("kind") == "finish" and fm.get("child_session_id") == cid:
                st = fm.get("status")
                if isinstance(st, str) and st:
                    status = st
    return SessionChildRef(
        session_id=cid,
        cwd_key=cwd_key,
        path=str(path) if path is not None else None,
        title=title if isinstance(title, str) else cid,
        session_kind=session_kind,
        subagent_type=m.get("subagent_type"),
        description=m.get("description"),
        status=status,
        parent_prompt_id=m.get("parent_prompt_id"),
        duration_ms=m.get("duration_ms"),
        tool_calls=m.get("tool_calls"),
        updated_at=updated_at if isinstance(updated_at, str) else None,
        edge_source="spawn",
        immediate_parent_id=parent_id,
    )


def unassigned_children_for_session(
    sess_dir: Path,
    *,
    graph: SessionGraph | None = None,
    session_id: str | None = None,
) -> list[SessionChildRef]:
    """Children linked to the session but not assigned to any prompt window.

    Includes spawns with ``prompt_index < 0`` (before the first user prompt) and
    graph children with no non-negative spawn assignment. Used only for full-chat
    mother ``children/`` (never single-turn ``d``; range defaults off).
    """
    sess_dir = Path(sess_dir)
    sid = session_id or sess_dir.name
    if graph is None:
        try:
            graph = build_session_graph()
        except Exception:
            graph = None

    assigned = child_prompt_assignments(sess_dir)
    assigned_ok = {c for c, pi in assigned.items() if isinstance(pi, int) and pi >= 0}

    out: list[SessionChildRef] = []
    seen: set[str] = set()
    markers = iter_subagent_markers(sess_dir)

    graph_by_id: dict[str, SessionChildRef] = {}
    if graph is not None:
        for ref in get_children(graph, sid, recursive=False):
            graph_by_id[ref.session_id] = ref

    # Spawns before any user prompt
    for m in markers:
        if m.get("kind") != "spawn":
            continue
        cid = m.get("child_session_id")
        if not isinstance(cid, str) or not cid or cid in seen:
            continue
        try:
            mpi = int(m.get("prompt_index")) if m.get("prompt_index") is not None else -1
        except (TypeError, ValueError):
            mpi = -1
        if mpi >= 0:
            continue
        seen.add(cid)
        if cid in graph_by_id:
            out.append(graph_by_id[cid])
        else:
            out.append(
                _light_child_ref_from_marker(cid, m, parent_id=sid, markers=markers)
            )

    # Graph children never seen as a prompt-window spawn
    if graph is not None:
        for ref in get_children(graph, sid, recursive=False):
            cid = ref.session_id
            if cid in seen or cid in assigned_ok:
                continue
            seen.add(cid)
            out.append(ref)
    return out


def _write_child_fallback_markdown(
    dest_dir: Path,
    child_sess_dir: Path,
    child_session_id: str,
    *,
    session_title: str | None = None,
) -> Path:
    """When full-chat export cannot run (no user turns), dump build_chat_view."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    title = session_title or child_session_id
    try:
        msgs = build_chat_view(
            child_sess_dir,
            full_detail=True,
            max_output_file_chars=TOOL_FULL_CHARS,
        )
    except Exception as e:
        msgs = []
        err = f"{type(e).__name__}: {e}"
        md = (
            f"# Child session `{child_session_id}`\n\n"
            f"- title: {title}\n"
            f"- error reading chat: {err}\n"
        )
        path = dest_dir / "CHILD.md"
        path.write_text(md, encoding="utf-8")
        return path.resolve()

    lines = [
        f"# Child session: {title}",
        "",
        f"- session_id: `{child_session_id}`",
        f"- path: `{child_sess_dir}`",
        "",
        "## Chat",
        "",
    ]
    if not msgs:
        lines.append("_(empty child session — no chat messages)_")
    for m in msgs:
        role = m.get("role") or "?"
        text = m.get("text") or ""
        lines.append(f"### {role}")
        lines.append("")
        lines.append(text if text else "_(empty)_")
        lines.append("")
    path = dest_dir / "CHILD.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    # Minimal INDEX so parent links stay uniform
    (dest_dir / "INDEX.md").write_text(
        f"# Child export — {child_session_id[:8]}\n\n"
        f"- fallback chat dump: [`CHILD.md`](./CHILD.md)\n"
        f"- note: no user turns for full-chat layout\n",
        encoding="utf-8",
    )
    return path.resolve()


def export_child_session_into(
    dest_dir: Path,
    child_session_id: str,
    *,
    cwd_key: str | None = None,
    session_title: str | None = None,
    copy_artifacts: bool = True,
    require_complete: bool = True,
    include_children: bool = True,
    settle_seconds: float | None = 0.0,
) -> dict:
    """Write a nested child export under ``dest_dir`` (full-chat fidelity).

    Reuses :func:`export_full_chat` / :func:`export_turns_batch` into ``dest_dir``
    as the mother folder. Does **not** fail the parent: missing / unreadable
    children return ``ok=False`` with a note (and a small SKIPPED/CHILD.md when
    possible).

    Returns dict: ok, missing, child_session_id, dest_dir, mother_dir,
    markdown_paths, skipped, errors, error (optional), fallback_path (optional).
    """
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    base: dict = {
        "ok": False,
        "missing": False,
        "child_session_id": child_session_id,
        "dest_dir": dest_dir.resolve(),
        "mother_dir": dest_dir.resolve(),
        "markdown_paths": [],
        "skipped": [],
        "errors": [],
    }
    child_path = resolve_session(child_session_id, cwd_key)
    if child_path is None:
        base["missing"] = True
        base["error"] = "child session not found on disk"
        skip_md = dest_dir / "SKIPPED.md"
        skip_md.write_text(
            f"# Child session missing\n\n"
            f"- session_id: `{child_session_id}`\n"
            f"- cwd_key: `{cwd_key or ''}`\n"
            f"- reason: not found under sessions dir\n",
            encoding="utf-8",
        )
        base["fallback_path"] = skip_md.resolve()
        base["errors"].append({"error": base["error"]})
        return base

    title = session_title
    if not title:
        try:
            fields = load_session_summary_fields(child_path)
            title = fields.get("generated_title") or fields.get("session_summary")
        except Exception:
            title = None

    try:
        msgs = build_chat_view(child_path, full_detail=False)
        n_user = sum(1 for m in msgs if m.get("role") == "user")
    except Exception as e:
        base["error"] = f"{type(e).__name__}: {e}"
        base["errors"].append({"error": base["error"]})
        try:
            fp = _write_child_fallback_markdown(
                dest_dir, child_path, child_session_id, session_title=title
            )
            base["fallback_path"] = fp
            base["ok"] = True  # non-empty markdown present
        except Exception as e2:
            base["errors"].append({"error": f"fallback: {type(e2).__name__}: {e2}"})
        return base

    if n_user <= 0:
        fp = _write_child_fallback_markdown(
            dest_dir, child_path, child_session_id, session_title=title
        )
        base["ok"] = True
        base["fallback_path"] = fp
        base["markdown_paths"] = [fp]
        return base

    try:
        result = export_full_chat(
            child_path,
            session_id=child_session_id,
            session_title=title if isinstance(title, str) else None,
            copy_artifacts=copy_artifacts,
            require_complete=require_complete,
            settle_seconds=0.0 if settle_seconds is None else settle_seconds,
            dest_dir=dest_dir,
            include_children=include_children,
        )
    except TurnIncompleteError as e:
        # Should not raise from full chat (skips incomplete); treat as skip
        base["error"] = str(e)
        base["skipped"].append({"reason": "incomplete", "detail": str(e)})
        try:
            fp = _write_child_fallback_markdown(
                dest_dir, child_path, child_session_id, session_title=title
            )
            base["fallback_path"] = fp
            base["ok"] = True
        except Exception:
            pass
        return base
    except Exception as e:
        base["error"] = f"{type(e).__name__}: {e}"
        base["errors"].append({"error": base["error"]})
        try:
            fp = _write_child_fallback_markdown(
                dest_dir, child_path, child_session_id, session_title=title
            )
            base["fallback_path"] = fp
            base["ok"] = True
        except Exception:
            pass
        return base

    base["ok"] = True
    base["missing"] = False
    base["mother_dir"] = result.get("mother_dir") or dest_dir.resolve()
    base["markdown_paths"] = list(result.get("markdown_paths") or [])
    base["skipped"] = list(result.get("skipped") or [])
    base["errors"] = list(result.get("errors") or [])
    base["flat_md_paths"] = list(result.get("flat_md_paths") or [])
    base["session_slug"] = result.get("session_slug")
    # If require_complete skipped every turn, still leave INDEX; mark soft skip
    if not base["markdown_paths"] and base["skipped"]:
        base["soft_skip"] = True
        base["reason"] = "all child turns incomplete or skipped"
    return base


def _export_child_refs_into(
    children_root: Path,
    refs: list[SessionChildRef],
    *,
    copy_artifacts: bool = True,
    require_complete: bool = True,
    include_children: bool = True,
    assignment: dict[str, str] | None = None,
) -> list[dict]:
    """Export each ref under ``children_root``; write ``INDEX.md``; return entries.

    Optional ``assignment`` maps ``child_session_id`` → label such as
    ``\"unassigned\"`` (noted in INDEX and on each entry).
    """
    children_root = Path(children_root)
    children_root.mkdir(parents=True, exist_ok=True)
    assign_map = assignment or {}
    entries: list[dict] = []
    for ref in refs:
        folder_name = child_export_folder_name(ref)
        folder = _unique_child_dir(children_root, folder_name)
        label = ref.description or ref.subagent_type or ref.title or ref.session_id[:8]
        result = export_child_session_into(
            folder,
            ref.session_id,
            cwd_key=ref.cwd_key,
            session_title=ref.title or ref.description,
            copy_artifacts=copy_artifacts,
            require_complete=require_complete,
            include_children=include_children,
            settle_seconds=0.0,
        )
        rel_folder = folder.name
        assign_label = assign_map.get(ref.session_id) or None
        if result.get("missing"):
            entries.append(
                {
                    "label": label,
                    "session_id": ref.session_id,
                    "rel_path": f"{rel_folder}/SKIPPED.md",
                    "folder": rel_folder,
                    "skipped": True,
                    "reason": result.get("error") or "missing on disk",
                    "dest_dir": folder.resolve(),
                    "result": result,
                    "assignment": assign_label,
                }
            )
            continue
        if result.get("soft_skip") and not result.get("markdown_paths"):
            entries.append(
                {
                    "label": label,
                    "session_id": ref.session_id,
                    "rel_path": f"{rel_folder}/INDEX.md",
                    "folder": rel_folder,
                    "skipped": True,
                    "reason": result.get("reason") or "incomplete",
                    "dest_dir": folder.resolve(),
                    "result": result,
                    "assignment": assign_label,
                }
            )
            continue
        # Prefer INDEX.md link when present
        if (folder / "INDEX.md").is_file():
            rel_path = f"{rel_folder}/INDEX.md"
        elif (folder / "CHILD.md").is_file():
            rel_path = f"{rel_folder}/CHILD.md"
        elif (folder / "SKIPPED.md").is_file():
            rel_path = f"{rel_folder}/SKIPPED.md"
        else:
            rel_path = rel_folder
        note = None
        if result.get("fallback_path") and not result.get("markdown_paths"):
            note = "fallback chat dump"
        n_md = len(result.get("markdown_paths") or [])
        if n_md:
            note = f"{n_md} turn md" + (f"; {note}" if note else "")
        if assign_label:
            note = f"{assign_label}" + (f"; {note}" if note else "")
        entries.append(
            {
                "label": label,
                "session_id": ref.session_id,
                "rel_path": rel_path,
                "folder": rel_folder,
                "skipped": False,
                "note": note,
                "dest_dir": folder.resolve(),
                "result": result,
                "assignment": assign_label,
            }
        )

    n_unassigned = sum(1 for e in entries if e.get("assignment") == "unassigned")
    idx_lines = [
        "# Child sessions",
        "",
        f"- count: {len(entries)}",
    ]
    if n_unassigned:
        idx_lines.append(
            f"- unassigned / pre-prompt: {n_unassigned} "
            f"(not tied to a parent turn window)"
        )
    idx_lines.extend(["", "## Index", ""])
    for e in entries:
        sid = e.get("session_id") or ""
        sid8 = sid[:8] if sid else "?"
        assign_tag = ""
        if e.get("assignment") == "unassigned":
            assign_tag = " **[unassigned]**"
        if e.get("skipped"):
            idx_lines.append(
                f"- `{sid8}` — {e.get('label')}: **skipped** "
                f"({e.get('reason') or 'n/a'}){assign_tag}"
            )
            if e.get("rel_path"):
                idx_lines.append(f"  - note: [`{e['rel_path']}`](./{e['rel_path']})")
        else:
            idx_lines.append(
                f"- [`{e.get('label')}`](./{e['rel_path']}) — `{sid8}`{assign_tag}"
                + (f" ({e['note']})" if e.get("note") else "")
            )
    idx_lines.append("")
    (children_root / "INDEX.md").write_text("\n".join(idx_lines), encoding="utf-8")
    return entries


def write_turn_export_into(
    turn_dir: Path,
    sess_dir: Path,
    prompt_index: int,
    *,
    session_id: str | None = None,
    session_title: str | None = None,
    session_slug: str | None = None,
    copy_artifacts: bool = True,
    require_complete: bool = True,
    include_children: bool = True,
    graph: SessionGraph | None = None,
) -> Path:
    """Write one turn into ``turn_dir/`` as markdown + optional ``files/``.

    Layout::

        turn_dir/
          {session_slug}_turn-NNN.md
          files/       # artifacts when present
          children/    # nested child full-chat exports (when include_children)

    Returns the markdown path.
    """
    bundle = build_turn_bundle(sess_dir, prompt_index, require_complete=require_complete)
    sid = session_id or sess_dir.name
    slug = session_slug or session_context_slug(
        sess_dir, session_id=sid, session_title=session_title
    )
    turn_dir = Path(turn_dir)
    turn_dir.mkdir(parents=True, exist_ok=True)
    md_name = turn_markdown_name(slug, prompt_index)
    dest = turn_dir / md_name
    files_subdir = "files"

    copied: list[dict] = []
    if copy_artifacts and bundle.get("artifacts"):
        files_dir = turn_dir / files_subdir
        files_dir.mkdir(parents=True, exist_ok=True)
        used_names: set[str] = set()
        for art in bundle["artifacts"]:
            src = Path(art["path"])
            name = art.get("name") or src.name
            base, ext = os.path.splitext(name)
            candidate = name
            n = 2
            while candidate in used_names or (files_dir / candidate).exists():
                candidate = f"{base}-{n}{ext}"
                n += 1
            used_names.add(candidate)
            target = files_dir / candidate
            try:
                shutil.copy2(src, target)
                copied.append({**art, "exported_as": str(target.resolve())})
            except OSError:
                continue
        if copied:
            extra = ["## Files (copied)", ""]
            for c in copied:
                rel = Path(c["exported_as"]).name
                extra.append(
                    f"- [`{rel}`](./{files_subdir}/{rel}) — {c['kind']} "
                    f"({c['size']} bytes)  \n  source: `{c['path']}`"
                )
            extra_md = "\n".join(extra) + "\n\n"
            md = bundle["markdown"]
            md = md.replace("## Response\n", extra_md + "## Response\n", 1)
            bundle = {**bundle, "markdown": md, "copied_artifacts": copied}

    md_body = bundle["markdown"]

    # Nested children for this turn (strict spawn window). Never fail parent.
    child_entries: list[dict] = []
    if include_children:
        try:
            refs = children_for_prompt(
                sess_dir, prompt_index, graph=graph, session_id=sid
            )
        except Exception:
            refs = []
        if refs:
            try:
                child_entries = _export_child_refs_into(
                    turn_dir / "children",
                    refs,
                    copy_artifacts=copy_artifacts,
                    require_complete=require_complete,
                    include_children=include_children,
                )
            except Exception:
                child_entries = []
            if child_entries:
                md_body = _append_child_sessions_section(md_body, child_entries)

    meta = (
        f"<!-- session={sid} prompt_index={prompt_index} "
        f"exported_from=grok-alt export_dir={turn_dir} -->\n\n"
    )
    dest.write_text(meta + md_body, encoding="utf-8")
    return dest.resolve()


def export_turn_to_file(
    sess_dir: Path,
    prompt_index: int,
    dest: Path | None = None,
    *,
    session_id: str | None = None,
    session_title: str | None = None,
    copy_artifacts: bool = True,
    require_complete: bool = True,
    settle_seconds: float | None = None,
    include_children: bool = True,
    graph: SessionGraph | None = None,
) -> Path:
    """Export one turn under ~/grok-turn-exports (or GROK_ALT_TURN_EXPORT_DIR).

    Layout (single turn)::

        ~/grok-turn-exports/
          {title}_{sid8}_turn-NNN_{prompt-slug}/
            {title}_{sid8}_turn-NNN.md
            files/       # optional artifacts
            children/    # nested child full-chat exports (include_children)

    If ``dest`` is a directory, the turn folder is created inside it (batch parent).
    If ``dest`` is a file path (legacy), parent dir is used as the turn folder and
    the file name is ignored in favor of the contextual markdown name.

    Returns the markdown path.
    """
    import time

    st = prompt_turn_status(sess_dir, prompt_index)
    if require_complete and not st.get("complete"):
        raise TurnIncompleteError(prompt_index, st)
    wait = TURN_SETTLE_SECONDS if settle_seconds is None else settle_seconds
    if wait > 0 and st.get("complete") and st.get("reason") == "turn_completed":
        time.sleep(wait)

    sid = session_id or sess_dir.name
    slug = session_context_slug(sess_dir, session_id=sid, session_title=session_title)
    # Prompt preview for folder name (cheap: from bundle would re-read; use chat once)
    prompt_preview = ""
    try:
        msgs = build_chat_view(sess_dir, full_detail=False)
        ui = -1
        for m in msgs:
            if m.get("role") == "user":
                ui += 1
                if ui == prompt_index:
                    prompt_preview = m.get("text") or ""
                    break
    except Exception:
        prompt_preview = ""

    folder = turn_folder_name(slug, prompt_index, prompt_preview)
    if dest is None:
        turn_dir = _unique_child_dir(default_turn_export_dir(), folder)
    else:
        dest = Path(dest).expanduser()
        if dest.suffix.lower() == ".md" and not (dest.exists() and dest.is_dir()):
            # Legacy: path to a .md file → create turn folder beside it
            turn_dir = _unique_child_dir(dest.parent, folder)
        else:
            # Directory (or path without .md) → parent for the turn folder
            parent = dest
            parent.mkdir(parents=True, exist_ok=True)
            turn_dir = _unique_child_dir(parent, folder)

    return write_turn_export_into(
        turn_dir,
        sess_dir,
        prompt_index,
        session_id=sid,
        session_title=session_title,
        session_slug=slug,
        copy_artifacts=copy_artifacts,
        require_complete=require_complete,
        include_children=include_children,
        graph=graph,
    )


def export_turns_batch(
    sess_dir: Path,
    prompt_indices: list[int],
    *,
    session_id: str | None = None,
    session_title: str | None = None,
    copy_artifacts: bool = True,
    require_complete: bool = True,
    settle_seconds: float | None = None,
    batch_label: str | None = None,
    dest_dir: Path | None = None,
    include_children: bool = True,
    attach_unassigned_children: bool = False,
    graph: SessionGraph | None = None,
) -> dict:
    """Export several turns under one mother folder.

    Layout::

        ~/grok-turn-exports/
          {title}_{sid8}_{batch_label}/
            INDEX.md
            all-turn-md-exports/          # flat copies of each turn .md (no files/)
              {title}_{sid8}_turn-001.md
              …
            {title}_{sid8}_turn-001_…/    # full detail per turn
              ….md
              files/
            children/                     # unique children for included turns
              INDEX.md                    # (+ unassigned when attach flag set)
              {child_slug}_{sid8}/        # reuse export_full_chat into each

    When ``dest_dir`` is set, that path is used as the mother folder (no unique
    name under TURN_EXPORT_DIR) — used by nested :func:`export_child_session_into`.

    When ``attach_unassigned_children`` is True (full-chat only), children with
    ``prompt_index < 0`` or graph-only links are written under mother
    ``children/`` alongside turn-assigned kids (never on single-turn ``d``;
    range export leaves this False).

    Returns dict: mother_dir, markdown_paths, flat_md_paths, skipped, errors,
    children_entries, children (summary for TUI notify).
    """
    import time
    from datetime import datetime as _dt

    if not prompt_indices:
        raise ValueError("No turn indices to export")

    sid = session_id or sess_dir.name
    slug = session_context_slug(sess_dir, session_id=sid, session_title=session_title)
    indices = sorted({int(i) for i in prompt_indices if int(i) >= 0})
    if not indices:
        raise ValueError("No valid turn indices to export")

    lo, hi = indices[0] + 1, indices[-1] + 1
    stamp = _dt.now().strftime("%Y%m%d-%H%M%S")
    label = batch_label or f"turns-{lo:03d}-{hi:03d}_{stamp}"
    if dest_dir is not None:
        mother = Path(dest_dir)
        mother.mkdir(parents=True, exist_ok=True)
    else:
        mother_name = f"{slug}_{label}"
        mother = _unique_child_dir(default_turn_export_dir(), mother_name)
        mother.mkdir(parents=True, exist_ok=True)
    # Flat “markdown only” copies of every exported turn (no artifact trees)
    flat_md_dir = mother / "all-turn-md-exports"
    flat_md_dir.mkdir(parents=True, exist_ok=True)

    # One settle before batch if any turn just completed
    wait = TURN_SETTLE_SECONDS if settle_seconds is None else settle_seconds
    if wait > 0:
        for pi in indices:
            st = prompt_turn_status(sess_dir, pi)
            if st.get("complete") and st.get("reason") == "turn_completed":
                time.sleep(wait)
                break

    paths: list[Path] = []
    flat_md_paths: list[Path] = []
    skipped: list[dict] = []
    errors: list[dict] = []
    # prompt_index -> (turn_dir, md_path) for child-link patching
    exported_turns: list[tuple[int, Path, Path]] = []
    # Collect children per exported turn (strict association)
    children_by_turn: dict[int, list[SessionChildRef]] = {}

    index_lines = [
        f"# Export batch — {slug}",
        "",
        f"- session_id: `{sid}`",
        f"- turns requested: {', '.join(str(i + 1) for i in indices)}",
        f"- mother: `{mother.name}`",
        f"- markdown-only copies: [`all-turn-md-exports/`](./all-turn-md-exports/)",
        "",
        "## Turns",
        "",
    ]

    for pi in indices:
        st = prompt_turn_status(sess_dir, pi)
        if require_complete and not st.get("complete"):
            skipped.append({"prompt_index": pi, "reason": st.get("reason") or "incomplete"})
            index_lines.append(f"- turn {pi + 1}: **skipped** ({st.get('reason') or 'incomplete'})")
            continue
        try:
            # Prompt text for folder slug
            prompt_preview = ""
            try:
                b = build_turn_bundle(sess_dir, pi, require_complete=False)
                prompt_preview = b.get("prompt") or ""
            except Exception:
                pass
            tdir = _unique_child_dir(mother, turn_folder_name(slug, pi, prompt_preview))
            # Children are written once at mother level (not duplicated per turn)
            md_path = write_turn_export_into(
                tdir,
                sess_dir,
                pi,
                session_id=sid,
                session_title=session_title,
                session_slug=slug,
                copy_artifacts=copy_artifacts,
                require_complete=require_complete,
                include_children=False,
                graph=graph,
            )
            paths.append(md_path)
            exported_turns.append((pi, tdir, md_path))
            if include_children:
                try:
                    children_by_turn[pi] = children_for_prompt(
                        sess_dir, pi, graph=graph, session_id=sid
                    )
                except Exception:
                    children_by_turn[pi] = []
            # Non-detailed: same turn markdown only, collected in one folder
            flat_name = turn_markdown_name(slug, pi)
            flat_dest = flat_md_dir / flat_name
            if flat_dest.exists():
                # Unlikely (one md name per turn index); keep unique
                stem, ext = os.path.splitext(flat_name)
                n = 2
                while flat_dest.exists():
                    flat_dest = flat_md_dir / f"{stem}-{n}{ext}"
                    n += 1
            try:
                shutil.copy2(md_path, flat_dest)
                flat_md_paths.append(flat_dest.resolve())
            except OSError:
                # Fall back to reading text if copy fails
                try:
                    flat_dest.write_text(md_path.read_text(encoding="utf-8"), encoding="utf-8")
                    flat_md_paths.append(flat_dest.resolve())
                except OSError:
                    pass
            rel = md_path.relative_to(mother)
            flat_rel = flat_dest.relative_to(mother) if flat_dest.exists() else None
            line = f"- turn {pi + 1}: [`{rel}`](./{rel.as_posix()})"
            if flat_rel is not None:
                line += f" · [md only](./{flat_rel.as_posix()})"
            index_lines.append(line)
        except TurnIncompleteError as e:
            skipped.append({"prompt_index": pi, "reason": str(e)})
            index_lines.append(f"- turn {pi + 1}: **skipped** (incomplete)")
        except Exception as e:
            errors.append({"prompt_index": pi, "error": f"{type(e).__name__}: {e}"})
            index_lines.append(f"- turn {pi + 1}: **error** ({type(e).__name__})")

    # Mother-level children/ for all children linked to included (exported) turns
    # plus optional unassigned / pre-prompt (full-chat only).
    children_entries: list[dict] = []
    unassigned_ids: list[str] = []
    if include_children:
        seen_child: set[str] = set()
        ordered_refs: list[SessionChildRef] = []
        # Map child_id -> list of 1-based turn numbers for index notes
        child_turns: dict[str, list[int]] = {}
        assignment: dict[str, str] = {}
        for pi, refs in sorted(children_by_turn.items()):
            for ref in refs:
                child_turns.setdefault(ref.session_id, []).append(pi + 1)
                if ref.session_id in seen_child:
                    continue
                seen_child.add(ref.session_id)
                ordered_refs.append(ref)

        if attach_unassigned_children:
            try:
                unassigned_refs = unassigned_children_for_session(
                    sess_dir, graph=graph, session_id=sid
                )
            except Exception:
                unassigned_refs = []
            for ref in unassigned_refs:
                if ref.session_id in seen_child:
                    continue
                seen_child.add(ref.session_id)
                ordered_refs.append(ref)
                assignment[ref.session_id] = "unassigned"
                unassigned_ids.append(ref.session_id)

        if ordered_refs:
            try:
                children_entries = _export_child_refs_into(
                    mother / "children",
                    ordered_refs,
                    copy_artifacts=copy_artifacts,
                    require_complete=require_complete,
                    include_children=include_children,
                    assignment=assignment or None,
                )
            except Exception as e:
                errors.append({"error": f"children: {type(e).__name__}: {e}"})
                children_entries = []

            # Patch each parent turn markdown with ## Child sessions links
            # (turn-assigned only — unassigned live on mother INDEX / children/)
            entry_by_id = {
                e["session_id"]: e for e in children_entries if e.get("session_id")
            }
            for pi, tdir, md_path in exported_turns:
                refs = children_by_turn.get(pi) or []
                if not refs:
                    continue
                turn_entries: list[dict] = []
                for ref in refs:
                    e = entry_by_id.get(ref.session_id)
                    if not e:
                        continue
                    # Relative from turn folder to mother children/
                    turn_entries.append(
                        {
                            "label": e.get("label") or ref.session_id[:8],
                            "session_id": ref.session_id,
                            "rel_path": f"../children/{e['rel_path']}",
                            "skipped": e.get("skipped"),
                            "reason": e.get("reason"),
                            "note": e.get("note"),
                        }
                    )
                if not turn_entries:
                    continue
                try:
                    md_text = md_path.read_text(encoding="utf-8")
                    # path_prefix empty: rel_path already includes ../children/
                    patched = _append_child_sessions_section(
                        md_text, turn_entries, path_prefix=""
                    )
                    md_path.write_text(patched, encoding="utf-8")
                    # Keep flat copy in sync when present
                    flat_name = turn_markdown_name(slug, pi)
                    flat_dest = flat_md_dir / flat_name
                    if flat_dest.is_file():
                        try:
                            flat_dest.write_text(patched, encoding="utf-8")
                        except OSError:
                            pass
                except OSError:
                    pass

            index_lines.extend(
                [
                    "",
                    "## Child sessions",
                    "",
                    f"- index: [`children/INDEX.md`](./children/INDEX.md)",
                    f"- count: {len(children_entries)}",
                ]
            )
            if unassigned_ids:
                index_lines.append(
                    f"- unassigned / pre-prompt: {len(unassigned_ids)} "
                    f"(not tied to an exported turn window)"
                )
            index_lines.append("")
            for e in children_entries:
                sid_c = e.get("session_id") or ""
                turns_note = ""
                if sid_c in child_turns:
                    turns_note = (
                        f" (turn(s) {', '.join(str(t) for t in child_turns[sid_c])})"
                    )
                elif e.get("assignment") == "unassigned":
                    turns_note = " (unassigned)"
                if e.get("skipped"):
                    index_lines.append(
                        f"- `{sid_c[:8]}` — {e.get('label')}: **skipped** "
                        f"({e.get('reason') or 'n/a'}){turns_note}"
                    )
                else:
                    index_lines.append(
                        f"- [`{e.get('label')}`](./children/{e['rel_path']}) "
                        f"— `{sid_c[:8]}`{turns_note}"
                    )

    children_summary = {
        "exported": [e for e in children_entries if not e.get("skipped")],
        "skipped": [e for e in children_entries if e.get("skipped")],
        "unassigned": list(unassigned_ids),
        "children_dir": (
            str((mother / "children").resolve())
            if children_entries
            else None
        ),
        "count": len(children_entries),
    }

    index_lines.extend(
        [
            "",
            f"Exported {len(paths)} turn(s), skipped {len(skipped)}, errors {len(errors)}.",
            f"Flat markdown copies: {len(flat_md_paths)} under `all-turn-md-exports/`.",
            "",
        ]
    )
    (mother / "INDEX.md").write_text("\n".join(index_lines), encoding="utf-8")

    return {
        "mother_dir": mother.resolve(),
        "markdown_paths": paths,
        "flat_md_dir": flat_md_dir.resolve(),
        "flat_md_paths": flat_md_paths,
        "skipped": skipped,
        "errors": errors,
        "session_slug": slug,
        "children_entries": children_entries,
        "children": children_summary,
    }


def export_full_chat(
    sess_dir: Path,
    *,
    session_id: str | None = None,
    session_title: str | None = None,
    copy_artifacts: bool = True,
    require_complete: bool = True,
    settle_seconds: float | None = None,
    dest_dir: Path | None = None,
    include_children: bool = True,
    graph: SessionGraph | None = None,
) -> dict:
    """Export every user turn in the session (skips incomplete if require_complete).

    Nested children: unique mother-level ``children/`` for all turn-assigned
    spawns, plus unassigned / pre-prompt children under the same tree.
    """
    from datetime import datetime as _dt

    msgs = build_chat_view(sess_dir, full_detail=False)
    n = sum(1 for m in msgs if m.get("role") == "user")
    if n <= 0:
        raise ValueError("No user turns in this session")
    stamp = _dt.now().strftime("%Y%m%d-%H%M%S")
    return export_turns_batch(
        sess_dir,
        list(range(n)),
        session_id=session_id,
        session_title=session_title,
        copy_artifacts=copy_artifacts,
        require_complete=require_complete,
        settle_seconds=settle_seconds,
        batch_label=f"full-chat_turns-001-{n:03d}_{stamp}",
        dest_dir=dest_dir,
        include_children=include_children,
        attach_unassigned_children=True,
        graph=graph,
    )


def export_turn_range(
    sess_dir: Path,
    start_index: int,
    end_index: int,
    *,
    session_id: str | None = None,
    session_title: str | None = None,
    copy_artifacts: bool = True,
    require_complete: bool = True,
    settle_seconds: float | None = None,
    dest_dir: Path | None = None,
    include_children: bool = True,
    graph: SessionGraph | None = None,
) -> dict:
    """Export inclusive 0-based turn range [start_index, end_index].

    Nested children use strict per-turn windows only (no unassigned attachment).
    """
    from datetime import datetime as _dt

    if start_index < 0 or end_index < start_index:
        raise ValueError("Invalid turn range")
    msgs = build_chat_view(sess_dir, full_detail=False)
    n = sum(1 for m in msgs if m.get("role") == "user")
    if n <= 0:
        raise ValueError("No user turns in this session")
    if start_index >= n:
        raise ValueError(f"Start turn {start_index + 1} out of range (session has {n} turns)")
    end_index = min(end_index, n - 1)
    lo, hi = start_index + 1, end_index + 1
    stamp = _dt.now().strftime("%Y%m%d-%H%M%S")
    return export_turns_batch(
        sess_dir,
        list(range(start_index, end_index + 1)),
        session_id=session_id,
        session_title=session_title,
        copy_artifacts=copy_artifacts,
        require_complete=require_complete,
        settle_seconds=settle_seconds,
        batch_label=f"range-{lo:03d}-{hi:03d}_{stamp}",
        dest_dir=dest_dir,
        include_children=include_children,
        attach_unassigned_children=False,
        graph=graph,
    )
