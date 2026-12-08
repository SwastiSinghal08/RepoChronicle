"""RepoChronicle server: accounts, per-user repositories, graph-building jobs, graph/metrics/chat APIs.
Run with ONE worker (single graph-database thread + in-process job state)."""
import base64, hashlib, hmac, json, os, re, secrets, shutil, sqlite3, subprocess, threading, time, uuid, zipfile, tempfile
from collections import Counter, defaultdict, deque
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode, urlparse

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import build_graph, tools
import os
from dotenv import load_dotenv
load_dotenv()
E = os.environ.get
DATA = Path(E("DATA_DIR", "./data")); GRAPHS, REPOS, DB = DATA / "graphs", DATA / "repos", DATA / "app.db"
for d in (GRAPHS, REPOS):
    d.mkdir(parents=True, exist_ok=True)
DEMO_URL = E("DEMO_REPO_URL", "https://github.com/SwastiSinghal08/HTTP-SERVER-.git")
MAX_COMMITS, MAX_REPOS = int(E("MAX_COMMITS", 5000)), int(E("MAX_REPOS_PER_USER", 5))
SECURE, BASE_URL = E("COOKIE_SECURE", "0") == "1", E("BASE_URL", "http://localhost:8000")
GH_ID, GH_SECRET = E("GITHUB_CLIENT_ID"), E("GITHUB_CLIENT_SECRET")
SB_URL = E("SUPABASE_URL", "").rstrip("/")
SB_ANON = E("SUPABASE_ANON_KEY", "")
SB_SERVICE = E("SUPABASE_SERVICE_ROLE_KEY", "")
SB_BUCKET = E("SUPABASE_STORAGE_BUCKET", "repo-graphs")
SB_AUTH = bool(SB_URL and SB_ANON)
SB_STORAGE = bool(SB_URL and SB_SERVICE)
app = FastAPI(title="RepoChronicle")


# ---------------------------------------------------------------- storage (SQLite: accounts + repo metadata)
def sql(q, *a, one=False):
    c = sqlite3.connect(DB, timeout=15); c.row_factory = sqlite3.Row
    try:
        cur = c.execute(q, a); c.commit()
        rows = [dict(r) for r in cur.fetchall()] if cur.description else []
        return (rows[0] if rows else None) if one else rows
    finally:
        c.close()


def init_db():
    sql("CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, email TEXT UNIQUE, pw TEXT, gh_login TEXT, gh_token TEXT, created REAL)")
    sql("CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id TEXT, created REAL)")
    sql("CREATE TABLE IF NOT EXISTS repos(id TEXT PRIMARY KEY, user_id TEXT, url TEXT, name TEXT, owner TEXT, status TEXT, "
        "stage TEXT, progress INTEGER, error TEXT, stats TEXT, language TEXT, branch TEXT, analyzed REAL, created REAL)")


