#!/usr/bin/python3 -IS
"""Fixed read-only requests for the DBpedia KG Catalog checkouts."""

import base64
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import pwd
from pathlib import Path
import re
import selectors
import stat
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, parse_qs
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


ACCOUNT_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
CODEX = ACCOUNT_HOME / ".codex"
CONFIG = CODEX / "dbpedia-catalog-read.json"
GH = str(ACCOUNT_HOME / ".local/bin/gh")
GIT = "/usr/bin/git"
REPOSITORIES = {"backend": "dbpedia/kg-catalog", "web": "dbpedia/kg-catalog-web"}
BACKEND = REPOSITORIES["backend"]
GH_ENV = {
    "HOME": str(ACCOUNT_HOME),
    "PATH": "/usr/bin:/bin",
    "GH_CONFIG_DIR": str(ACCOUNT_HOME / ".config/gh"),
    "GH_HOST": "github.com",
    "GH_NO_EXTENSION_UPDATE_NOTIFIER": "1",
    "GH_NO_UPDATE_NOTIFIER": "1",
    "GH_PAGER": "/bin/cat",
    "GH_PROMPT_DISABLED": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
}
GITHUB_LISTS = {
    "issues": ("issue", "list", "--limit", "20"),
    "prs": ("pr", "list", "--limit", "20"),
    "runs": ("run", "list", "--limit", "20"),
}
GITHUB_DETAILS = {
    "issue": ("issue", "view", "--comments"),
    "pr": ("pr", "view", "--comments"),
    "pr-diff": ("pr", "diff"),
    "pr-checks": ("pr", "checks"),
    "run": ("run", "view"),
    "run-logs": ("run", "view", "--log"),
}

CATALOG = "https://databus.dbpedia.org/knowledge-graph-catalog"
ENDPOINTS = {
    "databus": "https://databus.dbpedia.org/sparql",
    "moss-dev": "https://moss.dev.dbpedia.link/sparql",
    "moss-prod": "https://moss.mods.dbpedia.org/sparql",
}
PREFIXES = """PREFIX db: <https://dataid.dbpedia.org/databus#>
PREFIX dct: <http://purl.org/dc/terms/>
PREFIX dcat: <http://www.w3.org/ns/dcat#>
PREFIX mon: <https://kg-catalog.dbpedia.org/ns/monitoring#>
"""
CATALOG_QUERIES = {
    ("databus", "catalog-smoke"): "ASK {{ ?kg a db:Group ; db:account <{resource}> . }}",
    ("moss-dev", "catalog-size"): "SELECT DISTINCT ?bytes WHERE {{ <{resource}> dcat:byteSize ?bytes . }} LIMIT 50",
    ("moss-dev", "monitoring-smoke"): "ASK {{ ?observation a mon:Check ; mon:group ?kg . }}",
}
KG_QUERIES = {
    ("databus", "kg-versions"): """SELECT DISTINCT ?version ?artifact ?label WHERE {{
  ?version a db:Version ; db:group <{resource}> .
  OPTIONAL {{ ?version db:artifact ?artifact . }}
  OPTIONAL {{ ?version dct:hasVersion ?label . }}
}}
ORDER BY ?version
LIMIT 50""",
    ("moss-dev", "kg-size"): "SELECT DISTINCT ?bytes WHERE {{ <{resource}> dcat:byteSize ?bytes . }} LIMIT 50",
    ("moss-dev", "kg-monitoring"): """SELECT ?observation ?type ?checkedAt ?outcome WHERE {{
  ?observation a mon:Check ; mon:group <{resource}> ;
      mon:checkType ?type ; mon:checkedAt ?checkedAt ; mon:outcome ?outcome .
}}
ORDER BY DESC(?checkedAt) DESC(STR(?observation))
LIMIT 50""",
}
USAGE = """Usage:
  dbpedia-catalog github-read {web|backend} {repo|issues|prs|runs}
  dbpedia-catalog github-read {web|backend} {issue|pr|pr-diff|pr-checks|run|run-logs} ID
  dbpedia-catalog github-read backend {scan|preflight|open-prs|labels|closed-prs}
  dbpedia-catalog github-read backend {pr-evidence|pr-changes|pr-review|issue-context|catalog-context|path-history} ID
  dbpedia-catalog sparql-read databus catalog-smoke
  dbpedia-catalog sparql-read databus kg-versions KG-ID
  dbpedia-catalog sparql-read {moss-dev|moss-prod} {catalog-size|monitoring-smoke}
  dbpedia-catalog sparql-read {moss-dev|moss-prod} {kg-size|kg-monitoring} KG-ID"""


class RefuseRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, new_url):
        return None


def github_command(arguments):
    if len(arguments) < 2:
        raise ValueError("Choose a GitHub repository alias and a read operation.")
    alias, action, *rest = arguments
    if alias not in REPOSITORIES:
        raise ValueError("Unknown GitHub repository alias.")
    repository = "github.com/" + REPOSITORIES[alias]
    if action == "repo" and not rest:
        return [GH, "repo", "view", repository, "--json",
                "nameWithOwner,description,url,defaultBranchRef"]
    if action in GITHUB_LISTS and not rest:
        return [GH, *GITHUB_LISTS[action], "--repo", repository]
    if action in GITHUB_DETAILS and len(rest) == 1 and re.fullmatch(r"[1-9][0-9]{0,18}", rest[0]):
        return [GH, *GITHUB_DETAILS[action], rest[0], "--repo", repository]
    raise ValueError("Unknown GitHub operation or invalid arguments.")


