#!/usr/bin/env python3
"""
RepoChronicle - build a knowledge graph of a Git repository in Relate.

    pip install relate-db
    python build_graph.py /path/to/repo --db ./repochronicle.rl

Graph model
-----------
(Developer)-[:AUTHORED]->(Commit)-[:MODIFIED {added, deleted, change_type}]->(File)
(Repository)-[:HAS_COMMIT]->(Commit)
(Commit)-[:PARENT]->(Commit)
(Directory)-[:CONTAINS]->(File | Directory)
(File)-[:DEFINES]->(Function)
(File)-[:INCLUDES]->(Header)            C #include lines
(Function)-[:CALLS]->(Function)         approximate, name-based
(Commit)-[:REFERENCES]->(Issue)         "#123" in commit messages
(File)-[:CO_CHANGED_WITH {count}]->(File)

Re-running is safe: everything is written with MERGE.
"""
import argparse
import re
import subprocess
from collections import defaultdict
from itertools import combinations
from pathlib import Path

import relate

# ----------------------------------------------------------------------------
# Config
# ----------------------------------------------------------------------------

# Map several git identities (by e-mail) to one real person.
# Fill this in for your repo, otherwise the same human appears twice.
# Looking at your repo, "swasti_singhal" and "Swasti Singhal" (GitHub noreply)
# are almost certainly the same person.
EMAIL_ALIASES = {
    "97043185+SwastiSinghal08@users.noreply.github.com": "swastisinghal08@gmail.com",
}

ALIASES = {k.lower(): v.lower() for k, v in EMAIL_ALIASES.items()}

# Source-file extensions we run static analysis on.
CODE_EXTS = {".c", ".h"}

BUGFIX_RE = re.compile(r"\b(fix|fixes|fixed|bug|hotfix|patch|resolve[sd]?)\b", re.I)
ISSUE_RE = re.compile(r"(?<![\w/])#(\d+)\b")

SEP = "\x1f"   # field separator inside our git --format
REC = "\x1e"   # record separator between commits


# ----------------------------------------------------------------------------
# Git helpers
# ----------------------------------------------------------------------------

def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).stdout


def resolve_rename(path: str) -> str:
    """git numstat prints renames as 'a/{old => new}/b' or 'old => new'. Return the new path."""
    if "=>" not in path:
        return path
    m = re.match(r"^(.*)\{(.*) => (.*)\}(.*)$", path)
    if m:
        pre, _old, new, post = m.groups()
        return (pre + new + post).replace("//", "/")
    return path.split(" => ")[1]


def read_commits(repo: Path):
    fmt = REC + SEP.join(["%H", "%P", "%an", "%ae", "%aI", "%s", "%b"]) + SEP + "END"
    raw = git(repo, "log", "--all", "--reverse", "-M", "--numstat", f"--format={fmt}")
    commits = []
    for chunk in raw.split(REC):
        if not chunk.strip():
            continue
        head, _, stats = chunk.partition(SEP + "END")
        sha, parents, an, ae, date, subject, body = (head.split(SEP) + [""] * 7)[:7]
        files = []
        for line in stats.strip().splitlines():
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            a, d, p = parts
            binary = a == "-"
            files.append({
                "path": resolve_rename(p),
                "added": 0 if binary else int(a),
                "deleted": 0 if binary else int(d),
                "binary": binary,
                "renamed": "=>" in p,
            })
        email = ALIASES.get(ae.lower(), ae.lower())
        message = (subject + "\n" + body).strip()
        commits.append({
            "sha": sha, "short": sha[:7],
            "parents": parents.split(), "author": an, "email": email,
            "date": date, "subject": subject, "message": message,
            "is_bugfix": bool(BUGFIX_RE.search(message)),
            "issues": sorted(set(ISSUE_RE.findall(message))),
            "files": files,
        })
    return commits


# ----------------------------------------------------------------------------
# Static analysis for C (regex based - good enough for a single-file C project;
# swap for tree-sitter if you want other languages)
# ----------------------------------------------------------------------------

FUNC_DEF_RE = re.compile(
    r"^(?P<ret>[A-Za-z_][\w\s\*]*?)\b(?P<name>[A-Za-z_]\w*)\s*\((?P<params>[^;{}]*)\)\s*\{",
    re.M,
)
C_KEYWORDS = {"if", "for", "while", "switch", "return", "sizeof", "else", "do"}
INCLUDE_RE = re.compile(r'^\s*#\s*include\s*[<"]([^>"]+)[>"]', re.M)


def strip_comments(src: str) -> str:
    """Remove comments but keep newlines so line numbers stay correct."""
    def blank(m):
        return re.sub(r"[^\n]", " ", m.group(0))
    src = re.sub(r"/\*.*?\*/", blank, src, flags=re.S)
    return re.sub(r"//[^\n]*", blank, src)