# ---------------------------------------------------------------- Supabase Auth + private graph-object storage
def sb_headers(service=False):
    key = SB_SERVICE if service else SB_ANON
    if not SB_URL or not key:
        raise HTTPException(503, "Supabase is not configured. Set SUPABASE_URL and the required Supabase key.")
    return {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"}


def sb_auth(path, payload):
    try:
        r = httpx.post(f"{SB_URL}/auth/v1/{path}", headers=sb_headers(), json=payload, timeout=20)
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Could not reach Supabase Auth: {type(e).__name__}")
    if r.is_error:
        try: msg = r.json().get("msg") or r.json().get("message") or r.json().get("error_description")
        except Exception: msg = None
        raise HTTPException(r.status_code if r.status_code < 500 else 502, msg or "Supabase authentication failed.")
    return r.json()


def sb_storage_key(rid):
    row = sql("SELECT user_id FROM repos WHERE id=?", rid, one=True)
    owner = (row or {}).get("user_id") or "public-demo"
    return f"{owner}/{rid}/graph.zip"


def pack_graph(rid):
    files = list(GRAPHS.glob(f"{rid}.rl*"))
    if not files:
        raise RuntimeError("Relate graph store was not created.")
    tmp = GRAPHS / f".{rid}.upload.zip"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            if f.is_file(): z.write(f, f.name)
            elif f.is_dir():
                for child in f.rglob("*"):
                    if child.is_file(): z.write(child, str(child.relative_to(GRAPHS)))
    return tmp


def persist_graph(rid):
    if not SB_STORAGE: return
    archive = pack_graph(rid)
    try:
        key = sb_storage_key(rid)
        headers = {"apikey": SB_SERVICE, "Authorization": f"Bearer {SB_SERVICE}", "Content-Type": "application/zip", "x-upsert": "true"}
        r = httpx.post(f"{SB_URL}/storage/v1/object/{SB_BUCKET}/{key}", headers=headers, content=archive.read_bytes(), timeout=120)
        if r.is_error: raise RuntimeError(f"Supabase Storage upload failed ({r.status_code}): {r.text[:250]}")
    finally:
        archive.unlink(missing_ok=True)


def restore_graph(rid):
    if any(GRAPHS.glob(f"{rid}.rl*")): return True
    if not SB_STORAGE: return False
    key = sb_storage_key(rid)
    headers = {"apikey": SB_SERVICE, "Authorization": f"Bearer {SB_SERVICE}"}
    r = httpx.get(f"{SB_URL}/storage/v1/object/{SB_BUCKET}/{key}", headers=headers, timeout=120)
    if r.status_code == 404: return False
    if r.is_error: raise HTTPException(502, f"Supabase Storage download failed ({r.status_code}).")
    tmp = GRAPHS / f".{rid}.download.zip"
    tmp.write_bytes(r.content)
    try:
        with zipfile.ZipFile(tmp) as z:
            for name in z.namelist():
                # Only allow graph files belonging to this repository ID.
                target = Path(name)
                if target.is_absolute() or ".." in target.parts: raise RuntimeError("Unsafe graph archive path.")
                if not (name.startswith(rid + ".rl") or name.startswith(rid + ".rl/")):
                    raise RuntimeError("Unexpected file in graph archive.")
            z.extractall(GRAPHS)
    finally: tmp.unlink(missing_ok=True)
    return True

# ---------------------------------------------------------------- auth
def hash_pw(p, salt=None):
    salt = salt or secrets.token_bytes(16)
    return salt.hex() + ":" + hashlib.scrypt(p.encode(), salt=salt, n=2 ** 14, r=8, p=1).hex()


def check_pw(p, stored):
    return bool(stored) and hmac.compare_digest(hash_pw(p, bytes.fromhex(stored.split(":")[0])), stored)


_hits: dict = defaultdict(deque)


def limit(key, n, per=60):
    q, now = _hits[key], time.time()
    while q and q[0] < now - per:
        q.popleft()
    if len(q) >= n:
        raise HTTPException(429, "Too many requests. Please slow down a little.")
    q.append(now)


def ip(req: Request):
    return (req.headers.get("x-forwarded-for") or req.client.host).split(",")[0].strip()


def user_opt(req: Request):
    t = req.cookies.get("rc_session")
    return t and sql("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=?", t, one=True) or None


def user_req(u=Depends(user_opt)):
    if not u:
        raise HTTPException(401, "Please log in.")
    return u


def start_session(resp, uid):
    t = secrets.token_urlsafe(32)
    sql("INSERT INTO sessions VALUES(?,?,?)", t, uid, time.time())
    resp.set_cookie("rc_session", t, httponly=True, samesite="lax", secure=SECURE, max_age=30 * 86400)


class Cred(BaseModel):
    email: str
    password: str


@app.post("/api/auth/signup")
def signup(c: Cred, req: Request, resp: Response):
    limit("auth:" + ip(req), 10)
    e = c.email.strip().lower()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", e) or len(c.password) < 8:
        raise HTTPException(400, "Enter a valid email and a password of at least 8 characters.")
    if SB_AUTH:
        redirect = BASE_URL + "/?auth_callback=1"
        result = sb_auth("signup?" + urlencode({"redirect_to": redirect}), {"email": e, "password": c.password})
        user = result.get("user") or {}
        if user.get("id") and result.get("session"):
            upsert_user(user["id"], e)
            start_session(resp, user["id"])
            return {"ok": True, "verified": True}
        return {"ok": True, "verification_required": True, "message": "Check your inbox and click the verification link before logging in."}
    raise HTTPException(503, "Email verification requires Supabase Auth. Configure SUPABASE_URL and SUPABASE_ANON_KEY.")


def upsert_user(uid, email):
    sql("INSERT INTO users(id,email,created) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET email=excluded.email", uid, email, time.time())


@app.post("/api/auth/login")
def login(c: Cred, req: Request, resp: Response):
    limit("auth:" + ip(req), 10)
    if not SB_AUTH:
        raise HTTPException(503, "Configure Supabase Auth to enable verified email/password login.")
    result = sb_auth("token?grant_type=password", {"email": c.email.strip().lower(), "password": c.password})
    user = result.get("user") or {}
    if not user.get("email_confirmed_at"):
        raise HTTPException(403, "Verify your email address before logging in.")
    upsert_user(user["id"], user.get("email", c.email.strip().lower()))
    start_session(resp, user["id"])
    return {"ok": True}


@app.post("/api/auth/session")
def auth_session(body: dict, resp: Response):
    token = str(body.get("access_token", ""))
    if not token or not SB_AUTH: raise HTTPException(400, "Missing Supabase confirmation session.")
    try:
        r = httpx.get(f"{SB_URL}/auth/v1/user", headers={"apikey": SB_ANON, "Authorization": f"Bearer {token}"}, timeout=15)
        r.raise_for_status(); user = r.json()
    except httpx.HTTPError:
        raise HTTPException(401, "Email verification could not be confirmed. Open the newest email link.")
    if not user.get("email_confirmed_at"): raise HTTPException(403, "Email address is not verified yet.")
    upsert_user(user["id"], user["email"])
    start_session(resp, user["id"])
    return {"ok": True}


@app.post("/api/auth/logout")
def logout(req: Request, resp: Response):
    sql("DELETE FROM sessions WHERE token=?", req.cookies.get("rc_session", ""))
    resp.delete_cookie("rc_session")
    return {"ok": True}


@app.get("/api/me")
def me(u=Depends(user_opt)):
    return {"user": u and {"email": u["email"], "github": u["gh_login"]}, "github_login_enabled": bool(GH_ID)}


@app.get("/auth/github")
def gh_start():
    if not GH_ID:
        raise HTTPException(404, "GitHub login is not configured on this server.")
    st = secrets.token_urlsafe(16)
    r = RedirectResponse("https://github.com/login/oauth/authorize?" + urlencode({
        "client_id": GH_ID, "scope": "read:user user:email repo", "state": st, "redirect_uri": BASE_URL + "/auth/github/callback"}))
    r.set_cookie("gh_state", st, httponly=True, samesite="lax", max_age=600, secure=SECURE)
    return r


@app.get("/auth/github/callback")
def gh_callback(code: str, state: str, req: Request, u=Depends(user_opt)):
    if not GH_ID or state != req.cookies.get("gh_state"):
        raise HTTPException(400, "Invalid OAuth state. Please try again.")
    tok = httpx.post("https://github.com/login/oauth/access_token", headers={"Accept": "application/json"}, timeout=15,
                     data={"client_id": GH_ID, "client_secret": GH_SECRET, "code": code}).json().get("access_token")
    if not tok:
        raise HTTPException(400, "GitHub did not return a token.")
    h = {"Authorization": f"Bearer {tok}"}
    gh = httpx.get("https://api.github.com/user", headers=h, timeout=15).json()
    mails = httpx.get("https://api.github.com/user/emails", headers=h, timeout=15).json()
    email = next((m["email"].lower() for m in mails if m.get("primary") and m.get("verified")), None)
    uid = u["id"] if u else None
    if not uid:
        if not email:
            raise HTTPException(400, "Your GitHub account has no verified primary email.")
        ex = sql("SELECT id FROM users WHERE email=?", email, one=True)
        uid = ex["id"] if ex else uuid.uuid4().hex[:12]
        if not ex:
            sql("INSERT INTO users(id,email,created) VALUES(?,?,?)", uid, email, time.time())
    sql("UPDATE users SET gh_login=?, gh_token=? WHERE id=?", gh["login"], tok, uid)
    r = RedirectResponse("/#/app")
    start_session(r, uid)
    r.delete_cookie("gh_state")
    return r


# ---------------------------------------------------------------- repositories + background analysis
GH_RE = re.compile(r"^https://github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")
LANGS = {".c": "C", ".h": "C", ".py": "Python", ".js": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript", ".java": "Java",
         ".go": "Go", ".rs": "Rust", ".cpp": "C++", ".rb": "Ruby", ".cs": "C#", ".php": "PHP"}


def view(r):
    return {**{k: r[k] for k in ("id", "url", "name", "owner", "status", "stage", "progress", "error", "language", "branch",
                                 "analyzed", "created")}, "stats": json.loads(r["stats"] or "null"), "is_demo": r["id"] == "demo"}


def access(rid, u):
    r = sql("SELECT * FROM repos WHERE id=?", rid, one=True)
    if not r or (r["user_id"] and (not u or u["id"] != r["user_id"])):
        raise HTTPException(404, "Repository not found.")
    return r


def open_graph(rid, u):
    r = access(rid, u)
    if r["status"] != "ready":
        raise HTTPException(409, "This repository is still being analyzed.")
    try:
        if not restore_graph(rid):
            raise HTTPException(404, "The saved graph store is missing. Re-analyze this repository.")
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Could not restore graph from Supabase: {type(e).__name__}")
    tools.use_graph(str(GRAPHS / f"{rid}.rl"))
    return r


def run_job(rid, token=None):
    upd = lambda **k: sql("UPDATE repos SET " + ",".join(f"{c}=?" for c in k) + " WHERE id=?", *k.values(), rid)
    dest, store = REPOS / rid, GRAPHS / f"{rid}.rl"
    try:
        r = sql("SELECT * FROM repos WHERE id=?", rid, one=True)
        shutil.rmtree(dest, ignore_errors=True)
        auth = ["-c", "http.extraHeader=Authorization: Basic " + base64.b64encode(f"x-access-token:{token}".encode()).decode()] if token else []
        p = subprocess.run(["git", *auth, "clone", "--quiet", "--", r["url"], str(dest)], capture_output=True, text=True,
                           timeout=300, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        if p.returncode:
            raise RuntimeError("Could not clone this repository. Is it public? Connect GitHub to analyze private repositories.")
        git = lambda *a: subprocess.run(["git", "-C", str(dest), *a], capture_output=True, text=True).stdout.strip()
        n = int(git("rev-list", "--count", "--all") or 0)
        if n > MAX_COMMITS:
            raise RuntimeError(f"This repository has {n} commits; this deployment analyzes up to {MAX_COMMITS}.")
        ext = Counter(LANGS[Path(f).suffix] for f in git("ls-files").splitlines() if Path(f).suffix in LANGS)
        upd(stage="parse", progress=25, branch=git("rev-parse", "--abbrev-ref", "HEAD"), language=(ext.most_common(1) or [("—",)])[0][0])
        tools.run_exclusive(lambda: tools.close_graph(str(store)))
        for f in GRAPHS.glob(f"{rid}.rl*"):
            shutil.rmtree(f) if f.is_dir() else f.unlink()
        stats = build_graph.build(dest, str(store), progress=lambda s, pc: upd(stage=s, progress=pc))
        persist_graph(rid)
        upd(status="ready", stage="done", progress=100, stats=json.dumps(stats), analyzed=time.time(), error=None)
    except Exception as e:
        upd(status="failed", error=str(e)[:300])
    finally:
        shutil.rmtree(dest, ignore_errors=True)


def start_job(rid, token=None):
    threading.Thread(target=run_job, args=(rid, token), daemon=True).start()


class RepoReq(BaseModel):
    url: str


@app.post("/api/repos")
def add_repo(b: RepoReq, u=Depends(user_req)):
    m = GH_RE.match(b.url.strip())
    if not m:
        raise HTTPException(400, "Enter a GitHub repository URL, like https://github.com/owner/repo.")
    if sql("SELECT COUNT(*) AS n FROM repos WHERE user_id=?", u["id"], one=True)["n"] >= MAX_REPOS:
        raise HTTPException(400, f"You can connect up to {MAX_REPOS} repositories. Remove one first.")
    owner, name = m.groups()
    rid = uuid.uuid4().hex[:10]
    sql("INSERT INTO repos(id,user_id,url,name,owner,status,stage,progress,created) VALUES(?,?,?,?,?,'running','clone',2,?)",
        rid, u["id"], f"https://github.com/{owner}/{name}", name, owner, time.time())
    start_job(rid, u["gh_token"])
    return {"id": rid}


@app.get("/api/repos")
def list_repos(u=Depends(user_req)):
    return [view(r) for r in sql("SELECT * FROM repos WHERE user_id=? ORDER BY created DESC", u["id"])]


@app.get("/api/repos/{rid}")
def get_repo(rid: str, u=Depends(user_opt)):
    return view(access(rid, u))


@app.delete("/api/repos/{rid}")
def delete_repo(rid: str, u=Depends(user_req)):
    r = access(rid, u)
    if not r["user_id"]:
        raise HTTPException(403, "The demo repository cannot be removed.")
    tools.run_exclusive(lambda: tools.close_graph(str(GRAPHS / f"{rid}.rl")))
    for f in GRAPHS.glob(f"{rid}.rl*"):
        shutil.rmtree(f) if f.is_dir() else f.unlink()
    if SB_STORAGE:
        key = sb_storage_key(rid)
        headers = {"apikey": SB_SERVICE, "Authorization": f"Bearer {SB_SERVICE}"}
        try: httpx.delete(f"{SB_URL}/storage/v1/object/{SB_BUCKET}/{key}", headers=headers, timeout=20)
        except httpx.HTTPError: pass
    sql("DELETE FROM repos WHERE id=?", rid)
    return {"ok": True}


@app.post("/api/demo/retry")
def retry_demo():
    current = sql("SELECT status FROM repos WHERE id='demo'", one=True)
    if not current:
        sql("INSERT INTO repos(id,user_id,url,name,owner,status,stage,progress,created) VALUES('demo',NULL,?,?,?,'running','clone',2,?)",
            DEMO_URL, "HTTP-SERVER-", "SwastiSinghal08", time.time())
    else:
        sql("UPDATE repos SET status='running',stage='clone',progress=2,error=NULL WHERE id='demo'")
    start_job("demo")
    return {"ok": True}


@app.on_event("startup")
def startup():
    init_db()
    sql("UPDATE repos SET status='failed', error='Interrupted by a server restart. Remove and re-add the repository.' WHERE status='running' AND id<>'demo'")
    sql("INSERT OR IGNORE INTO repos(id,user_id,url,name,owner,status,stage,progress,created) VALUES('demo',NULL,?,?,?,'running','clone',2,?)",
        DEMO_URL, "HTTP-SERVER-", "SwastiSinghal08", time.time())
    d = sql("SELECT status FROM repos WHERE id='demo'", one=True)
    local_demo = any(GRAPHS.glob("demo.rl*"))
    if d["status"] == "ready" and not local_demo and SB_STORAGE:
        try: local_demo = restore_graph("demo")
        except Exception: local_demo = False
    if d["status"] != "ready" or not local_demo:
        sql("UPDATE repos SET status='running', stage='clone', progress=2, error=NULL WHERE id='demo'")
        start_job("demo")


@app.on_event("shutdown")
def shutdown():
    tools.run_exclusive(tools.close_graph)


# ---------------------------------------------------------------- graph + metrics
NODES = {"Developer": ("email", "name"), "Commit": ("sha", "short"), "File": ("path", "name"),
         "Directory": ("path", "path"), "Function": ("id", "name")}
EDGES = [("AUTHORED", "Developer", "email", "Commit", "sha"), ("MODIFIED", "Commit", "sha", "File", "path"),
         ("PARENT", "Commit", "sha", "Commit", "sha"), ("CONTAINS", "Directory", "path", "File", "path"),
         ("CONTAINS", "Directory", "path", "Directory", "path"), ("DEFINES", "File", "path", "Function", "id"),
         ("CALLS", "Function", "id", "Function", "id"), ("CO_CHANGED_WITH", "File", "path", "File", "path")]
VIEWS = {"structure": {"Directory", "File", "Function"}, "history": {"Developer", "Commit", "File"}, "all": set(NODES)}


@app.get("/api/repos/{rid}/graph")
def graph(rid: str, view: Literal["structure", "history", "all"] = "all", max_commits: int = Query(120, ge=10, le=500), u=Depends(user_opt)):
    open_graph(rid, u)
    labels, seen, els = VIEWS[view], set(), []
    for lab, (k, l) in NODES.items():
        if lab in labels:
            q = f"MATCH (n:{lab}) RETURN n.{k} AS key, n.{l} AS label" + (", n.date AS d ORDER BY d DESC LIMIT $m" if lab == "Commit" else "")
            for r in tools._q(q, **({"m": max_commits} if lab == "Commit" else {})):
                nid = f"{lab}:{r['key']}"; seen.add(nid)
                els.append({"data": {"id": nid, "label": r["label"], "type": lab, "key": r["key"]}})
    for rel, la, ka, lb, kb in EDGES:
        if la in labels and lb in labels:
            for r in tools._q(f"MATCH (a:{la})-[:{rel}]->(b:{lb}) RETURN a.{ka} AS s, b.{kb} AS t"):
                s, t = f"{la}:{r['s']}", f"{lb}:{r['t']}"
                if s in seen and t in seen:
                    els.append({"data": {"id": f"{s}>{rel}>{t}", "source": s, "target": t, "rel": rel}})
    return {"elements": els}


@app.get("/api/repos/{rid}/metrics")
def metrics(rid: str, u=Depends(user_opt)):
    r = open_graph(rid, u)
    one = lambda q: tools._q(q)[0]["n"]
    churn = tools._q("MATCH ()-[m:MODIFIED]->() RETURN sum(m.added) AS a, sum(m.deleted) AS d")[0]
    days: dict = {}
    for x in tools._q("MATCH (c:Commit) RETURN c.date AS d"):
        days[x["d"][:10]] = days.get(x["d"][:10], 0) + 1
    return {"repo": view(r), "totals": {l.lower() + "s": one(f"MATCH (n:{l}) RETURN count(n) AS n") for l in ("Commit", "Developer", "File", "Function")},
            "relationships": one("MATCH ()-[r]->() RETURN count(r) AS n"), "lines_added": churn["a"], "lines_deleted": churn["d"],
            "timeline": [{"day": d, "n": n} for d, n in sorted(days.items())],
            "contributors": tools._q("MATCH (d:Developer)-[:AUTHORED]->(c:Commit) RETURN d.name AS name, count(c) AS commits ORDER BY commits DESC LIMIT 15"),
            "hotspots": tools.get_hotspots(15)["hotspots"]}


class ToolCall(BaseModel):
    arguments: dict = {}


@app.post("/api/repos/{rid}/tools/{name}")
def run_tool(rid: str, name: str, call: ToolCall, u=Depends(user_opt)):
    open_graph(rid, u)
    return tools.call_tool(name, call.arguments)


@app.get("/api/repos/{rid}/assistant-schema")
def assistant_schema(rid: str, u=Depends(user_opt)):
    """Return the repository-scoped prompt and tool definitions for browser-local Ollama."""
    r = open_graph(rid, u)
    spec = [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]}} for t in tools.TOOL_SCHEMAS]
    return {"system": SYSTEM + f" Active repository: {r['owner']}/{r['name']}.", "tools": spec}