def sparql_request(arguments):
    if len(arguments) < 2:
        raise ValueError("Choose a SPARQL endpoint alias and a named query.")
    endpoint, name, *rest = arguments
    key = ("moss-dev" if endpoint == "moss-prod" else endpoint, name)
    if key in CATALOG_QUERIES and not rest:
        template, resource = CATALOG_QUERIES[key], CATALOG
    elif key in KG_QUERIES and len(rest) == 1 and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", rest[0]):
        template, resource = KG_QUERIES[key], CATALOG + "/" + rest[0]
    else:
        raise ValueError("Unknown SPARQL endpoint or query, or invalid arguments.")
    params = {"query": PREFIXES + template.format(resource=resource)}
    if endpoint == "databus":
        params.update(format="application/sparql-results+json", timeout="0")
    return Request(
        ENDPOINTS[endpoint] + "?" + urlencode(params),
        headers={"Accept": "application/sparql-results+json"},
        method="GET",
    )


def run_query(request):
    opener = build_opener(ProxyHandler({}), RefuseRedirects())
    limit = 1024 * 1024
    with opener.open(request, timeout=20) as response:
        if (response.status != 200
                or response.headers.get("X-SQL-State", "00000") != "00000"
                or response.headers.get("X-SQL-Message")
                or response.headers.get("X-SPARQL-MaxRows")):
            raise ValueError("Incomplete SPARQL response.")
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("SPARQL response exceeded 1 MiB.")
    result = json.loads(data)
    if not isinstance(result, dict) or not (
        isinstance(result.get("boolean"), bool) or isinstance(result.get("results"), dict)
    ):
        raise ValueError("Expected a SPARQL JSON result.")
    print(json.dumps(result, indent=2))
    return 0


INVENTORIES = frozenset({"open-prs", "labels", "closed-prs", "scan"})
NUMBERED_READS = frozenset({"pr-evidence", "pr-changes", "pr-review", "issue-context", "catalog-context", "path-history"})
PR_NUMBER = re.compile(r"[1-9][0-9]{0,18}", re.ASCII)
SHA = re.compile(r"[a-f0-9]{40}", re.ASCII)
KG_PATH = re.compile(r"knowledge-graphs/[a-z0-9-]+/metadata\.yaml", re.ASCII)
ROOT = "repos/" + BACKEND
MAX_API_BYTES = 4 * 1024 * 1024
MAX_TOTAL_BYTES = 8 * 1024 * 1024
MAX_REQUESTS = 64
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
MAX_CATALOG_RECORDS = 20
MAX_HISTORY_PATHS = 12
BACKEND_ORIGINS = {
    "git@github.com:dbpedia/kg-catalog.git",
    "https://github.com/dbpedia/kg-catalog.git",
    "https://github.com/dbpedia/kg-catalog",
    "ssh://git@github.com/dbpedia/kg-catalog.git",
}


class ReadError(Exception):
    """A fixed read could not be completed."""


def parse_arguments(arguments):
    if arguments[:1] == ["github-read"]:
        if len(arguments) < 3:
            raise ValueError("Choose a GitHub repository alias and a read operation.")
        alias, action, *rest = arguments[1:]
        if action == "preflight" and alias == "backend" and not rest:
            return "preflight", None
        if action in INVENTORIES | NUMBERED_READS:
            if alias == "backend":
                if action in INVENTORIES and not rest:
                    return action, None
                if action in NUMBERED_READS and len(rest) == 1 and PR_NUMBER.fullmatch(rest[0]):
                    return action, int(rest[0])
            raise ValueError("Invalid arguments for a backend triage read.")
        return "legacy-github", github_command(arguments[1:])
    if arguments[:1] == ["sparql-read"]:
        return "legacy-sparql", sparql_request(arguments[1:])
    raise ValueError("Unknown operation.")


def canonical_path(value):
    path = Path(value)
    if not path.is_absolute() or path != path.resolve():
        raise ReadError("Configured checkout must be an absolute canonical path.")
    return path


