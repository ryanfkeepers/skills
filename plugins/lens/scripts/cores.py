"""Code lenses that manage the run workspace and the repo-level cores.

workspace: resolves the run's base and adds an isolated jj workspace.
graph-core: builds the central graphify graph at trunk, or moves it to trunk (init).
graph:     moves the central graph to the run's base and snapshots it per run.
cleanup:   forgets and deletes the run workspace.
core:      locates, resolves and promotes the user-approved markdown cores
           (conventions, contract-layers).

Every write to a core happens under the repo's graph/.lock flock.

One repo has one home, <lens home>/<slug>/, named by repo_slug (or gh_slug when only owner and repo are known).
Cores built under an older name are found read-only through legacy_homes; nothing is moved.
"""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess

CORE_WORKSPACE = "lens-graph-core"
CORE_FILES = {
    "conventions": ("code.md", "tests.md"),
    "contract-layers": ("contract-layers.md",),
}


class CoreError(Exception):
    pass


def run(cmd, cwd=None, env=None):
    merged = dict(os.environ, **(env or {}))
    p = subprocess.run(cmd, cwd=cwd, env=merged, capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


runner = run


def must(cmd, cwd=None, env=None):
    code, out, err = runner(cmd, cwd=cwd, env=env)
    if code != 0:
        raise CoreError(f"{' '.join(cmd)} failed: {(err or out).strip()}")
    return out.strip()


def jj(repo, *args):
    return must(["jj", "--no-pager", "-R", repo, *args])


def commit_of(repo, rev):
    out = jj(repo, "log", "--no-graph", "-r", rev, "-T", 'commit_id ++ "\\n"')
    ids = out.split()
    if len(ids) != 1:
        raise CoreError(f"revision {rev!r} resolves to {len(ids)} commits")
    return ids[0]


def is_ancestor(repo, older, newer):
    out = jj(repo, "log", "--no-graph", "-r", f"{older} & ::{newer}", "-T", 'commit_id ++ "\\n"')
    return bool(out.split())


# ---- names and homes -----------------------------------------------------

GITHUB_REMOTE = re.compile(
    r"^(?:https?://(?:[^@/]+@)?github\.com/|(?:ssh://)?git@github\.com[:/])([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")


def gh_slug(owner, repo):
    return f"gh-{owner}-{repo}".lower()


def clone_url(owner, repo):
    return f"https://github.com/{owner}/{repo}.git"


def remote_urls(repo):
    code, out, _ = runner(["jj", "--no-pager", "-R", repo, "git", "remote", "list"])
    urls = {}
    for line in out.splitlines() if code == 0 else []:
        parts = line.split(None, 1)
        if len(parts) == 2:
            urls[parts[0]] = parts[1].strip()
    return urls


def github_origin(repo):
    """(owner, repo) of the GitHub repo a checkout tracks, or None. upstream wins over origin, so a fork's
    checkout shares the home of the repo its PRs target."""
    urls = remote_urls(repo)
    for name in ("upstream", "origin"):
        m = GITHUB_REMOTE.match(urls.get(name, ""))
        if m:
            return m.groups()
    return None


def repo_slug(repo):
    """The one name of a repo's home: gh-<owner>-<repo> when the checkout tracks GitHub, else
    local-<basename>-<sha256(realpath)[:8]>. Every checkout and worktree of a GitHub repo shares one home."""
    repo = os.path.realpath(repo)
    gh = github_origin(repo)
    if gh:
        return gh_slug(*gh)
    name = re.sub(r"[^a-z0-9_-]", "-", os.path.basename(repo).lower())
    return f"local-{name}-{hashlib.sha256(repo.encode()).hexdigest()[:8]}"


def repo_home(home, slug):
    return os.path.join(home, slug)


def recorded_repo(folder):
    """The checkout path a home's lensctl runs were made for, or None."""
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name, "status.json")
        if os.path.isfile(path):
            try:
                return read_json(path).get("repo")
            except (ValueError, OSError):
                continue
    return None


def legacy_homes(home, slug):
    """Other homes whose runs were made for the repo this slug names: lensctl's older <basename>-<hash> homes."""
    found = []
    if not os.path.isdir(home):
        return found
    for name in sorted(os.listdir(home)):
        folder = os.path.join(home, name)
        if name == slug or not os.path.isdir(folder):
            continue
        repo = recorded_repo(folder)
        if repo and os.path.isdir(repo) and repo_slug(repo) == slug:
            found.append(name)
    return found


def serving(home, slug, present):
    """The home that holds a core: the repo's own first, else an older home of the same repo, else the own."""
    if present(home, slug):
        return slug
    for old in legacy_homes(home, slug):
        if present(home, old):
            return old
    return slug


