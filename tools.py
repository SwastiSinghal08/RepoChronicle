"""
RepoChronicle tools: read-only Cypher queries over the Relate graph, shaped for LLM tool calling.

Design rules (they matter for agent reliability):
  * Every tool takes simple typed args and returns plain JSON-serialisable dicts.
  * Every result carries evidence (commit SHAs, file paths, line numbers) so the LLM can cite it.
  * User-supplied values are ALWAYS passed as Cypher parameters, never string-formatted
    (the one exception is variable-length depth, which Cypher cannot parameterise, so it is
    clamped to an int first).
  * Bad input returns {"error": ..., "hint": ...} with real candidates, so the LLM can self-correct
    instead of hallucinating a path.
"""
import contextvars
import os
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import relate

DB_PATH = os.environ.get("REPOCHRONICLE_DB", "./repochronicle.rl")
MAX_ROWS = 50

GRAPH = contextvars.ContextVar("graph", default=None)   # graph file for the current request
_exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="relate")
_conns: dict = {}


def run_exclusive(fn):
    """Run fn on the single database thread. Relate connections are thread-affine and a store can
    only be opened once, so ALL reads go through this one thread."""
    return _exec.submit(fn).result()


def use_graph(path: str):
    """Select which repository graph tool calls in this request read from."""
    GRAPH.set(str(path))


def _reader(path):
    if path not in _conns:
        _conns[path] = relate.connect(path, read_only=True)
    return _conns[path]


def close_graph(path=None):
    """Call on the database thread. Closes one graph (or all)."""
    for p in ([path] if path else list(_conns)):
        c = _conns.pop(p, None)
        if c is not None:
            c.close()


def _q(cypher: str, **params) -> list[dict]:
    path = GRAPH.get() or DB_PATH
    return run_exclusive(lambda: [dict(r) for r in _reader(path).execute(cypher, params)])


def _clamp(n: Any, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(n)))
    except (TypeError, ValueError):
        return default


def _file_not_found(path: str) -> dict:
    """Suggest close matches so the model can retry with a real path."""
    base = path.replace("\\", "/").split("/")[-1]
    rows = _q(
        "MATCH (f:File) WHERE toLower(f.path) CONTAINS toLower($b) RETURN f.path AS path LIMIT 5",
        b=base,
    )
    all_files = _q("MATCH (f:File) RETURN f.path AS path ORDER BY path LIMIT 20")
    return {
        "error": f"No file with path '{path}' in the graph.",
        "hint": "Use an exact path as stored in the graph.",
        "closest_matches": [r["path"] for r in rows],
        "some_known_files": [r["path"] for r in all_files],
    }


def _file_exists(path: str) -> bool:
    return bool(_q("MATCH (f:File {path:$p}) RETURN f.path AS p", p=path))


# ---------------------------------------------------------------------------
# 1. Ownership
# ---------------------------------------------------------------------------
def get_file_owners(path: str, limit: int = 5) -> dict:
    """Who has contributed most to a file, ranked by number of commits and lines changed."""
    if not _file_exists(path):
        return _file_not_found(path)
    rows = _q(
        """
        MATCH (d:Developer)-[:AUTHORED]->(c:Commit)-[m:MODIFIED]->(f:File {path:$p})
        WITH d, count(c) AS commits, sum(m.added) AS added, sum(m.deleted) AS deleted,
             min(c.date) AS first_commit, max(c.date) AS last_commit
        RETURN d.name AS developer, d.email AS email, commits, added, deleted,
               first_commit, last_commit
        ORDER BY commits DESC, added + deleted DESC
        LIMIT $limit
        """,
        p=path, limit=_clamp(limit, 1, MAX_ROWS, 5),
    )
    total = sum(r["commits"] for r in rows) or 1
    for r in rows:
        r["share_of_commits_pct"] = round(100 * r["commits"] / total, 1)
    return {"path": path, "owners": rows}


# ---------------------------------------------------------------------------
# 2. File history
# ---------------------------------------------------------------------------
def get_file_history(path: str, limit: int = 15) -> dict:
    """Chronological commit history of a file (newest first), with author, message and churn."""
    if not _file_exists(path):
        return _file_not_found(path)
    rows = _q(
        """
        MATCH (d:Developer)-[:AUTHORED]->(c:Commit)-[m:MODIFIED]->(f:File {path:$p})
        RETURN c.short AS sha, c.sha AS full_sha, c.date AS date, d.name AS author,
               c.subject AS message, m.added AS added, m.deleted AS deleted,
               coalesce(m.renamed, false) AS renamed_here
        ORDER BY c.date DESC
        LIMIT $limit
        """,
        p=path, limit=_clamp(limit, 1, MAX_ROWS, 15),
    )
    return {"path": path, "commits": rows, "returned": len(rows)}