# ---------------------------------------------------------------- AI assistant (Claude + any OpenAI-compatible API)
SYSTEM = ("You are RepoChronicle, an assistant that answers questions about a Git repository using a knowledge graph. "
          "ALWAYS call the provided tools to get facts; never guess. Answer only from tool results, cite commit SHAs, file paths "
          "and line numbers, and say plainly when the data cannot answer. If a tool returns an error with suggestions, retry with "
          "a valid value. Be concise.")
LIMIT_MSG = "I reached the tool-call limit before finishing. Try a narrower question."
LOCAL_HOSTS = {"localhost", "127.0.0.1", "host.docker.internal"}


class ChatReq(BaseModel):
    message: str
    history: list[dict] = []
    provider: Literal["anthropic", "openai", "gemini", "openrouter", "groq"] = "openai"
    api_key: str = ""     # supplied by the guest per request; never stored or logged
    model: str = ""
    base_url: str = ""    # OpenAI-compatible endpoint (OpenAI, OpenRouter, Groq, local Ollama...)


def _run(name, args, trace):
    res = tools.call_tool(name, args or {})
    trace.append({"tool": name, "args": args, "ok": "error" not in res})
    return json.dumps(res, default=str)[:6000]


def _base(url):
    url = (url or "https://api.openai.com/v1").rstrip("/")
    h = urlparse(url).hostname or ""
    allowed = set(E("ALLOWED_LLM_HOSTS", "api.openai.com,openrouter.ai,api.groq.com,api.mistral.ai,api.deepseek.com,api.together.xyz,generativelanguage.googleapis.com").split(","))
    if h not in allowed and not (h in LOCAL_HOSTS and E("ALLOW_LOCAL_LLM", "1") == "1"):
        raise HTTPException(400, f"The LLM host '{h}' is not allowed on this server.")
    return url, h in LOCAL_HOSTS