def load_config():
    directory = CODEX.lstat()
    if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid() or directory.st_mode & 0o022:
        raise ReadError("Untrusted helper configuration directory.")
    descriptor = os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        metadata = os.fstat(source.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_mode & 0o022:
            raise ReadError("Untrusted helper configuration file.")
        data = source.read(16385)
    if len(data) > 16384:
        raise ReadError("Helper configuration is too large.")
    config = json.loads(data)
    if set(config) != {"legacy_checkouts", "triage_checkout", "triage_commit"}:
        raise ReadError("Invalid helper configuration fields.")
    if not isinstance(config["legacy_checkouts"], list) or not SHA.fullmatch(config["triage_commit"]):
        raise ReadError("Invalid helper checkout configuration.")
    roots = tuple(canonical_path(value) for value in config["legacy_checkouts"])
    triage = canonical_path(config["triage_checkout"])
    if any(triage == root or triage in root.parents or root in triage.parents for root in roots):
        raise ReadError("Triage and legacy checkout roots must be disjoint.")
    return roots, triage, config["triage_commit"]


def local_git(directory, *args):
    result = subprocess.run(
        [GIT, "--no-optional-locks", "-c", "core.fsmonitor=", "-c", "core.hooksPath=/dev/null",
         "-c", "core.untrackedCache=false", "-C", str(directory), *args],
        cwd=CODEX, env=GH_ENV, stdin=subprocess.DEVNULL, capture_output=True,
        text=True, timeout=5, check=True,
    )
    return result.stdout.strip()


def authorize(action, directory, config):
    legacy, triage, commit = config
    if action.startswith("legacy-"):
        if any(root == directory or root in directory.parents for root in legacy):
            return
        raise ReadError("Run this legacy operation from a configured legacy checkout.")
    if directory != triage:
        raise ReadError("Run triage reads from the exact configured triage checkout root.")
    identity = local_git(directory, "rev-parse", "--show-toplevel", "HEAD", "--symbolic-full-name", "HEAD")
    if identity.splitlines() != [str(triage), commit, "HEAD"]:
        raise ReadError("The triage checkout must be detached at its approved revision.")
    origin = local_git(directory, "config", "--local", "--no-includes", "--get-all", "remote.origin.url")
    if origin not in BACKEND_ORIGINS:
        raise ReadError("The triage checkout does not have the expected backend origin.")
    verify_policy(directory, commit)



POLICY_PATHS = (
    "AGENTS.md", ".agents/skills/contribution-manager", "scripts/dbpedia_catalog_read.py",
    "docs/operations.md", "docs/contribution-github-reads.md", "docs/contribution-pr-labels.md",
    "docs/examples/contribution-triage.rules",
)


def verify_policy(directory, commit):
    # These alternate discovery/configuration sources are never operational policy.
    for name in ("AGENTS.override.md", ".codex", ".agents/AGENTS.md", ".agents/AGENTS.override.md"):
        path = directory / name
        if path.exists() or path.is_symlink():
            raise ReadError("Unexpected checkout instruction or Codex configuration source.")
    if (directory / ".agents").is_symlink() or (directory / ".agents/skills").is_symlink():
        raise ReadError("Symlink in Skill discovery path.")
    skills = directory / ".agents/skills"
    if skills.is_dir() and any(path.name != "contribution-manager" for path in skills.iterdir()):
        raise ReadError("Unexpected checkout Skill source.")
    entries = local_git(directory, "ls-tree", "-r", commit, "--", *POLICY_PATHS).splitlines()
    names = [entry.split("\t", 1)[1] for entry in entries]
    if any(not any(name == expected or name.startswith(expected + "/") for name in names)
           for expected in POLICY_PATHS):
        raise ReadError("Pinned policy files unavailable.")
    for entry in entries:
        meta, name = entry.split("\t", 1)
        mode, kind, sha = meta.split()
        path = directory / name
        for parent in (path, *path.parents):
            if parent == directory.parent:
                break
            if parent.is_symlink():
                raise ReadError("Symlink in trusted policy path.")
        if mode not in {"100644", "100755"} or kind != "blob" or not path.is_file():
            raise ReadError("Missing or invalid trusted policy file.")
        data = path.read_bytes()
        actual = hashlib.sha1(("blob {}\0".format(len(data))).encode() + data).hexdigest()
        if actual != sha:
            raise ReadError("Trusted policy differs from pinned revision.")
    if "scripts/dbpedia_catalog_read.py" in POLICY_PATHS:
        installed = Path(__file__)
        if installed.is_symlink() or installed.read_bytes() != (directory / "scripts/dbpedia_catalog_read.py").read_bytes():
            raise ReadError("Executing helper differs from the pinned source.")
    # Detect added policy/instruction files as well as edited tracked files.
    if local_git(directory, "status", "--porcelain", "--untracked-files=all", "--ignored", "--", *POLICY_PATHS):
        raise ReadError("Dirty trusted policy files.")

def bounded_stdout(command, deadline, limit=None):
    limit = min(MAX_API_BYTES, limit if limit is not None else MAX_API_BYTES)
    if limit <= 0 or time.monotonic() >= deadline:
        raise ReadError("Response budget exhausted.")
    # Read only stdout. The subprocess can emit a credential-bearing URL in diagnostics.
    with subprocess.Popen(command, cwd=CODEX, env=GH_ENV, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
        data = bytearray()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(child.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise ReadError("GitHub read timed out.")
                    chunk = os.read(child.stdout.fileno(), min(65536, limit + 1 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data) > limit:
                        raise ReadError("GitHub response exceeded the evidence size limit.")
            if child.wait(timeout=max(0, deadline - time.monotonic())) != 0:
                raise ReadError("GitHub request failed, possibly during pagination.")
            return bytes(data)
        finally:
            if child.poll() is None:
                child.kill()


class GitHub:
    def __init__(self):
        self.deadline = time.monotonic() + 90
        self.bytes = 0
        self.requests = 0
        self.token = None
        self.repository_id = None

    def request(self, endpoint, include=False):
        remaining = min(MAX_API_BYTES, MAX_TOTAL_BYTES - self.bytes)
        if self.requests >= MAX_REQUESTS or remaining <= 0 or time.monotonic() >= self.deadline:
            raise ReadError("Cumulative request, byte or time budget exhausted.")
        self.requests += 1
        if self.token is None:
            self.token = bounded_stdout([GH, "auth", "token", "--hostname", "github.com"], self.deadline, 4096).decode("ascii").strip()
            if not self.token or any(ord(c) <= 32 or ord(c) >= 127 for c in self.token):
                raise ReadError("GitHub authentication unavailable.")
        request = Request("https://api.github.com/" + endpoint, method="GET", headers={
            "Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json",
            "User-Agent": "dbpedia-catalog-read", "X-GitHub-Api-Version": "2022-11-28"})
        # Never follow even a same-host redirect to a different repository.
        opener = build_opener(ProxyHandler({}), RefuseRedirects())
        try:
            with opener.open(request, timeout=min(20, max(.01, self.deadline - time.monotonic()))) as response:
                header = ("HTTP/1.1 {} OK\n".format(response.status) + str(response.headers) + "\n").encode("ascii") if include else b""
                data = bytearray(header)
                self.bytes += len(header)
                if response.status != 200 or len(data) > remaining:
                    raise ReadError("Invalid or oversized GitHub response.")
                while True:
                    if time.monotonic() >= self.deadline:
                        raise ReadError("GitHub read timed out.")
                    chunk = response.read1(min(65536, remaining + 1 - len(data)))
                    if not chunk:
                        if isinstance(response.length, int) and response.length > 0:
                            raise ReadError("Truncated GitHub response.")
                        break
                    data.extend(chunk)
                    self.bytes += len(chunk)
                    if len(data) > remaining:
                        raise ReadError("Cumulative response budget exceeded.")
        except ReadError:
            # A failed response cannot release consumed bytes for follow-up reads.
            self.bytes = MAX_TOTAL_BYTES
            raise
        except URLError as error:
            if not isinstance(error, HTTPError):
                raise ReadError("GitHub connection failed. Hold evidence.") from None
            raise ReadError("GitHub HTTP {}. Redirects refused. Hold evidence and retry after rate-limit reset if applicable.".format(error.code)) from None
        return bytes(data)

    def get_repository_identity(self):
        value = json.loads(self.request(ROOT))
        if value.get("full_name", "").lower() != BACKEND or type(value.get("id")) is not int or value["id"] <= 0:
            raise ReadError("Backend numeric repository identity unavailable.")
        return value["id"]

    def get(self, route, *, pages=False, query=None):
        # Only private call sites construct routes, from fixed paths and validated IDs.
        endpoint = ROOT + "/" + route
        params = dict(query or {})
        if pages:
            params["per_page"] = 100
        if params:
            endpoint += "?" + urlencode(params)
        # Fetch one fixed page at a time to enforce the cumulative request budget.
        if pages:
            all_pages = []
            for page_number in range(1, MAX_REQUESTS + 1):
                page, more = self.page(route, dict(params, page=page_number))
                all_pages.append(page)
                if not more:
                    return all_pages
            raise ReadError("Pagination exceeded the request budget.")
        raw = self.request(endpoint)
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ReadError("GitHub returned an unexpected response type.")
        return data


    def page(self, route, params):
        # Same fixed endpoint construction, with page numbers generated internally.
        endpoint = ROOT + "/" + route + "?" + urlencode(params)
        raw = self.request(endpoint, include=True)
        header, separator, body = raw.replace(b"\r\n", b"\n").partition(b"\n\n")
        if not separator or not re.match(rb"HTTP/[0-9.]+ 200(?: |$)", header.split(b"\n")[0]):
            raise ReadError("Invalid pagination HTTP response.")
        links = [line.partition(b":")[2].strip().decode("ascii") for line in header.split(b"\n")[1:]
                 if line.lower().startswith(b"link:")]
        next_links = []
        for value in links:
            # Split only between link-values. Commas inside quoted attributes stay data.
            for link in re.split(r',(?=\s*<)', value):
                match = re.fullmatch(r'\s*<([^<>]+)>\s*;\s*rel=(?:"([a-z ]+)"|([a-z]+))\s*', link)
                if match is None:
                    raise ReadError("Ambiguous pagination continuation.")
                relations = (match[2] or match[3]).split()
                if any(rel not in {"next", "prev", "first", "last"} for rel in relations):
                    raise ReadError("Unknown pagination relation.")
                if "next" in relations:
                    next_links.append(match[1])
        if len(next_links) > 1:
            raise ReadError("Ambiguous pagination continuation.")
        if next_links:
            target = urlsplit(next_links[0])
            expected = {key: [str(value)] for key, value in dict(params, page=params["page"] + 1).items()}
            paths = {"/" + ROOT + "/" + route}
            if target.path.startswith("/repositories/"):
                if self.repository_id is None:
                    repository = self.get_repository_identity()
                    self.repository_id = repository
                paths.add("/repositories/{}/{}".format(self.repository_id, route))
            if (target.scheme != "https" or target.netloc != "api.github.com"
                    or target.path not in paths or target.fragment
                    or parse_qs(target.query, strict_parsing=True) != expected):
                raise ReadError("Unexpected pagination continuation.")
        data = json.loads(body)
        if not isinstance(data, list) or len(data) > 100:
            raise ReadError("Invalid page response.")
        return data, bool(next_links)


def pick(record, *keys):
    return {key: record[key] for key in keys if key in record}


def required(record, keys):
    if not isinstance(record, dict) or any(key not in record for key in keys):
        raise ReadError("Required evidence fields are missing. Hold dependent decisions.")


def account_summary(account):
    if account is None:
        return None
    required(account, ("id", "login", "type"))
    if type(account["id"]) is not int or not isinstance(account["login"], str) or account["type"] not in {"User", "Bot", "Organization"}:
        raise ReadError("Contributor identity is incomplete. Hold classification.")
    return pick(account, "id", "login", "type")


def repo_summary(repo):
    if repo is None:
        return None
    required(repo, ("id", "full_name", "fork", "owner"))
    if type(repo["id"]) is not int or repo["id"] <= 0 or type(repo["fork"]) is not bool or not isinstance(repo["full_name"], str):
        raise ReadError("Incomplete repository provenance.")
    return {**pick(repo, "id", "full_name", "fork"), "owner": account_summary(repo["owner"])}


def branch_summary(branch):
    if not isinstance(branch["ref"], str) or not SHA.fullmatch(branch["sha"]):
        raise ReadError("GitHub returned invalid branch evidence.")
    return {**pick(branch, "ref", "sha"), "repo": repo_summary(branch["repo"])}


def unique(items, key):
    identifiers = [item[key] for item in items]
    if None in identifiers or len(set(identifiers)) != len(identifiers):
        raise ReadError("GitHub returned missing or duplicate evidence identities.")
    return items


def flatten(pages, key):
    return unique([item for page in pages for item in page], key)


def label_summary(label):
    summary = pick(label, "name", "node_id", "description", "color", "archived_at")
    if any(not isinstance(summary.get(key), str) or not summary[key] for key in ("name", "node_id")):
        raise ReadError("GitHub returned invalid label evidence.")
    return summary


def pr_summary(pr, expected_state=None):
    if not isinstance(pr["number"], int) or isinstance(pr["number"], bool) or not PR_NUMBER.fullmatch(str(pr["number"])):
        raise ReadError("GitHub returned an invalid pull request number.")
    if pr["base"]["repo"]["full_name"].lower() != BACKEND or (expected_state and pr["state"] != expected_state):
        raise ReadError("GitHub returned a pull request outside the requested inventory.")
    if type(pr["draft"]) is not bool or not isinstance(pr["title"], str) or (
        pr["body"] is not None and not isinstance(pr["body"], str)
    ):
        raise ReadError("GitHub returned invalid proposal evidence.")
    provenance = {}
    classification_gaps = []
    try:
        required(pr, ("author_association", "user"))
        if (pr["author_association"] not in ASSOCIATIONS or pr["user"] is None or pr["head"]["repo"] is None):
            raise ReadError("Contributor provenance unavailable.")
        if pr["head"]["repo"].get("owner") is None:
            raise ReadError("Fork owner unavailable.")
        provenance = {"user": account_summary(pr["user"]), "head": branch_summary(pr["head"])}
    except (ReadError, KeyError, TypeError):
        classification_gaps.append("Contributor provenance incomplete. Hold classification and dependent decisions.")
        provenance = {"user": None, "head": {"ref": pr["head"]["ref"], "sha": pr["head"]["sha"], "repo": None}}
    if not isinstance(provenance["head"]["sha"], str) or not SHA.fullmatch(provenance["head"]["sha"]):
        raise ReadError("Invalid head revision.")
    content = json.dumps([pr["title"], pr["body"] or ""], ensure_ascii=False).encode("utf-8")
    return {
        **pick(pr, "number", "state", "draft", "title", "author_association", "merged_at"),
        "description_digest": hashlib.sha256(content).hexdigest(),
        "base": branch_summary(pr["base"]),
        **provenance,
        "classification_gaps": classification_gaps,
        "labels": [label_summary(label) for label in pr["labels"]],
    }


def inventory_once(api, action):
    if action == "labels":
        labels = [label_summary(label) for label in flatten(api.get("labels", pages=True), "node_id")]
        return unique(labels, "name")
    state = "open" if action == "open-prs" else "closed"
    pages = api.get("pulls", pages=True, query={"state": state, "sort": "created", "direction": "asc"})
    # Preserve page boundaries for completeness verification. Avoid transporting
    # every PR body when only a digest is needed to compare checkpoint state.
    flatten(pages, "number")
    projections = [[pr_summary(pr, state) for pr in page] for page in pages]
    if state == "closed":
        return [[pick(pr, "number", "title", "state", "base", "merged_at") for pr in page]
                for page in projections]
    return projections



def inventory(api, action):
    first = inventory_once(api, action)
    second = inventory_once(api, action)
    if first != second:
        raise ReadError("Unstable inventory. Retry the scan with fresh captures.")
    return second

def pr_details(api, number):
    raw = api.get("pulls/{}".format(number))
    required(raw, ("body", "merged", "merged_at", "closed_at", "changed_files", "comments", "review_comments",
                   "node_id", "updated_at", "merge_commit_sha", "requested_reviewers", "requested_teams"))
    summary = pr_summary(raw)
    if summary["number"] != number:
        raise ReadError("GitHub returned a different pull request.")
    for key in ("changed_files", "comments", "review_comments"):
        if type(raw[key]) is not int or raw[key] < 0:
            raise ReadError("GitHub returned an invalid pull request count.")
    return {
        **summary,
        **pick(raw, "body", "merged", "merged_at", "closed_at", "changed_files", "comments", "review_comments",
               "node_id", "updated_at", "merge_commit_sha"),
        "requested_reviewers": [account_summary(user) for user in raw["requested_reviewers"]],
        "requested_teams": [pick(team, "id", "slug", "name") for team in raw["requested_teams"]],
    }


HUNK = re.compile(r"@@ -[0-9]+(?:,([0-9]+))? \+[0-9]+(?:,([0-9]+))? @@(?: .*)?")


def complete_patch(file):
    patch = file.get("patch")
    if not isinstance(patch, str) or not patch.startswith("@@ "):
        return False
    old = new = added = deleted = 0
    for line in (patch[:-1] if patch.endswith("\n") else patch).split("\n"):
        if line.startswith("@@"):
            hunk = HUNK.fullmatch(line)
            if hunk is None or old != 0 or new != 0:
                return False
            old, new = (int(count) if count is not None else 1 for count in hunk.groups())
        elif line.startswith("+"):
            added += 1
            new -= 1
        elif line.startswith("-"):
            deleted += 1
            old -= 1
        elif line.startswith(" "):
            old -= 1
            new -= 1
        elif line != r"\ No newline at end of file":
            return False
        if old < 0 or new < 0:
            return False
    return old == new == 0 and added == file["additions"] and deleted == file["deletions"]


def changed_files(api, number, expected, patches=True):
    pages = api.get("pulls/{}/files".format(number), pages=True)
    records = flatten(pages, "filename")
    gaps = []
    if len(records) != expected or not records:
        gaps.append({"area": "files", "expected": expected, "returned": len(records)})
    for index, file in enumerate(records):
        if (patches and not complete_patch(file)) or (file["status"] == "renamed" and not file.get("previous_filename")):
            gaps.append({"area": "patch", "index": index})
    fields = ("filename", "previous_filename", "status", "sha", "additions", "deletions") + (("patch",) if patches else ())
    return [pick(file, *fields) for file in records], gaps


ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER", "NONE", "MANNEQUIN"}


def comment_summary(record, review=False, inline=False):
    required(record, ("id", "user", "body", "author_association"))
    if record["author_association"] not in ASSOCIATIONS:
        raise ReadError("Unknown discussion association. Hold maintainer decisions.")
    if inline:
        required(record, ("commit_id", "original_commit_id", "pull_request_review_id", "path", "created_at", "updated_at"))
        if (not all(isinstance(record[key], str) and SHA.fullmatch(record[key]) for key in ("commit_id", "original_commit_id"))
                or type(record["pull_request_review_id"]) is not int or not isinstance(record["path"], str)
                or not all(isinstance(record[key], str) and record[key] for key in ("created_at", "updated_at"))):
            raise ReadError("Inline comment provenance incomplete.")
    if record["body"] is not None and not isinstance(record["body"], str):
        raise ReadError("Invalid discussion body.")
    if review:
        required(record, ("state", "commit_id", "submitted_at"))
        if record["state"] not in {"APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED", "PENDING"}:
            raise ReadError("Unknown review state. Hold review decisions.")
        if record["state"] != "PENDING" and (not isinstance(record["commit_id"], str) or not SHA.fullmatch(record["commit_id"]) or record["submitted_at"] is None):
            raise ReadError("Review revision or submission time is missing.")
    return {
        **pick(record, "id", "body", "state", "author_association", "commit_id", "original_commit_id",
               "in_reply_to_id", "pull_request_review_id", "path", "line", "created_at", "updated_at", "submitted_at"),
        "user": account_summary(record["user"]),
        "app": pick(record["performed_via_github_app"], "id", "slug")
        if record.get("performed_via_github_app") else None,
    }


def issue_details(api, number):
    value = api.get("issues/{}".format(number))
    required(value, ("number", "repository_url", "body", "title", "state", "comments",
                     "author_association", "updated_at", "user"))
    if value["number"] != number or value["repository_url"] != "https://api.github.com/" + ROOT:
        raise ReadError("GitHub returned a different backend issue.")
    return {**pick(value, "number", "title", "body", "state", "comments", "author_association", "updated_at",
                   "pull_request", "performed_via_github_app"),
            "user": account_summary(value["user"])}



DECISION_EVENTS = {"review_requested", "review_request_removed", "review_dismissed", "labeled", "unlabeled"}


def timeline_event(event):
    required(event, ("event", "created_at"))
    if event["event"] not in DECISION_EVENTS:
        required(event, ("actor",))
    if event["event"] in {"labeled", "unlabeled"}:
        required(event, ("label",))
        required(event["label"], ("name",))
    if event["event"] == "review_dismissed":
        required(event, ("dismissed_review",))
        required(event["dismissed_review"], ("review_id", "state", "dismissal_message"))
        if event["dismissed_review"]["state"] not in {"approved", "changes_requested", "commented"}:
            raise ReadError("Unknown dismissed review decision.")
    if event["event"] in {"review_requested", "review_request_removed"}:
        if not event.get("requested_reviewer") and not event.get("requested_team"):
            raise ReadError("Reviewer request target is missing.")
    result = {**pick(event, "id", "event", "created_at", "commit_id"), "actor": account_summary(event.get("actor"))}
    for key in ("label", "requested_reviewer", "requested_team", "dismissed_review"):
        if key in event:
            if key == "label":
                result[key] = pick(event[key], "name")
            elif key == "dismissed_review":
                result[key] = pick(event[key], "review_id", "dismissal_message", "state")
            else:
                result[key] = pick(event[key], "id", "login", "type", "slug") if event[key] else None
    if event["event"] == "cross-referenced":
        issue = ((event.get("source") or {}).get("issue") or {})
        repository_url = issue.get("repository_url")
        repository = None
        if isinstance(repository_url, str):
            repository = re.fullmatch(r"https://api\.github\.com/repos/([\w.-]+/[\w.-]+)", repository_url, re.ASCII)
        if repository and repository[1].lower() == BACKEND:
            result["source"] = {"repository": BACKEND, "number": issue.get("number")}
        elif repository:
            result["source"] = {"repository": "external", "number": None}
        else:
            result["source"] = {"repository": None, "number": None}
    return result

def discussion(api, number, issue_comments, review_comments=None):
    pulls = "pulls/{}".format(number)
    issues = "issues/{}".format(number)
    comments = flatten(api.get(issues + "/comments", pages=True), "id")
    timeline = api.get(issues + "/timeline", pages=True)
    events = []
    for page in timeline:
        for event in page:
            # These bodies have dedicated endpoints. Keep decision and relationship events intact.
            if event["event"] not in {"committed", "commented", "reviewed"}:
                events.append(timeline_event(event))
    result = {"comments": [comment_summary(comment) for comment in comments], "timeline": events}
    gaps = []
    if any(event["event"] == "cross-referenced" and event["source"]["repository"] is None for event in events):
        gaps.append({"area": "relationships", "reason": "Cross-reference repository unavailable. Hold dependent decisions."})
    if any(event["event"] in DECISION_EVENTS and event["actor"] is None for event in events):
        gaps.append({"area": "maintainer-evidence", "reason": "Timeline decision actor unavailable. Hold dependent decisions."})
    if any(comment["user"] is None for comment in comments):
        gaps.append({"area": "maintainer-evidence", "reason": "Discussion author unavailable. Hold dependent decisions."})
    if len(comments) != issue_comments:
        gaps.append({"area": "issue-comments", "expected": issue_comments, "returned": len(comments)})
    if review_comments is not None:
        inline = flatten(api.get(pulls + "/comments", pages=True), "id")
        reviews = flatten(api.get(pulls + "/reviews", pages=True), "id")
        result["review_comments"] = [comment_summary(comment, inline=True) for comment in inline]
        result["reviews"] = [comment_summary(review, review=True) for review in reviews]
        if any(record["user"] is None for record in inline + reviews):
            gaps.append({"area": "maintainer-evidence", "reason": "Review author unavailable. Hold dependent decisions."})
        reviewed = [event for page in timeline for event in page if event["event"] == "reviewed"]
        by_id = {review["id"]: review for review in reviews}
        dismissals = [event["dismissed_review"] for event in events if event["event"] == "review_dismissed"]
        for dismissal in dismissals:
            target = next((review for review in reviews if str(review["id"]) == str(dismissal["review_id"])), None)
            if target is None or target["state"] != "DISMISSED":
                gaps.append({"area": "reviews", "reason": "Dismissal target missing or inconsistent"})
        for event in reviewed:
            required(event, ("id", "state", "commit_id", "user", "body", "submitted_at", "author_association"))
            target = by_id.get(event["id"])
            if target is None:
                gaps.append({"area": "reviews", "reason": "Timeline review missing from reviews endpoint"})
                continue
            state = event["state"].upper()
            transition = target["state"] == "DISMISSED" and any(
                str(item["review_id"]) == str(target["id"]) and item["state"].upper() == state
                for item in dismissals)
            if (any(event[key] != target[key] for key in ("commit_id", "body", "submitted_at", "author_association"))
                    or account_summary(event["user"]) != account_summary(target["user"])
                    or (state != target["state"] and not transition)):
                gaps.append({"area": "reviews", "reason": "Contradictory timeline review. Hold maintainer decisions."})
        if any(comment["pull_request_review_id"] not in by_id for comment in inline):
            gaps.append({"area": "review-comments", "reason": "Inline comment review missing"})
        if len(inline) != review_comments:
            gaps.append({"area": "review-comments", "expected": review_comments, "returned": len(inline)})
    return result, gaps


def live_main(api):
    ref = api.get("git/ref/heads/main")
    if ref["ref"] != "refs/heads/main" or ref["object"]["type"] != "commit" or not SHA.fullmatch(ref["object"]["sha"]):
        raise ReadError("GitHub returned invalid main-branch evidence.")
    return ref["object"]["sha"]


def catalog_at(api, commit, paths, blobs):
    source = api.get("git/commits/" + commit)
    tree_sha = source["tree"]["sha"]
    if source["sha"] != commit or not SHA.fullmatch(tree_sha):
        raise ReadError("GitHub returned an unexpected backend commit tree.")
    tree = api.get("git/trees/" + tree_sha, query={"recursive": "1"})
    if tree["sha"] != tree_sha or tree["truncated"] is not False:
        raise ReadError("GitHub returned an incomplete backend commit tree.")
    entries = {item["path"]: item for item in unique(tree["tree"], "path") if item["path"] in paths}
    records = {}
    for path in sorted(paths):
        if path not in entries:
            records[path] = {"state": "absent"}
            continue
        entry = entries[path]
        sha = entry["sha"]
        if entry["type"] != "blob" or entry["mode"] not in {"100644", "100755"} or not SHA.fullmatch(sha):
            records[path] = {"state": "unavailable"}
            continue
        if sha not in blobs:
            if entry.get("size", MAX_OUTPUT_BYTES + 1) > 128 * 1024:
                raise ReadError("Catalog blob exceeds its size budget.")
            blob = api.get("git/blobs/" + sha)
            if blob["sha"] != sha or blob["encoding"] != "base64":
                raise ReadError("GitHub returned an unexpected catalog blob.")
            data = base64.b64decode(blob["content"].replace("\n", ""), validate=True)
            git_header = ("blob {}\0".format(len(data))).encode("ascii")
            if len(data) != blob["size"] or hashlib.sha1(git_header + data).hexdigest() != sha:
                raise ReadError("GitHub returned an incomplete catalog blob.")
            blobs[sha] = data.decode("utf-8")
        records[path] = {"state": "present", "sha": sha, "text": blobs[sha]}
    return records


def catalog_context(api, base, files):
    # Derive only canonical catalog paths, including the previous path of a rename.
    paths = {path for file in files for path in (file["filename"], file.get("previous_filename"))
             if isinstance(path, str) and KG_PATH.fullmatch(path)}
    if not paths:
        return {}, []
    if len(paths) > MAX_CATALOG_RECORDS:
        return {"paths": sorted(paths)}, [{"area": "catalog-record", "reason": "path limit exceeded"}]
    tip = live_main(api)
    blobs = {}
    old = catalog_at(api, base, paths, blobs)
    current = old if tip == base else catalog_at(api, tip, paths, blobs)
    if live_main(api) != tip:
        raise ReadError("Backend main changed during catalog comparison.")
    evidence = {"paths": sorted(paths), "catalog": {"base_sha": base, "main_sha": tip, "base": old, "main": current}}
    unavailable = any(record["state"] == "unavailable" for side in (old, current) for record in side.values())
    return evidence, [{"area": "catalog-record"}] if unavailable else []


def safe_repo_path(path):
    if not isinstance(path, str) or not path or len(path.encode("utf-8")) > 1024:
        return False
    return (not any(part in {"", ".", ".."} for part in path.split("/"))
            and not any(ord(character) < 32 or ord(character) == 127 for character in path)
            and "\\" not in path)


def path_history(api, files):
    paths = {path for file in files for path in (file["filename"], file.get("previous_filename"))
             if path is not None}
    if not paths:
        return {}, []
    if len(paths) > MAX_HISTORY_PATHS or not all(safe_repo_path(path) for path in paths):
        return {}, [{"area": "path-history", "reason": "path limit or invalid path"}]
    tip = live_main(api)
    records = {}
    for path in sorted(paths):
        query = {"sha": tip, "path": path}
        items = flatten(api.get("commits", pages=True, query=query), "sha")
        if not all(SHA.fullmatch(item["sha"]) for item in items):
            raise ReadError("GitHub returned invalid path history.")
        entries = []
        for item in items:
            subject = item["commit"]["message"].partition("\n")[0]
            entries.append({"sha": item["sha"], "subject_excerpt": subject[:256],
                            "subject_truncated": len(subject) > 256})
        records[path] = entries
    if live_main(api) != tip:
        raise ReadError("Backend main changed during path-history collection.")
    return {"main_sha": tip, "paths": records}, []


def collect_checked(api, action, number):
    if action == "scan":
        prs = inventory(api, "open-prs")
        labels = inventory(api, "labels")
        return {"data": {"prs": prs, "labels": labels}, "gaps": []}
    if action in INVENTORIES:
        return {"data": inventory(api, action), "gaps": []}
    if action == "issue-context":
        before = issue_details(api, number)
        evidence, gaps = discussion(api, number, before["comments"])
        if issue_details(api, number) != before:
            raise ReadError("The linked issue changed during collection.")
        return {"data": {"issue": before, **evidence}, "gaps": gaps}

    before = pr_details(api, number)
    evidence = {"pr": before}
    gaps = []
    if action != "pr-review":
        files, gaps = changed_files(api, number, before["changed_files"], patches=action not in {"path-history", "catalog-context"})
        evidence["files"] = files
    if action in {"pr-evidence", "pr-review"}:
        review, review_gaps = discussion(api, number, before["comments"], before["review_comments"])
        evidence.update(review)
        gaps.extend(review_gaps)
    if action == "catalog-context" or (action == "pr-evidence" and before["state"] == "open"):
        if action == "catalog-context":
            evidence.pop("files")
        try:
            catalog, catalog_gaps = catalog_context(api, before["base"]["sha"], files)
        except ReadError as error:
            gaps.append({"area": "catalog-record", "reason": str(error)})
        else:
            evidence.update(catalog)
            gaps.extend(catalog_gaps)
    if action == "path-history":
        evidence["files"] = [pick(file, "filename", "previous_filename", "status") for file in files]
        history, history_gaps = path_history(api, files)
        evidence.update(history)
        gaps.extend(history_gaps)
    if pr_details(api, number) != before:
        raise ReadError("The pull request changed during collection.")
    return {"data": evidence, "gaps": gaps}



def collect(api, action, number, capture_id=None):
    started = time.time_ns()
    try:
        result = collect_checked(api, action, number)
    except (ReadError, KeyError, TypeError, AttributeError) as error:
        # Never turn invalid records into an apparent absence of decisions.
        reason = str(error) if isinstance(error, ReadError) else "Required evidence shape is invalid."
        result = {"data": None, "gaps": [{"area": action, "reason": reason}]}
    result.update(capture_id=capture_id or os.urandom(16).hex(), acquired_start=started, acquired_end=time.time_ns())
    if action == "scan":
        result["scan_id"] = result["capture_id"]
    if action in NUMBERED_READS and (result.get("data") or {}).get("pr", {}).get("classification_gaps"):
        result["gaps"].append({"area": "classification", "reason": "Incomplete contributor provenance"})
    return result


def encoded_record(action, number, result):
    record = {"schema": 1, "repository": BACKEND, "operation": action, "number": number, **result}
    body = bytearray()
    encoder = json.JSONEncoder(ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    for part in encoder.iterencode(record):
        encoded = part.encode("ascii")
        if len(body) + len(encoded) > MAX_OUTPUT_BYTES:
            raise ReadError("Result exceeded the output size limit. Evidence is incomplete.")
        body.extend(encoded)
    # Framing lets the sandboxed consumer detect clipping before using the payload.
    return "dbpedia-catalog-read-v1 {} {}\n{}\n".format(
        len(body), hashlib.sha256(body).hexdigest(), body.decode("ascii")
    )



CAPTURE_DIRECTORY = "dbpedia-catalog-captures"
CAPTURE_ENTRY = re.compile(r"[a-f0-9]{32}\.(?:pending|frame)")
CAPTURE_LIMIT = 128
CAPTURE_TTL = 15 * 60


@contextmanager
def capture_directory():
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(CODEX, flags)
    try:
        info = os.fstat(parent)
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ReadError("Untrusted capture directory parent.")
        try:
            os.mkdir(CAPTURE_DIRECTORY, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
        directory = os.open(CAPTURE_DIRECTORY, flags, dir_fd=parent)
    finally:
        os.close(parent)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ReadError("Capture directory must be private and operator-owned.")
        yield directory
    finally:
        os.close(directory)


def capture_read(action, number):
    capture_id = os.urandom(16).hex()
    pending = capture_id + ".pending"
    with capture_directory() as directory:
        # Reservations count against retention even while collection runs.
        fcntl.flock(directory, fcntl.LOCK_EX)
        try:
            count = 0
            cutoff = time.time() - CAPTURE_TTL
            with os.scandir(directory) as entries:
                for entry in entries:
                    if not CAPTURE_ENTRY.fullmatch(entry.name):
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_mtime < cutoff:
                        os.unlink(entry.name, dir_fd=directory)
                    else:
                        count += 1
            if count >= CAPTURE_LIMIT:
                raise ReadError("Capture directory is full. Wait for older captures to expire.")
            try:
                os.stat(capture_id + ".frame", dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise ReadError("Capture identifier already exists.")
            descriptor = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                 0o600, dir_fd=directory)
        finally:
            fcntl.flock(directory, fcntl.LOCK_UN)
        try:
            with os.fdopen(descriptor, "wb") as target:
                print(json.dumps({"capture_id": capture_id}), flush=True)
                frame = encoded_record(action, number, collect(GitHub(), action, number, capture_id))
                target.write(frame.encode("ascii"))
            fcntl.flock(directory, fcntl.LOCK_EX)
            # Publish the completed file atomically without replacing an existing entry.
            os.link(pending, capture_id + ".frame", src_dir_fd=directory, dst_dir_fd=directory,
                    follow_symlinks=False)
        finally:
            fcntl.flock(directory, fcntl.LOCK_EX)
            try:
                os.unlink(pending, dir_fd=directory)
            except FileNotFoundError:
                pass
            finally:
                fcntl.flock(directory, fcntl.LOCK_UN)


def main(arguments):
    try:
        action, operand = parse_arguments(arguments)
    except ValueError as error:
        print("{}\n{}".format(error, USAGE), file=sys.stderr)
        return 2
    try:
        authorize(action, Path.cwd().resolve(), load_config())
        if action == "legacy-github":
            return subprocess.run(
                operand, cwd=CODEX, env=GH_ENV, stdin=subprocess.DEVNULL, timeout=45,
            ).returncode
        if action == "legacy-sparql":
            return run_query(operand)
        if action == "preflight":
            print("Trusted checkout policy verified. Start a fresh Codex session here.")
            return 0
        capture_read(action, operand)
        return 0
    except ReadError as error:
        print(str(error), file=sys.stderr)
    except HTTPError as error:
        print("SPARQL request failed with HTTP {}.".format(error.code), file=sys.stderr)
    except URLError:
        print("SPARQL connection failed.", file=sys.stderr)
    except (TimeoutError, subprocess.TimeoutExpired):
        print("Read request timed out.", file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        print("Read failed or returned invalid configuration or evidence.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