# ---------------------------------------------------------------------------
# 3. Function dependencies / impact analysis
# ---------------------------------------------------------------------------
def get_function_dependencies(function_name: str, direction: str = "callers", depth: int = 3) -> dict:
    """
    Impact analysis on the call graph.
      direction='callers' -> everything that (transitively) calls this function: what breaks if it changes.
      direction='callees' -> everything this function (transitively) depends on.
    """
    direction = direction.lower().strip()
    if direction not in ("callers", "callees"):
        return {"error": "direction must be 'callers' or 'callees'."}
    depth = _clamp(depth, 1, 5, 3)

    fn = _q(
        "MATCH (f:File)-[:DEFINES]->(fn:Function) WHERE fn.name = $n OR fn.id = $n "
        "RETURN fn.id AS id, fn.name AS name, f.path AS file, fn.signature AS signature, "
        "fn.start_line AS start_line, fn.end_line AS end_line",
        n=function_name,
    )
    if not fn:
        known = _q("MATCH (fn:Function) RETURN fn.name AS name ORDER BY name")
        return {"error": f"Function '{function_name}' not found.",
                "known_functions": [r["name"] for r in known]}
    target = fn[0]

    # depth is an int we clamped ourselves, so formatting it into the pattern is safe.
    pattern = (f"(x:Function)-[:CALLS*1..{depth}]->(t:Function {{id:$id}})" if direction == "callers"
               else f"(t:Function {{id:$id}})-[:CALLS*1..{depth}]->(x:Function)")
    rows = _q(
        f"""
        MATCH p = {pattern}
        MATCH (f:File)-[:DEFINES]->(x)
        RETURN x.name AS name, f.path AS file, x.start_line AS start_line,
               min(length(p)) AS distance
        ORDER BY distance, name
        """,
        id=target["id"],
    )
    return {"function": target, "direction": direction, "max_depth": depth,
            "results": rows, "count": len(rows),
            "note": "Call graph is name-based static analysis: function pointers and "
                    "cross-file calls may be missed."}


# ---------------------------------------------------------------------------
# 4. Hotspots
# ---------------------------------------------------------------------------
def get_hotspots(limit: int = 10, include_binary: bool = False) -> dict:
    """Files that change most often (churn, number of authors, bug-fix commits). Risky areas of the repo."""
    rows = _q(
        """
        MATCH (d:Developer)-[:AUTHORED]->(c:Commit)-[m:MODIFIED]->(f:File)
        WHERE $binary OR coalesce(f.is_binary, false) = false
        RETURN f.path AS file, count(DISTINCT c) AS commits,
               count(DISTINCT d) AS authors,
               sum(m.added) + sum(m.deleted) AS lines_churned,
               sum(CASE WHEN c.is_bugfix THEN 1 ELSE 0 END) AS bugfix_commits,
               max(c.date) AS last_changed
        ORDER BY commits DESC, lines_churned DESC
        LIMIT $limit
        """,
        binary=bool(include_binary), limit=_clamp(limit, 1, MAX_ROWS, 10),
    )
    return {"hotspots": rows,
            "note": "bugfix_commits counts commits whose message contains words like fix/bug/patch; "
                    "if commit messages are vague this will be 0."}


# ---------------------------------------------------------------------------
# 5. Co-change
# ---------------------------------------------------------------------------
def get_co_changed_files(path: str, limit: int = 10) -> dict:
    """Files that tend to change in the same commits as this file (hidden coupling)."""
    if not _file_exists(path):
        return _file_not_found(path)
    rows = _q(
        """
        MATCH (a:File)-[x:CO_CHANGED_WITH]-(b:File)
        WHERE a.path = $p
        RETURN b.path AS file, x.count AS times_changed_together
        ORDER BY times_changed_together DESC, file
        LIMIT $limit
        """,
        p=path, limit=_clamp(limit, 1, MAX_ROWS, 10),
    )
    total = _q("MATCH (:Commit)-[:MODIFIED]->(f:File {path:$p}) RETURN count(*) AS n", p=path)[0]["n"]
    for r in rows:
        r["pct_of_this_file_changes"] = round(100 * r["times_changed_together"] / total, 1) if total else 0
    return {"path": path, "total_commits_touching_file": total, "co_changed": rows}