def _openai(system, msgs, trace, key, model, base):
    spec = [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]}} for t in tools.TOOL_SCHEMAS]
    m = [{"role": "system", "content": system}] + msgs
    for _ in range(6):
        r = httpx.post(base + "/chat/completions", headers={"Authorization": f"Bearer {key}"}, timeout=180,
                       json={"model": model, "messages": m, "tools": spec})
        r.raise_for_status()
        msg = r.json()["choices"][0]["message"]
        m.append({k: v for k, v in msg.items() if v is not None})
        if not msg.get("tool_calls"):
            return msg.get("content") or ""
        for c in msg["tool_calls"]:
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except ValueError:
                args = {}
            m.append({"role": "tool", "tool_call_id": c["id"], "content": _run(c["function"]["name"], args, trace)})
    return LIMIT_MSG


def _claude(system, msgs, trace, key, model):
    m = list(msgs)
    for _ in range(6):
        r = httpx.post("https://api.anthropic.com/v1/messages", headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=120,
                       json={"model": model, "max_tokens": 1500, "system": system, "tools": tools.TOOL_SCHEMAS, "messages": m})
        r.raise_for_status()
        c = r.json()["content"]
        m.append({"role": "assistant", "content": c})
        uses = [b for b in c if b["type"] == "tool_use"]
        if not uses:
            return "".join(b.get("text", "") for b in c)
        m.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": b["id"], "content": _run(b["name"], b["input"], trace)} for b in uses]})
    return LIMIT_MSG