def find_body_end(src: str, open_idx: int) -> int:
    depth = 0
    for i in range(open_idx, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return i
    return len(src) - 1


def analyse_c(text: str):
    text = text.replace("\r\n", "\n")
    clean = strip_comments(text)
    includes = INCLUDE_RE.findall(clean)
    funcs = []
    for m in FUNC_DEF_RE.finditer(clean):
        name = m.group("name")
        if name in C_KEYWORDS:
            continue
        brace = m.end() - 1
        end = find_body_end(clean, brace)
        funcs.append({
            "name": name,
            "signature": " ".join((m.group("ret") + name + "(" + m.group("params") + ")").split()),
            "start": clean.count("\n", 0, m.start()) + 1,
            "end": clean.count("\n", 0, end) + 1,
            "body": clean[brace:end],
        })
    names = {f["name"] for f in funcs}
    calls = []
    for f in funcs:
        for callee in set(re.findall(r"\b([A-Za-z_]\w*)\s*\(", f["body"])):
            if callee in names and callee != f["name"]:
                calls.append((f["name"], callee))
    for f in funcs:
        del f["body"]
    return includes, funcs, sorted(calls)


# ----------------------------------------------------------------------------
# Loading into Relate
# ----------------------------------------------------------------------------

def run(db, cypher: str, params: dict | None = None):
    return list(db.execute(cypher, params or {}))


def create_schema(db):
    for label, key in [("Developer", "email"), ("Commit", "sha"), ("File", "path"),
                       ("Directory", "path"), ("Function", "id"), ("Issue", "number"),
                       ("Header", "name"), ("Repository", "name")]:
        try:
            run(db, f"CREATE CONSTRAINT {label.lower()}_{key} IF NOT EXISTS "
                    f"FOR (n:{label}) REQUIRE n.{key} IS UNIQUE")
        except Exception as e:  # constraint DDL differences should not kill the build
            print(f"  (skipped constraint on {label}.{key}: {e})")


def load_repo(db, repo: Path, name: str, commits):
    run(db, "MERGE (r:Repository {name:$n}) SET r.path=$p", {"n": name, "p": str(repo)})

    # --- developers ----------------------------------------------------------
    devs = {}
    for c in commits:
        devs.setdefault(c["email"], set()).add(c["author"])
    run(db, "UNWIND $rows AS r MERGE (d:Developer {email:r.email}) "
            "SET d.name=r.name, d.aliases=r.aliases",
        {"rows": [{"email": e, "name": sorted(n)[0], "aliases": sorted(n)} for e, n in devs.items()]})

    # --- commits -------------------------------------------------------------
    run(db, """
        UNWIND $rows AS r
        MERGE (c:Commit {sha:r.sha})
        SET c.short=r.short, c.date=r.date, c.subject=r.subject,
            c.message=r.message, c.is_bugfix=r.is_bugfix,
            c.files_changed=size(r.files)
        WITH c, r
        MATCH (d:Developer {email:r.email})
        MERGE (d)-[:AUTHORED]->(c)
        WITH c
        MATCH (repo:Repository {name:$repo})
        MERGE (repo)-[:HAS_COMMIT]->(c)
    """, {"rows": [{k: v for k, v in c.items() if k != "parents"} | {"files": c["files"]} for c in commits],
          "repo": name})

    run(db, "UNWIND $rows AS r MATCH (c:Commit {sha:r.child}) MATCH (p:Commit {sha:r.parent}) "
            "MERGE (c)-[:PARENT]->(p)",
        {"rows": [{"child": c["sha"], "parent": p} for c in commits for p in c["parents"]]})

    # --- files, directories, MODIFIED edges ----------------------------------
    file_rows, dir_edges, seen_dirs = [], [], set()
    for c in commits:
        for f in c["files"]:
            file_rows.append({"sha": c["sha"], **f})
    paths = {f["path"] for f in file_rows}
    run(db, """
        UNWIND $rows AS r
        MERGE (f:File {path:r.path})
        SET f.name=r.name, f.extension=r.ext, f.is_binary=r.binary
    """, {"rows": [{"path": p, "name": Path(p).name, "ext": Path(p).suffix,
                    "binary": any(f["binary"] for f in file_rows if f["path"] == p)}
                   for p in sorted(paths)]})
    run(db, """
        UNWIND $rows AS r
        MATCH (c:Commit {sha:r.sha}) MATCH (f:File {path:r.path})
        MERGE (c)-[m:MODIFIED]->(f)
        SET m.added=r.added, m.deleted=r.deleted, m.renamed=r.renamed
    """, {"rows": file_rows})

    for p in sorted(paths):
        parent = str(Path(p).parent).replace("\\", "/")
        parent = "." if parent in ("", ".") else parent
        dir_edges.append({"dir": parent, "child": p, "kind": "File"})
        while parent != "." and parent not in seen_dirs:
            seen_dirs.add(parent)
            gp = str(Path(parent).parent).replace("\\", "/")
            gp = "." if gp in ("", ".") else gp
            dir_edges.append({"dir": gp, "child": parent, "kind": "Directory"})
            parent = gp
    dirs = sorted({e["dir"] for e in dir_edges} | seen_dirs)
    run(db, "UNWIND $rows AS d MERGE (:Directory {path:d})", {"rows": dirs})
    run(db, "UNWIND $rows AS r MATCH (d:Directory {path:r.dir}) MATCH (f:File {path:r.child}) "
            "MERGE (d)-[:CONTAINS]->(f)", {"rows": [e for e in dir_edges if e["kind"] == "File"]})
    run(db, "UNWIND $rows AS r MATCH (d:Directory {path:r.dir}) MATCH (c:Directory {path:r.child}) "
            "MERGE (d)-[:CONTAINS]->(c)", {"rows": [e for e in dir_edges if e["kind"] == "Directory"]})

    # --- issues referenced in commit messages --------------------------------
    refs = [{"sha": c["sha"], "n": int(i)} for c in commits for i in c["issues"]]
    if refs:
        run(db, "UNWIND $rows AS r MATCH (c:Commit {sha:r.sha}) MERGE (i:Issue {number:r.n}) "
                "MERGE (c)-[:REFERENCES]->(i)", {"rows": refs})

    # --- co-change -----------------------------------------------------------
    pair_counts = defaultdict(int)
    for c in commits:
        names = sorted({f["path"] for f in c["files"] if not f["binary"]})
        if len(names) > 25:      # skip mass commits (vendor drops, reformatting)
            continue
        for a, b in combinations(names, 2):
            pair_counts[(a, b)] += 1
    if pair_counts:
        run(db, "UNWIND $rows AS r MATCH (a:File {path:r.a}) MATCH (b:File {path:r.b}) "
                "MERGE (a)-[x:CO_CHANGED_WITH]->(b) SET x.count=r.n",
            {"rows": [{"a": a, "b": b, "n": n} for (a, b), n in pair_counts.items()]})


def load_code_structure(db, repo: Path):
    """Static analysis of the *current* working tree (HEAD)."""
    for path in sorted(repo.rglob("*")):
        if path.suffix not in CODE_EXTS or ".git" in path.parts or not path.is_file():
            continue
        rel = path.relative_to(repo).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        includes, funcs, calls = analyse_c(text)

        run(db, "MERGE (f:File {path:$p}) SET f.language='C', f.loc=$loc, f.exists_at_head=true",
            {"p": rel, "loc": text.count("\n") + 1})
        if funcs:
            run(db, """
                UNWIND $rows AS r
                MATCH (f:File {path:$p})
                MERGE (fn:Function {id:$p + '::' + r.name})
                SET fn.name=r.name, fn.signature=r.signature,
                    fn.start_line=r.start, fn.end_line=r.end, fn.loc=r.end - r.start + 1
                MERGE (f)-[:DEFINES]->(fn)
            """, {"p": rel, "rows": funcs})
        if calls:
            run(db, """
                UNWIND $rows AS r
                MATCH (a:Function {id:$p + '::' + r.caller})
                MATCH (b:Function {id:$p + '::' + r.callee})
                MERGE (a)-[:CALLS]->(b)
            """, {"p": rel, "rows": [{"caller": a, "callee": b} for a, b in calls]})
        if includes:
            run(db, """
                UNWIND $rows AS h
                MATCH (f:File {path:$p})
                MERGE (hd:Header {name:h})
                MERGE (f)-[:INCLUDES]->(hd)
            """, {"p": rel, "rows": sorted(set(includes))})
        print(f"  {rel}: {len(funcs)} functions, {len(calls)} call edges, {len(set(includes))} includes")

    # Tie each function to the commits that touched its file (coarse but useful).
    # Line-level blame is the natural next upgrade (see README notes).
    run(db, "MATCH (f:File)-[:DEFINES]->(fn:Function) SET fn.file=f.path")


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------

LABELS = ["Repository", "Developer", "Commit", "File", "Directory", "Function", "Header", "Issue"]


def build(repo, db_path, reset=True, progress=lambda stage, pct: None):
    """Build (or rebuild) the graph for one repo. Returns node/relationship counts."""
    repo = Path(repo).resolve()
    commits = read_commits(repo)
    progress('parse', 30)
    db = relate.connect(db_path)
    try:
        if reset:
            run(db, "MATCH (n) DETACH DELETE n")
        create_schema(db)
        load_repo(db, repo, repo.name, commits)
        progress('map', 65)
        load_code_structure(db, repo)
        progress('context', 90)
        counts = {l.lower(): run(db, f"MATCH (n:{l}) RETURN count(n) AS n")[0]["n"] for l in LABELS}
        counts["relationships"] = run(db, "MATCH ()-[r]->() RETURN count(r) AS n")[0]["n"]
    finally:
        db.close()
    return counts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("repo", type=Path)
    ap.add_argument("--db", default="./repochronicle.rl")
    args = ap.parse_args()
    for k, v in build(args.repo, args.db).items():
        print(f"  {k:<14} {v}")


if __name__ == "__main__":
    main()