# ---------------------------------------------------------------------------
# 6. Explain a commit
# ---------------------------------------------------------------------------
def explain_commit(sha: str) -> dict:
    """Everything known about one commit: author, message, files touched, parents. Accepts a short SHA."""
    sha = sha.strip().lower()
    if len(sha) < 4:
        return {"error": "Provide at least 4 characters of the commit SHA."}
    head = _q(
        """
        MATCH (d:Developer)-[:AUTHORED]->(c:Commit)
        WHERE c.sha STARTS WITH $s
        RETURN c.sha AS sha, c.date AS date, d.name AS author, d.email AS email,
               c.subject AS subject, c.message AS message, c.is_bugfix AS is_bugfix
        """,
        s=sha,
    )
    if not head:
        recent = _q("MATCH (c:Commit) RETURN c.short AS sha, c.subject AS subject "
                    "ORDER BY c.date DESC LIMIT 5")
        return {"error": f"No commit starting with '{sha}'.", "recent_commits": recent}
    if len(head) > 1:
        return {"error": f"'{sha}' is ambiguous.", "matches": [h["sha"] for h in head]}
    c = head[0]
    c["files"] = _q(
        "MATCH (c:Commit {sha:$s})-[m:MODIFIED]->(f:File) "
        "RETURN f.path AS path, m.added AS added, m.deleted AS deleted, "
        "coalesce(f.is_binary,false) AS binary, coalesce(m.renamed,false) AS renamed ORDER BY path",
        s=c["sha"],
    )
    c["parents"] = [r["sha"] for r in _q(
        "MATCH (:Commit {sha:$s})-[:PARENT]->(p:Commit) RETURN p.short AS sha", s=c["sha"])]
    c["issues_referenced"] = [r["n"] for r in _q(
        "MATCH (:Commit {sha:$s})-[:REFERENCES]->(i:Issue) RETURN i.number AS n", s=c["sha"])]
    c["functions_in_touched_files"] = [r["name"] for r in _q(
        "MATCH (:Commit {sha:$s})-[:MODIFIED]->(f:File)-[:DEFINES]->(fn:Function) "
        "RETURN fn.name AS name ORDER BY name", s=c["sha"])]
    return c


# ---------------------------------------------------------------------------
# Registry + JSON schemas (Anthropic tool-use format)
# ---------------------------------------------------------------------------
TOOL_FUNCS = {
    "get_file_owners": get_file_owners,
    "get_file_history": get_file_history,
    "get_function_dependencies": get_function_dependencies,
    "get_hotspots": get_hotspots,
    "get_co_changed_files": get_co_changed_files,
    "explain_commit": explain_commit,
}

_PATH = {"type": "string", "description": "Exact repo-relative file path, e.g. 'http_server_windows.c'."}
_LIMIT = {"type": "integer", "description": "Max rows to return.", "minimum": 1, "maximum": MAX_ROWS}

TOOL_SCHEMAS = [
    {"name": "get_file_owners",
     "description": "Find who owns/maintains a file: developers ranked by commits and lines changed, "
                    "with first/last commit dates. Use for 'who knows this code' questions.",
     "input_schema": {"type": "object", "properties": {"path": _PATH, "limit": _LIMIT},
                      "required": ["path"]}},
    {"name": "get_file_history",
     "description": "List the commits that changed a file, newest first, with author, message and "
                    "lines added/deleted. Use for 'how did this file evolve' and 'when/why did it change'.",
     "input_schema": {"type": "object", "properties": {"path": _PATH, "limit": _LIMIT},
                      "required": ["path"]}},
    {"name": "get_function_dependencies",
     "description": "Call-graph impact analysis for a function. direction='callers' shows what would be "
                    "affected if the function changes; direction='callees' shows what it relies on.",
     "input_schema": {"type": "object", "properties": {
         "function_name": {"type": "string", "description": "Function name, e.g. 'serve_file'."},
         "direction": {"type": "string", "enum": ["callers", "callees"]},
         "depth": {"type": "integer", "minimum": 1, "maximum": 5,
                   "description": "How many call hops to follow (default 3)."}},
         "required": ["function_name"]}},
    {"name": "get_hotspots",
     "description": "Rank files by change frequency, churn, author count and bug-fix commits to find "
                    "risky or unstable areas of the repository.",
     "input_schema": {"type": "object", "properties": {
         "limit": _LIMIT,
         "include_binary": {"type": "boolean", "description": "Include binary files such as .exe/.png."}}}},
    {"name": "get_co_changed_files",
     "description": "Find files that usually change in the same commits as a given file, revealing "
                    "hidden coupling not visible in imports.",
     "input_schema": {"type": "object", "properties": {"path": _PATH, "limit": _LIMIT},
                      "required": ["path"]}},
    {"name": "explain_commit",
     "description": "Get full details of one commit by (short) SHA: author, date, message, files touched "
                    "with line counts, parent commits, referenced issues. Use to explain what a change was.",
     "input_schema": {"type": "object", "properties": {
         "sha": {"type": "string", "description": "Full or abbreviated commit SHA (min 4 chars)."}},
         "required": ["sha"]}},
]


def call_tool(name: str, args: dict) -> dict:
    """Single dispatch point used by the API and by any agent loop."""
    fn = TOOL_FUNCS.get(name)
    if fn is None:
        return {"error": f"Unknown tool '{name}'.", "available_tools": sorted(TOOL_FUNCS)}
    try:
        return fn(**args)
    except TypeError as e:          # wrong/missing arguments from the LLM
        return {"error": f"Bad arguments for {name}: {e}"}
    except Exception as e:          # never let a query failure crash the agent loop
        return {"error": f"{type(e).__name__}: {e}"}