@app.post("/api/repos/{rid}/chat")
def chat(rid: str, b: ChatReq, req: Request, u=Depends(user_opt)):
    limit("chat:" + ip(req), 20)
    r = open_graph(rid, u)
    trace, system = [], SYSTEM + f" Active repository: {r['owner']}/{r['name']}."
    msgs = [{"role": m["role"], "content": str(m["content"])} for m in b.history[-8:] if m.get("role") in ("user", "assistant")] + [{"role": "user", "content": b.message}]
    try:
        if b.provider == "anthropic":
            key = b.api_key or E("ANTHROPIC_API_KEY", "")
            if not key:
                raise HTTPException(400, "Add your Anthropic API key in AI settings.")
            ans = _claude(system, msgs, trace, key, b.model or E("ANTHROPIC_MODEL", "claude-sonnet-4-5"))
        else:
            defaults = {
                "openai": "https://api.openai.com/v1",
                "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
                "openrouter": "https://openrouter.ai/api/v1",
                "groq": "https://api.groq.com/openai/v1",
            }
            base, local = _base(b.base_url or defaults.get(b.provider, "https://api.openai.com/v1"))
            key = b.api_key or E("OPENAI_API_KEY", "") or ("ollama" if local else "")
            if not key:
                raise HTTPException(400, "Add your provider API key in AI settings.")
            ans = _openai(system, msgs, trace, key, b.model or E("OPENAI_MODEL", "gpt-4o-mini"), base)
    except httpx.HTTPStatusError as e:
        raise HTTPException(502, f"The LLM provider returned {e.response.status_code}: {e.response.text[:200]}")
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Could not reach the LLM provider ({type(e).__name__}).")
    return {"answer": ans, "tools_used": trace}


@app.get("/api/config")
def config():
    return {"github_login_enabled": bool(GH_ID), "max_repos": MAX_REPOS, "max_commits": MAX_COMMITS}


@app.get("/api/health")
def health():
    return {"status": "ok"}


STATIC_DIR = Path(__file__).parent / "static"
STATIC_DIR.mkdir(exist_ok=True)
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="ui")