def searched(home, slug):
    """Every directory a core lookup for this repo reads, own home first."""
    return [repo_home(home, s) for s in [slug] + legacy_homes(home, slug)]


def legacy_report(home, slug):
    """What older homes of this repo hold, for init to show the user. Reads only."""
    rows = []
    for old in legacy_homes(home, slug):
        have = [k for k, present in CORE_PRESENT.items() if present(home, old)]
        if have:
            rows.append({"dir": repo_home(home, old), "cores": have})
    return rows


def ensure_clone(url, clone):
    """The home's managed jj clone of the repo, made on first use."""
    if os.path.isdir(os.path.join(clone, ".jj")):
        return
    if os.path.exists(clone):
        shutil.rmtree(clone)
    os.makedirs(os.path.dirname(clone), exist_ok=True)
    must(["jj", "--no-pager", "git", "clone", url, clone])


@contextlib.contextmanager
def locked(home, slug):
    folder = os.path.join(repo_home(home, slug), "graph")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, ".lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def read_json(path):
    with open(path) as f:
        return json.load(f)


def read_text(path):
    with open(path) as f:
        return f.read().strip()


def write_json(path, data):
    with open(path, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")


# ---- workspace -----------------------------------------------------------


def workspace_lens(run_dir, st, answers):
    """Resolve the base, ask about stale trunk bases, then add the workspace.

    A rewind re-runs this lens, so workspace.json is the record that the
    workspace is already created: reuse it, never add a second one.
    """
    repo = st["repo"]
    recorded = os.path.join(run_dir, "workspace.json")
    if os.path.exists(recorded):
        ws = read_json(recorded)
        if not os.path.isdir(ws["path"]):
            raise CoreError(f"workspace {ws['name']} is recorded but {ws['path']} is gone")
        return {"status": "done", "summary": f"workspace {ws['name']} already created, reused"}
    brief_base = os.path.join(run_dir, "brief", "base.json")
    base = st.get("base") or (read_json(brief_base).get("base") if os.path.exists(brief_base) else None) or "trunk()"
    base_commit = commit_of(repo, base)
    trunk_commit = commit_of(repo, "trunk()")
    if base_commit == trunk_commit:
        mode = "trunk"
    elif is_ancestor(repo, base_commit, trunk_commit):
        if not answers:
            return {"status": "needs_input", "question": {
                "question": f"The base {base} is an older trunk commit. Are you patching that "
                            "commit, or should the run move to the latest trunk?",
                "options": ["patch", "latest trunk"],
                "recommendation": "latest trunk",
            }}
        if answers[-1].startswith("latest"):
            mode, base, base_commit = "trunk", "trunk()", trunk_commit
        else:
            mode = "patch"
    else:
        mode = "branch"
    path = os.path.join(run_dir, "workspace")
    name = f"lens-{st['run_id']}"
    jj(repo, "workspace", "add", "--name", name, "-r", base_commit, path)
    change = jj(path, "log", "--no-graph", "-r", "@", "-T", "change_id")
    write_json(os.path.join(run_dir, "workspace.json"), {
        "path": path, "name": name, "base": base, "base_commit": base_commit,
        "mode": mode, "change_id": change,
    })
    return {"status": "done", "summary": f"workspace {name} on {base_commit[:12]} ({mode})"}


# ---- graph ---------------------------------------------------------------


def graphify_update(target, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    must(["graphify", "update", target], env={"GRAPHIFY_OUT": out_dir})


def graph_paths_at(home, slug):
    root = os.path.join(repo_home(home, slug), "graph")
    return {
        "root": root,
        "ws": os.path.join(root, "core", "workspace"),
        "out": os.path.join(root, "core", "out"),
        "commit": os.path.join(root, "core", "commit"),
    }


def graph_present_at(home, slug):
    p = graph_paths_at(home, slug)
    return os.path.exists(p["commit"]) and os.path.exists(os.path.join(p["out"], "graph.json"))


def graph_paths(home, slug):
    """Paths of the core graph in the home that holds it. "legacy" marks a graph found in an older home of
    this repo: readers use it, writers leave it alone."""
    at = serving(home, slug, graph_present_at)
    return dict(graph_paths_at(home, at), home=at, legacy=at != slug)


def core_graph_present(home, slug):
    return graph_present_at(home, serving(home, slug, graph_present_at))


def missing_cores(home, slug):
    """Names of the cores a run needs that are not built yet."""
    missing = []
    if not core_graph_present(home, slug):
        missing.append("graph")
    for kind in ("conventions", "contract-layers"):
        if not core_exists(home, slug, kind):
            missing.append(kind)
    return missing


def core_owner(st, home):
    """The jj repo that owns the core graph's workspace: the home's managed clone for a GitHub repo, so no
    checkout of the user's carries it, else the checkout itself."""
    gh = github_origin(st["repo"])
    if not gh:
        return st["repo"]
    clone = os.path.join(repo_home(home, st["repo_slug"]), "repo")
    ensure_clone(clone_url(*gh), clone)
    return clone


def ensure_commit(owner, commit, source):
    """Make commit (resolved in source) present in owner, fetching it when owner lacks it."""
    if owner == source:
        return
    try:
        commit_of(owner, commit)
        return
    except CoreError:
        pass
    jj(owner, "git", "fetch")
    try:
        commit_of(owner, commit)
    except CoreError:
        raise CoreError(f"commit {commit[:12]} of {source} is not on the remote, so the core graph kept in "
                        f"{owner} cannot move to it; push it first")


def advance_core_graph(owner, paths, target):
    """Move the core graph workspace to target and rebuild the graph. Caller holds the lock."""
    if not os.path.isdir(paths["ws"]):
        os.makedirs(os.path.dirname(paths["ws"]), exist_ok=True)
        jj(owner, "workspace", "add", "--name", CORE_WORKSPACE, "-r", target, paths["ws"])
    jj(paths["ws"], "new", target)
    graphify_update(paths["ws"], paths["out"])
    with open(paths["commit"], "w") as f:
        f.write(target + "\n")


def graph_core_lens(st, home):
    """Init: build the core graph at trunk, or move a present one forward to trunk."""
    repo, slug = st["repo"], st["repo_slug"]
    paths = graph_paths(home, slug)
    if paths["legacy"]:
        return {"status": "done", "summary": f"core graph found in older home {repo_home(home, paths['home'])}, "
                                              "used read-only and not moved"}
    with locked(home, slug):
        trunk = commit_of(repo, "trunk()")
        current = read_text(paths["commit"]) if core_graph_present(home, slug) else None
        if current == trunk:
            return {"status": "done", "summary": f"core graph already at {trunk[:12]}"}
        owner = core_owner(st, home)
        ensure_commit(owner, trunk, repo)
        if current is not None and not is_ancestor(owner, current, trunk):
            return {"status": "done", "summary": f"core graph at {current[:12]} is not behind trunk, left as is"}
        advance_core_graph(owner, paths, trunk)
    how = "built" if current is None else "advanced"
    return {"status": "done", "summary": f"{how} core graph at {trunk[:12]}"}


def graph_lens(run_dir, st, home):
    """Bring the core graph to the run's base when the run is newer, then snapshot it.

    The core graph is built by init. A run that finds none halts.
    """
    ws = read_json(os.path.join(run_dir, "workspace.json"))
    slug = st["repo_slug"]
    paths = graph_paths(home, slug)
    snap = os.path.join(repo_home(home, slug), "graph", "snapshots", st["run_id"])
    with locked(home, slug):
        if not core_graph_present(home, slug):
            raise CoreError("the core graph is missing; run /lens:init")
        core_commit = read_text(paths["commit"])
        base = ws["base_commit"]
        update_core = False
        if ws["mode"] == "trunk" and base != core_commit and not paths["legacy"]:
            owner = core_owner(st, home)
            try:
                ensure_commit(owner, base, st["repo"])
                update_core = is_ancestor(owner, core_commit, base)
            except CoreError:
                pass  # a stale or unpushed checkout: leave the core, rebuild this run's snapshot below
        if update_core:
            advance_core_graph(owner, paths, base)
            core_commit = base
        if os.path.exists(snap):
            shutil.rmtree(snap)
        shutil.copytree(paths["out"], os.path.join(snap, "base"))
    if core_commit != base:
        graphify_update(ws["path"], os.path.join(snap, "base"))
    shutil.copytree(os.path.join(snap, "base"), os.path.join(snap, "live"))
    write_json(os.path.join(run_dir, "snapshot.json"), {
        "base": os.path.join(snap, "base", "graph.json"),
        "live": os.path.join(snap, "live", "graph.json"),
        "live_out": os.path.join(snap, "live"),
        "core_commit": core_commit,
    })
    how = "updated core, " if update_core else ""
    return {"status": "done", "summary": f"{how}snapshot at {base[:12]} ({ws['mode']})"}


def refresh_live(run_dir):
    """Code-only refresh of the run's live snapshot from its workspace."""
    ws = read_json(os.path.join(run_dir, "workspace.json"))
    snap = read_json(os.path.join(run_dir, "snapshot.json"))
    graphify_update(ws["path"], snap["live_out"])


# ---- cleanup -------------------------------------------------------------


def cleanup_lens(run_dir, st):
    path = os.path.join(run_dir, "workspace.json")
    if not os.path.exists(path):
        return {"status": "done", "summary": "no workspace to clean up"}
    ws = read_json(path)
    jj(st["repo"], "workspace", "forget", ws["name"])
    if os.path.isdir(ws["path"]):
        shutil.rmtree(ws["path"])
    return {"status": "done", "summary": f"forgot and removed workspace {ws['name']}"}


# ---- markdown cores ------------------------------------------------------


def core_dirs_at(home, slug, kind):
    """Map of scope -> directory holding that scope's core files, in one home."""
    base = repo_home(home, slug)
    sub = "conventions" if kind == "conventions" else ""
    found = {}
    repo_dir = os.path.join(base, sub) if sub else base
    if all(os.path.exists(os.path.join(repo_dir, f)) for f in CORE_FILES[kind]):
        found["repo"] = repo_dir
    services = os.path.join(base, "services")
    if os.path.isdir(services):
        for svc in sorted(os.listdir(services)):
            d = os.path.join(services, svc, sub) if sub else os.path.join(services, svc)
            if any(os.path.exists(os.path.join(d, f)) for f in CORE_FILES[kind]):
                found[f"services/{svc}"] = d
    return found


def core_dirs(home, slug, kind):
    """core_dirs_at in the home that holds the core: the repo's own, else an older home of the same repo."""
    return core_dirs_at(home, serving(home, slug, lambda h, s: bool(core_dirs_at(h, s, kind))), kind)


def core_exists(home, slug, kind):
    return bool(core_dirs(home, slug, kind))


CORE_PRESENT = {
    "graph": graph_present_at,
    "conventions": lambda h, s: bool(core_dirs_at(h, s, "conventions")),
    "contract-layers": lambda h, s: bool(core_dirs_at(h, s, "contract-layers")),
}


def service_roots(home, slug, kind):
    at = serving(home, slug, CORE_PRESENT[kind])
    services = os.path.join(repo_home(home, at), "services")
    roots = {}
    if os.path.isdir(services):
        for svc in os.listdir(services):
            p = os.path.join(services, svc, "root.txt")
            if os.path.exists(p):
                roots[svc] = read_text(p).strip("/")
    return roots


def resolve(home, slug, kind, paths):
    """Core files that apply to the given repo-relative paths, service first."""
    dirs = core_dirs(home, slug, kind)
    roots = service_roots(home, slug, kind)
    files = []
    for path in paths:
        for svc, root in sorted(roots.items(), key=lambda x: -len(x[1])):
            if path == root or path.startswith(root + "/"):
                d = dirs.get(f"services/{svc}")
                if d:
                    files += [os.path.join(d, f) for f in CORE_FILES[kind]]
                break
    if "repo" in dirs:
        files += [os.path.join(dirs["repo"], f) for f in CORE_FILES[kind]]
    seen = []
    for f in files:
        if os.path.exists(f) and f not in seen:
            seen.append(f)
    return seen


def promote(run_dir, home, slug, kind):
    """Copy the run's approved pending core into the repo core, under the lock."""
    pending = os.path.join(run_dir, "pending", kind)
    if not os.path.isdir(pending):
        raise CoreError(f"nothing pending for {kind} in {pending}")
    base = repo_home(home, slug)
    sub = "conventions" if kind == "conventions" else ""
    moved = []
    with locked(home, slug):
        for scope in sorted(os.listdir(pending)):
            src = os.path.join(pending, scope)
            if scope == "repo":
                dest = os.path.join(base, sub) if sub else base
                moved += copy_core_files(src, dest, kind)
            elif scope == "services":
                for svc in sorted(os.listdir(src)):
                    svc_src = os.path.join(src, svc)
                    svc_dir = os.path.join(base, "services", svc)
                    dest = os.path.join(svc_dir, sub) if sub else svc_dir
                    moved += copy_core_files(svc_src, dest, kind)
                    root = os.path.join(svc_src, "root.txt")
                    if os.path.exists(root):
                        os.makedirs(svc_dir, exist_ok=True)
                        shutil.copy(root, os.path.join(svc_dir, "root.txt"))
    shutil.rmtree(pending)
    return moved


def copy_core_files(src, dest, kind):
    moved = []
    for f in CORE_FILES[kind]:
        p = os.path.join(src, f)
        if os.path.exists(p):
            os.makedirs(dest, exist_ok=True)
            shutil.copy(p, os.path.join(dest, f))
            moved.append(os.path.join(dest, f))
    return moved
