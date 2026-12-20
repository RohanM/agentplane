#!/usr/bin/env python3
"""trellis renderer: profile YAML -> agent config (ZeroClaw or pi) and gateway key lists.

Called by trellis as `python3 -I -S /opt/trellis/bin/render.py <command> ...` (or `--server`, a
persistent NUL-framed loop for one trellis invocation). It writes to stdout and never touches Docker. Every value it substitutes is checked against a strict pattern first, so the
templates need no quoting or escaping.

  profile        <profile.yaml>                        shell assignments for trellis (NETWORK=... etc.)
  agent-config   <template> <profile.yaml> <name> <token-file> <telegram-id>   (kind: zeroclaw)
  pi-models      <profile.yaml> <token-file>          pi's models.json                (kind: pi)
  pi-mcp         <profile.yaml> <token-file>          pi's mcp.json: the broker's tools, with a grant (kind: pi)
  gateway        <template> <agents-dir> <profiles-dir> <notify-key-file> <telegram-id> <claude-token: yes|no>
                 <net-mcp-subnet> <github-repos>
  notify-body    <telegram-id>                         Telegram sendMessage JSON for trellis notify (text on stdin)
  ps             <agents> <stats> <budgets> <profiles-dir> <since> <gateway-started>   (gateway log on stdin)
  status-json    <profiles-dir> <killed-since|->       trellis status --json (states on stdin; ADR 0028)
  dominates      <profile.yaml> <other-profile.yaml>   exit 0 if the first holds at least the second's power (ADR 0032)
  github-request <github-repos>                        the body of trellis github-token's request to GitHub
  github-creds                                         GitHub's answer (stdin) -> the token and git's Basic value
  github-grants  <profile.yaml> <github-repos>         exit 0 if GITHUB_REPOS maps every repo the profile's git grant names
"""
import json
import os
import re
import sys
from pathlib import Path

_YAML = None


def yaml_module():
    """PyYAML, imported on first use. trellis runs render.py with python3 -I -S (no site startup); the
    dist-packages path is added here when yaml isn't already on sys.path (Debian/Ubuntu apt python3-yaml)."""
    global _YAML
    if _YAML is None:
        try:
            import yaml
        except ModuleNotFoundError:
            v = f"{sys.version_info[0]}.{sys.version_info[1]}"
            for d in (f"/usr/local/lib/python{v}/dist-packages", "/usr/lib/python3/dist-packages",
                      f"/usr/lib/python{v}/dist-packages"):
                if os.path.isdir(d) and d not in sys.path:
                    sys.path.append(d)
            import yaml
        _YAML = yaml
    return _YAML

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
# An agent name, or a prefix of names ending in * (grants.control, ADR 0032).
PATTERN_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}\*?$")
# grants.git levels, each holding the ones before it (ADR 0032).
GIT_LEVELS = ("read", "push", "merge")
TOKEN_RE = re.compile(r"^[0-9a-f]{64}$")
MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,63}$")
MEMORY_RE = re.compile(r"^[1-9][0-9]{0,4}[mg]$")
TELEGRAM_ID_RE = re.compile(r"^[1-9][0-9]{4,19}$")
# Agent Skills names (ADR 0033): lowercase letters and digits, single hyphens inside; at most 64 (checked apart).
SKILL_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
PRICE_RE = re.compile(r"^(0|[1-9][0-9]{0,3})(\.[0-9]{1,6})?$")
# Model prices (ADR 0015), next to the gateway template: /opt/trellis/gateway/model-catalog.json.
CATALOG = Path(__file__).resolve().parent.parent / "gateway" / "model-catalog.json"
# The pi skill library (ADR 0033), baked into the pi image: a skill is a directory with a SKILL.md.
SKILLS = Path(__file__).resolve().parent.parent / "images" / "pi" / "skills"
# The gateway's OpenCode Go route is provider: openAI, which the cost catalog knows as `openai`.
GO_PROVIDER = "openai"
RATE_FIELDS = ("input", "cacheRead", "output")
# Optional rate fields (review F13): agentgateway's catalog also prices cache writes (`cacheWrite`, USD per
# 1M tokens, a field of the v1.8.1 rates struct), which Claude bills. Anything else (cacheWriteDetails,
# audio rates, tiers) is still refused: --validate-only accepts unknown rate fields (ADR 0015), so a typo
# here would silently price nothing.
OPTIONAL_RATE_FIELDS = ("cacheWrite",)
# MCP tool rules on the gateway (ADR 0024). agentgateway allows everything when there are no rules, and
# denies when there are allow rules and none matches (v1.8.1: RuleSets::validate in
# crates/agentgateway/src/http/authorization.rs; McpAuthorizationSet::validate in src/mcp/rbac.rs). So the
# list always holds this never-matching allow rule: no rules from profiles means deny-all, never allow-all.
MCP_DENY_ALL = ["false"]
# The broker (ADR 0032): every agent may list and call its tools; trellis decides what each call may do. It
# listens on the host's address on the tr-mcp bridge (bin/broker.py listen_addr), port BROKER_PORT, which
# host/firewall/web-firewall.sh opens to that bridge alone.
BROKER_RULE = 'mcp.tool.target == "broker"'
BROKER_PORT = 3100
# pi's MCP client (pi 1.10.0, docs/mcp.md in its npm package): a pi agent whose grants the broker serves gets
# the broker's tools as direct tools (mcp__trellis__spawn, ...), through the gateway's MCP listener, its
# gateway token as the bearer key. timeout: pi's default is 60 s per request; an --as spawn may wait 5 minutes
# for the spawn lock and then build, so it matches the gateway's requestTimeout for the broker (900 s).
PI_MCP_SERVER = {"url": "http://gateway:3000/mcp", "exposure": "direct", "timeout": 900}
# trellis notify (ADR 0029): the gateway's notify route accepts exactly {"chat_id": <the site's ID>, "text":
# <1..4096 characters>}. trellis sends at most NOTIFY_MAX_BYTES of UTF-8, control characters removed.
NOTIFY_MAX_BYTES = 2000
# The ID is compared as a number in the gateway's CEL rule: keep it inside a double's exact integers.
NOTIFY_ID_MAX = 2 ** 53
# ADR 0034: the gateway sets Authorization on the claude-* route from the operator's Claude token, which
# trellis mounts at this path when the token file exists. render.py never reads the token.
CLAUDE_AUTH = {"key": {"value": {"file": "/run/secrets/claude_oauth_token"},
                       "location": {"header": {"name": "authorization", "prefix": "Bearer "}}}}
# ADR 0032 step 4: the gateway's GitHub listener (:4200). GITHUB_REPOS in the site config maps the short names
# grants.git uses to GitHub's owner/repo, space-separated: "trellis=RohanM/trellis". GitHub's own name rules.
GITHUB_OWNER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")
GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
# What each git level allows on a repo, on top of the levels before it (GIT_LEVELS): (method, path, query).
# {repo} is the repo's owner/repo, matched case-insensitively (as GitHub does); paths are regexes over the
# path alone (request.path has no query), and the query is checked (the whole query) only where git names
# its service there.
# git smart HTTP is /<owner>/<repo>[.git]/...; REST is under /api/v3/ (gh's GitHub Enterprise layout), with
# GET open to the repo's read API only through characters that need no escaping (no %, so no encoded
# slashes or dots), and no dot segments anywhere (GITHUB_RULE). GraphQL (/api/graphql) is never allowed: its
# operation is in the body (the plan's stage 3).
GITHUB_ACCESS = {
    "read": (("GET", "/{repo}([.]git)?/info/refs", "service=git-upload-pack"),
             ("POST", "/{repo}([.]git)?/git-upload-pack", None),
             ("GET", "/api/v3/repos/{repo}(/[-A-Za-z0-9_.~:@+,=/]*)?", None),
             ("GET", "/api/v3/(user|rate_limit|meta)", None)),
    "push": (("GET", "/{repo}([.]git)?/info/refs", "service=git-receive-pack"),
             ("POST", "/{repo}([.]git)?/git-receive-pack", None),
             ("POST", "/api/v3/repos/{repo}/pulls", None),
             ("PATCH", "/api/v3/repos/{repo}/pulls/[0-9]+", None),
             ("POST", "/api/v3/repos/{repo}/(issues|pulls)/[0-9]+/comments", None),
             ("PATCH", "/api/v3/repos/{repo}/(issues|pulls)/comments/[0-9]+", None)),
    "merge": (("PUT", "/api/v3/repos/{repo}/pulls/[0-9]+/merge", None),),
}
# One rule per agent and repo: its key, no dot segment (/. or /.. ending a segment: GitHub could resolve them
# into another repo's path), and one of the requests its level allows.
GITHUB_RULE = 'apiKey.user == "{name}" && !request.path.matches("/[.][.]?(/|$)") && ({alts})'
# The installation token trellis github-token asks for: the App's permissions (ADR 0032), for the mapped
# repos only, even if the App was given more.
GITHUB_PERMISSIONS = {"contents": "write", "pull_requests": "write", "metadata": "read"}
# Since late 2026 GitHub sends longer tokens (390 characters seen) with "-" and "."; none of these characters
# need quoting in a header or in git's Basic credential.
GITHUB_TOKEN_RE = re.compile(r"^ghs_[A-Za-z0-9_.-]{20,1000}$")


class RenderError(Exception):
    """A refusal: the input (a profile, the catalog, a template, a token, stdin) isn't usable. Raised by any
    command; __main__ prints it as `render: <message>` and exits 1. Callers that can carry on catch it."""


def check(pattern, value, what):
    if not isinstance(value, str) or not pattern.match(value):
        raise RenderError(f"invalid {what}: {value!r}")
    return value


class _UnsupportedYaml(Exception):
    """The simple profile YAML parser met syntax it doesn't handle; load_profile falls back to PyYAML."""


_YAML_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
_YAML_INT_RE = re.compile(r"^-?(?:0|[1-9][0-9]*)$")
_YAML_FLOAT_RE = re.compile(r"^-?(?:0|[1-9][0-9]*)\.[0-9]+$")
_YAML_TRUE = {"true", "True", "TRUE", "yes", "Yes", "YES", "on", "On", "ON"}
_YAML_FALSE = {"false", "False", "FALSE", "no", "No", "NO", "off", "Off", "OFF"}


def _yaml_strip_comment(line):
    quote = None
    i = 0
    while i < len(line):
        c = line[i]
        if quote:
            if c == quote:
                if quote == "'" and i + 1 < len(line) and line[i + 1] == "'":
                    i += 2
                    continue
                quote = None
            elif c == "\\" and quote == '"':
                i += 1
        elif c in "'\"" and (i == 0 or line[i - 1] in " \t:[{,"):
            quote = c
        elif c == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i].rstrip()
        i += 1
    return line.rstrip()


def _yaml_scalar(text):
    if text == "" or text in ("~", "null", "Null", "NULL"):
        return None
    if text[0] in "'\"[!&*|>@`%":
        raise _UnsupportedYaml(text)
    if text in _YAML_TRUE:
        return True
    if text in _YAML_FALSE:
        return False
    if _YAML_INT_RE.match(text):
        return int(text)
    if _YAML_FLOAT_RE.match(text):
        return float(text)
    if (re.match(r"^[-+]?[0-9][0-9_]*(\.[0-9_]*)?([eE][-+]?[0-9]+)?$", text)
            or re.match(r"^[-+]?0[bxo]", text) or re.match(r"^[-+]?\.(?:inf|nan)$", text)):
        raise _UnsupportedYaml(text)   # other numeric forms: let PyYAML resolve them
    if any(c in text for c in "\t\r\n{}[]"):
        raise _UnsupportedYaml(text)
    if ": " in text or text.endswith(":"):
        raise _UnsupportedYaml(text)
    return text


def _yaml_flow_parts(text):
    parts, buf, depth = [], [], 0
    for c in text:
        if c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
            if depth < 0:
                raise _UnsupportedYaml(text)
        if c == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(c)
    if depth != 0:
        raise _UnsupportedYaml(text)
    tail = "".join(buf).strip()
    if tail or parts:
        parts.append(tail)
    return parts


def _yaml_value(text):
    text = text.strip()
    if not text:
        return None
    if text.startswith("["):
        if not text.endswith("]"):
            raise _UnsupportedYaml(text)
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_yaml_value(part) for part in _yaml_flow_parts(inner)]
    if text.startswith("{"):
        if not text.endswith("}"):
            raise _UnsupportedYaml(text)
        inner = text[1:-1].strip()
        if not inner:
            return {}
        out = {}
        for part in _yaml_flow_parts(inner):
            key, sep, val = part.partition(":")
            if not sep or not _YAML_KEY_RE.match(key.strip()):
                raise _UnsupportedYaml(part)
            out[key.strip()] = _yaml_value(val)
        return out
    return _yaml_scalar(text)


def _fast_yaml_load(text):
    """Parse the profile YAML subset (plain scalars, quoted-free mappings/sequences, flow lists/maps and
    comments) without importing PyYAML. Anything else raises _UnsupportedYaml for the caller to retry with
    PyYAML, so the semantics stay PyYAML's for every accepted profile."""
    lines = []
    for raw in text.splitlines():
        if "\t" in raw[:len(raw) - len(raw.lstrip())]:
            raise _UnsupportedYaml("tab indentation")
        line = _yaml_strip_comment(raw)
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        lines.append((indent, line[indent:]))
    if not lines:
        return None
    pos = 0

    def parse_node(indent):
        nonlocal pos
        if pos >= len(lines) or lines[pos][0] != indent:
            raise _UnsupportedYaml("indentation")
        if lines[pos][1] == "-" or lines[pos][1].startswith("- "):
            return parse_seq(indent)
        return parse_map(indent)

    def parse_seq(indent):
        nonlocal pos
        out = []
        while pos < len(lines) and lines[pos][0] == indent and (
                lines[pos][1] == "-" or lines[pos][1].startswith("- ")):
            rest = lines[pos][1][1:].strip()
            pos += 1
            if rest:
                out.append(_yaml_value(rest))
            elif pos < len(lines) and lines[pos][0] > indent:
                out.append(parse_node(lines[pos][0]))
            else:
                out.append(None)
        return out

    def parse_map(indent):
        nonlocal pos
        out = {}
        while pos < len(lines) and lines[pos][0] == indent:
            line = lines[pos][1]
            if line == "-" or line.startswith("- "):
                break
            key, sep, rest = line.partition(":")
            if not sep or not _YAML_KEY_RE.match(key) or (rest and not rest.startswith(" ")):
                raise _UnsupportedYaml(line)
            pos += 1
            rest = rest.strip()
            if rest:
                out[key] = _yaml_value(rest)
            elif pos < len(lines):
                nindent, nline = lines[pos]
                if nindent > indent:
                    out[key] = parse_node(nindent)
                elif nindent == indent and (nline == "-" or nline.startswith("- ")):
                    out[key] = parse_seq(indent)
                else:
                    out[key] = None
            else:
                out[key] = None
        return out

    value = parse_node(lines[0][0])
    if pos != len(lines):
        raise _UnsupportedYaml("trailing lines")
    return value


def load_catalog():
    """The model price catalog: {"providers": {...}}, checked field by field."""
    try:
        c = json.loads(CATALOG.read_text())
    except (OSError, ValueError) as e:
        raise RenderError(f"{CATALOG}: {e}")
    providers = c.get("providers") if isinstance(c, dict) else None
    if not isinstance(providers, dict):
        raise RenderError(f"{CATALOG}: no providers mapping")
    for prov, pv in providers.items():
        check(MODEL_RE, prov, f"{CATALOG}: provider id")
        models = pv.get("models") if isinstance(pv, dict) and set(pv) == {"models"} else None
        if not isinstance(models, dict):
            raise RenderError(f"{CATALOG}: providers.{prov} must hold only a models mapping")
        for model, mv in models.items():
            check(MODEL_RE, model, f"{CATALOG}: model id under {prov}")
            rates = mv.get("rates") if isinstance(mv, dict) and set(mv) == {"rates"} else None
            if (not isinstance(rates, dict) or not set(RATE_FIELDS) <= set(rates)
                    or not set(rates) <= set(RATE_FIELDS + OPTIONAL_RATE_FIELDS)):
                raise RenderError(f"{CATALOG}: {prov}/{model} must have rates with {', '.join(RATE_FIELDS)}, and "
                                  f"optionally {', '.join(OPTIONAL_RATE_FIELDS)}; nothing else")
            for f in rates:
                check(PRICE_RE, rates[f], f"{CATALOG}: {prov}/{model} rates.{f} (a decimal string)")
    return {"providers": providers}


# Every key a profile may have: a section maps to the set of its own keys, None marks a plain value.
# load_profile refuses any other key at either level, so a typo (`grant:`, `usd_per_dya:`) fails instead of
# passing unread. A ZeroClaw agent's tools and autonomy are set by its template, not by its profile.
PROFILE_KEYS = {
    "kind": None, "network": None, "memory": None, "pids": None, "channel": None, "skills": None, "subagents": None,
    "mcp_tools": None, "models": {"model"}, "budget": {"usd_per_day", "tokens_per_day"},
    "claude_code": {"enabled", "model"},
    "grants": {"spawn", "spawn_max", "control", "git", "notify", "message", "triggers"},
}


def refuse_unknown_keys(p, where):
    levels = [("", p, PROFILE_KEYS)]
    levels += [(f"{k}.", p[k], sub) for k, sub in PROFILE_KEYS.items() if sub and isinstance(p.get(k), dict)]
    unknown = [prefix + str(k) for prefix, keys, allowed in levels for k in keys if k not in allowed]
    if unknown:
        raise RenderError(f"{where}: unknown key{'s' if len(unknown) > 1 else ''} {', '.join(unknown)} "
                          "(render.py's PROFILE_KEYS lists the keys a profile may have)")


def section(p, key, where):
    """A profile section that must be a mapping when present; absent or null is {}."""
    value = p.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise RenderError(f"{where}: {key} must be a mapping, not {type(value).__name__}")
    return value


def name_list(value, pattern, what):
    """A list of distinct strings that match pattern; absent or null is []."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise RenderError(f"{what} must be a list, not {type(value).__name__}")
    for v in value:
        check(pattern, v, f"{what} entry")
    if len(set(value)) != len(value):
        raise RenderError(f"{what} lists a name twice")
    return value


def load_grants(p, where):
    """ADR 0032: what an agent may do outside its sandbox, through trellis --as. Absent: nothing."""
    g = section(p, "grants", where)
    for key, what in (("message", "messages"), ("triggers", "triggers")):
        if key in g:
            raise RenderError(f"{where}: grants.{key} needs trellis's {what}, which aren't built yet (ADR 0032)")
    spawn = name_list(g.get("spawn"), NAME_RE, f"{where}: grants.spawn")
    spawn_max = g.get("spawn_max")
    if spawn and (isinstance(spawn_max, bool) or not isinstance(spawn_max, int) or not 1 <= spawn_max <= 100):
        raise RenderError(f"{where}: grants.spawn needs grants.spawn_max, an integer from 1 to 100")
    if not spawn and spawn_max is not None:
        raise RenderError(f"{where}: grants.spawn_max without grants.spawn")
    git = g.get("git")
    if git is None:
        git = {}
    if not isinstance(git, dict):
        raise RenderError(f"{where}: grants.git must be a mapping of repo to level, not {type(git).__name__}")
    for repo, level in git.items():
        check(NAME_RE, repo, f"{where}: grants.git repo")
        if level not in GIT_LEVELS:
            raise RenderError(f"{where}: grants.git.{repo} must be read, push or merge, not {level!r}")
    notify = g.get("notify", False)
    if not isinstance(notify, bool):
        raise RenderError(f"{where}: grants.notify must be true or false (unquoted), not {notify!r}")
    return {"spawn": spawn, "spawn_max": spawn_max or 0,
            "control": name_list(g.get("control"), PATTERN_RE, f"{where}: grants.control"),
            "git": git, "notify": notify}


def covers(patterns, name):
    """name (an agent name or a pattern) falls within one of patterns (names, or prefixes ending in *)."""
    return any(p == name or (p.endswith("*") and name.startswith(p[:-1])) for p in patterns)


# ADR 0032's no-escalation rule: each dimension of a loaded profile's power, as a value ordered by <=
# (numbers; booleans, False < True; sets, by subset). grants.control is compared in escalations(). Not
# here: mcp_tools, grants.message and grants.triggers, which load_profile refuses for now, so no profile
# holds any; skills, which are instructions, not power; kind and model. channel is not in the ADR's table:
# the Telegram channel reaches the operator, as notify does.
POWER = (
    ("network", lambda p: p["network"] == "web"),
    ("claude_code", lambda p: bool(p["claude_model"])),
    ("channel", lambda p: p["telegram"]),
    ("memory", lambda p: int(p["memory"][:-1]) * (1024 if p["memory"].endswith("g") else 1)),
    ("pids", lambda p: p["pids"]),
    ("budget.usd_per_day", lambda p: p["usd_per_day"]),
    ("budget.tokens_per_day", lambda p: p["tokens_per_day"]),
    ("grants.spawn", lambda p: set(p["grants"]["spawn"])),
    ("grants.spawn_max", lambda p: p["grants"]["spawn_max"]),
    ("grants.git", lambda p: {(repo, lv) for repo, level in p["grants"]["git"].items()
                              for lv in GIT_LEVELS[:GIT_LEVELS.index(level) + 1]}),
    ("grants.notify", lambda p: p["grants"]["notify"]),
)


def escalations(a, b):
    """The dimensions on which loaded profile b holds more power than a; none: a dominates b."""
    out = [name for name, value in POWER if not value(b) <= value(a)]
    if not all(covers(a["grants"]["control"], c) for c in b["grants"]["control"]):
        out.append("grants.control")
    return out


def load_profile(path, _spawned_by=()):
    path = Path(path)
    try:
        text = path.read_text()
    except OSError as e:
        raise RenderError(f"{path}: {e}")
    try:
        p = _fast_yaml_load(text)
    except _UnsupportedYaml:
        yaml = yaml_module()
        try:
            p = yaml.safe_load(text)
        except yaml.YAMLError as e:
            raise RenderError(f"{path}: {e}")
    if not isinstance(p, dict):
        raise RenderError(f"{path}: not a mapping")
    where = path.name
    refuse_unknown_keys(p, where)

    kind = p.get("kind", "zeroclaw")
    if kind not in ("zeroclaw", "pi"):
        raise RenderError(f"{where}: kind must be zeroclaw or pi, not {kind!r}")
    network = p.get("network")
    if network not in ("web", "sealed"):
        raise RenderError(f"{where}: network must be web or sealed, not {network!r}")
    memory = check(MEMORY_RE, p.get("memory"), f"{where}: memory")
    pids = p.get("pids")
    if not isinstance(pids, int) or not 16 <= pids <= 4096:
        raise RenderError(f"{where}: pids must be an integer from 16 to 4096")
    model = check(MODEL_RE, section(p, "models", where).get("model"), f"{where}: models.model")
    # ADR 0015: a daily USD budget (the guard), and a token budget as the backstop in case pricing fails.
    budget = section(p, "budget", where)
    usd = budget.get("usd_per_day")
    if isinstance(usd, bool) or not isinstance(usd, (int, float)) or not 0 < usd <= 1000:
        raise RenderError(f"{where}: budget.usd_per_day must be a number above 0, at most 1000")
    tokens = budget.get("tokens_per_day")
    if isinstance(tokens, bool) or not isinstance(tokens, int) or not 0 < tokens <= 10**10:
        raise RenderError(f"{where}: budget.tokens_per_day must be a positive integer, at most 10^10")
    # A USD budget charges nothing for a model the catalog can't price, so every profile's model must be in it.
    if model not in load_catalog()["providers"].get(GO_PROVIDER, {}).get("models", {}):
        raise RenderError(f"{where}: model {model} has no price in {CATALOG} (provider {GO_PROVIDER}); "
                          "add it (ADR 0015)")

    claude = section(p, "claude_code", where)
    # A real YAML boolean only: the string "false" is truthy in Python and would enable Claude.
    enabled = claude.get("enabled", False)
    if not isinstance(enabled, bool):
        raise RenderError(f"{where}: claude_code.enabled must be true or false (unquoted), not {enabled!r}")
    claude_model = ""   # "": Claude Code is off
    if enabled:
        if kind != "pi":
            # ADR 0009: the ZeroClaw image doesn't install Claude Code yet. pi agents get it through
            # pi-claude-bridge (ADR 0017).
            raise RenderError(f"{where}: claude_code.enabled needs Claude Code in the agent image, which only "
                              "the pi image has (ADR 0017); set it to false")
        claude_model = check(MODEL_RE, claude.get("model"), f"{where}: claude_code.model")
        if not claude_model.startswith("claude-"):
            raise RenderError(f"{where}: claude_code.model must be a claude-* model, e.g. claude-opus-5-5")

    # ADR 0024: the gateway's Telegram route accepts only agents whose profile has the Telegram channel.
    # The ZeroClaw templates always configure it, and pi has no Telegram channel, so the two must agree.
    channel = p.get("channel")
    if kind == "zeroclaw" and channel != "telegram":
        raise RenderError(f"{where}: kind zeroclaw needs channel: telegram "
                          "(its config templates always configure it)")
    if kind == "pi" and channel is not None:
        raise RenderError(f"{where}: kind pi has no channel; remove channel: {channel!r}")

    # ADR 0033: skills from the library in the pi image, by name. Absent or null: none.
    skills = p.get("skills")
    if skills is None:
        skills = []
    if not isinstance(skills, list):
        raise RenderError(f"{where}: skills must be a list of skill names, not {type(skills).__name__}")
    if skills and kind != "pi":
        raise RenderError(f"{where}: skills need kind pi (the skill library is in the pi image, ADR 0033)")
    for s in skills:
        check(SKILL_RE, s, f"{where}: skills entry")
        if len(s) > 64 or not (SKILLS / s / "SKILL.md").is_file():
            raise RenderError(f"{where}: no skill {s!r} in {SKILLS}")
    if len(set(skills)) != len(skills):
        raise RenderError(f"{where}: skills lists a name twice")
    # How many of pi's own subagents (pi processes in the agent's container, images/pi/subagent.patch) run at
    # once. Not a power: they share the agent's memory, pids and budget, which are. Size memory with it.
    subagents = p.get("subagents", 4 if kind == "pi" else None)
    if kind != "pi" and subagents is not None:
        raise RenderError(f"{where}: subagents need kind pi (they are pi processes)")
    if kind == "pi" and (not isinstance(subagents, int) or isinstance(subagents, bool) or not 1 <= subagents <= 10):
        raise RenderError(f"{where}: subagents must be an integer from 1 to 10")

    if p.get("mcp_tools"):
        # No MCP backends exist on the gateway yet, and the CEL variable for per-agent MCP rules is
        # unconfirmed (gateway/config.template.yaml TODO).
        raise RenderError(f"{where}: mcp_tools needs MCP backends on the gateway, which aren't built yet; "
                          "profiles that need them can't be spawned")

    grants = load_grants(p, where)
    if grants["git"] and kind != "pi":
        # trellis gives an agent with a git grant gh's and git's settings and the gateway's CA, at a mount
        # point the pi image makes (ADR 0032 step 4).
        raise RenderError(f"{where}: grants.git needs kind pi (gh and the gateway's CA mount point are in the pi image)")
    loaded = {
        "kind": kind, "network": network, "memory": memory, "pids": pids, "model": model,
        "usd_per_day": usd, "tokens_per_day": tokens,
        "claude_model": claude_model,
        "telegram": channel == "telegram", "skills": skills, "subagents": subagents, "grants": grants,
    }
    # The no-escalation rule, checked here, statically (ADR 0032): every profile in grants.spawn exists and
    # holds no more power than this one, and no profile can reach itself through spawn lists. So trellis
    # --as only checks that a profile is in the caller's list: spawn takes no overrides.
    chain = _spawned_by + (path.stem,)
    for t in loaded["grants"]["spawn"]:
        if t in chain:
            raise RenderError(f"{where}: grants.spawn makes a cycle: {' -> '.join(chain + (t,))} (ADR 0032)")
        target = path.parent / f"{t}.yaml"
        if not target.is_file():
            raise RenderError(f"{where}: grants.spawn names {t}, which isn't a profile in {path.parent}")
        more = escalations(loaded, load_profile(target, chain))
        if more:
            raise RenderError(f"{where}: grants.spawn names {t}, which holds more power than {path.stem} on: "
                              f"{', '.join(more)} (ADR 0032: an agent spawns only profiles it dominates)")
    return loaded


def cmd_profile(path):
    p = load_profile(path)
    g = p["grants"]
    # Values are already pattern-checked; trellis reads these lines into P.
    print(f"P_KIND={p['kind']}\nP_NETWORK={p['network']}\nP_MEMORY={p['memory']}\nP_PIDS={p['pids']}\nP_MODEL={p['model']}\n"
          f"P_CLAUDE_MODEL={p['claude_model']}\nP_SKILLS={' '.join(p['skills'])}\nP_SUBAGENTS={p['subagents'] or ''}\n"
          f"P_SPAWN={' '.join(g['spawn'])}\nP_SPAWN_MAX={g['spawn_max']}\nP_CONTROL={' '.join(g['control'])}\n"
          f"P_NOTIFY={str(g['notify']).lower()}\nP_GIT={' '.join(f'{r}={lv}' for r, lv in g['git'].items())}")


def cmd_dominates(path, other):
    """trellis --as: a control grant reaches only an agent whose profile the caller's dominates (ADR 0032)."""
    more = escalations(load_profile(path), load_profile(other))
    if more:
        raise RenderError(f"profile {Path(other).stem} holds more power than {Path(path).stem} on: {', '.join(more)}")


def substitute(text, values):
    for key, val in values.items():
        text = text.replace("${" + key + "}", val)
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    left = re.findall(r"\$\{[A-Z_]+\}", code)
    if left:
        raise RenderError(f"unrendered placeholders: {sorted(set(left))}")
    return text


def read_token(path):
    try:
        return check(TOKEN_RE, Path(path).read_text().strip(), f"token in {path}")
    except OSError as e:
        raise RenderError(str(e))


def cmd_agent_config(template, profile_path, name, token_file, telegram_id):
    p = load_profile(profile_path)
    if p["kind"] != "zeroclaw":
        raise RenderError(f"{profile_path}: agent-config needs a kind: zeroclaw profile")
    check(NAME_RE, name, "agent name")
    check(TELEGRAM_ID_RE, telegram_id, "TELEGRAM_USER_ID (site.env)")
    sys.stdout.write(substitute(Path(template).read_text(), {
        "AGENT_NAME": name,
        "AGENT_TOKEN": read_token(token_file),
        "TELEGRAM_USER_ID": telegram_id,
        "MODEL": p["model"],
    }))


def cmd_pi_models(profile_path, token_file):
    p = load_profile(profile_path)
    if p["kind"] != "pi":
        raise RenderError(f"{profile_path}: pi-models needs a kind: pi profile")
    # pi's built-in opencode-go provider with only the base URL changed: pi keeps sending its own
    # per-conversation x-opencode-session for this provider id (ADR 0012). The key is the agent's gateway
    # token (a 64-hex literal, so pi's "$NAME" and "!command" key forms can't trigger).
    models = {"providers": {"opencode-go": {"baseUrl": "http://gateway:4000/v1",
                                            "apiKey": read_token(token_file)}}}
    sys.stdout.write(json.dumps(models, indent=2) + "\n")


def broker_grants(grants):
    """Whether loaded grants hold one the broker serves (spawn, control, notify). The broker has no git tool,
    and its other tools act only on what an agent owns or controls, so without these they would do nothing."""
    return bool(grants["spawn"] or grants["control"] or grants["notify"])


def cmd_pi_mcp(profile_path, token_file):
    p = load_profile(profile_path)
    if p["kind"] != "pi":
        raise RenderError(f"{profile_path}: pi-mcp needs a kind: pi profile")
    # Always written and mounted read-only, as models.json is, so the agent's MCP servers are the profile's:
    # none without a broker grant. The token is a 64-hex literal, so pi's ${NAME} and !command header
    # values can't trigger.
    servers = {}
    if broker_grants(p["grants"]):
        servers["trellis"] = {**PI_MCP_SERVER, "headers": {"Authorization": f"Bearer {read_token(token_file)}"}}
    sys.stdout.write(json.dumps({"mcpServers": servers}, indent=2) + "\n")


def telegram_key(name, token):
    """The agent's key on the gateway's Telegram route (ADR 0024). ZeroClaw's api_base_url carries
    name:token as URL userinfo, which its HTTP client (reqwest) sends as Authorization: Basic
    base64(name:token); the gateway compares the part after "Basic "."""
    import base64
    return base64.b64encode(f"{name}:{token}".encode()).decode()


def warn(msg):
    """Something an operator should know; every agent stays on the gateway."""
    print(f"render: warning: {msg}", file=sys.stderr)


def skip(msg):
    """An agent left off the gateway. Its own prefix: trellis resume refuses on these lines alone."""
    print(f"render: skipping {msg}", file=sys.stderr)


def agent_entry(d, profiles_dir):
    """(name, profile, token) for an agent directory whose key belongs on the gateway, or None.

    A directory with no token is a kept workspace (destroy --keep-workspace) or a failed spawn: skipped
    quietly. A directory that holds a token but whose own files can't be used (a bad name, a missing or
    unreadable profile or token file, a profile that no longer exists) is skipped with a warning, so its
    key is left off the gateway (fail closed) and one broken agent doesn't stop every render (review F12).
    A profile that exists but doesn't validate is still fatal: that is the repo's, caught by install.sh."""
    try:
        if not d.is_dir() or not (d / "token").exists():
            return None
    except OSError as e:
        skip(f"{d}: {e}; its key is left off the gateway")
        return None
    left = f"its key is left off the gateway (fix it, or: trellis destroy {d.name})"
    if not NAME_RE.match(d.name):
        skip(f"{d}: not a valid agent name; its key is left off the gateway (remove it by hand)")
        return None
    try:
        profile = (d / "profile").read_text().strip()
        token = (d / "token").read_text().strip()
    except OSError as e:
        skip(f"agent {d.name}: {e}; {left}")
        return None
    if not NAME_RE.match(profile):
        skip(f"agent {d.name}: invalid profile name {profile!r} in {d / 'profile'}; {left}")
        return None
    if not (Path(profiles_dir) / f"{profile}.yaml").is_file():
        skip(f"agent {d.name}: its profile {profile} no longer exists in {profiles_dir}; {left}")
        return None
    if not TOKEN_RE.match(token):
        skip(f"agent {d.name}: {d / 'token'} doesn't hold a valid token; {left}")
        return None
    return d.name, profile, token


def notify_chat_id(telegram_id):
    check(TELEGRAM_ID_RE, telegram_id, "TELEGRAM_USER_ID (site.env)")
    if int(telegram_id) >= NOTIFY_ID_MAX:
        raise RenderError(f"TELEGRAM_USER_ID (site.env) is too large for the notify route: {telegram_id}")
    return int(telegram_id)


def broker_url(subnet):
    """The broker's MCP URL, from the site's NET_MCP_SUBNET: the subnet's first address, which Docker gives the
    bridge (install.sh creates tr-mcp with --subnet alone). bin/broker.py binds the same address."""
    import ipaddress
    try:
        net = ipaddress.IPv4Network(subnet)
    except ValueError:
        raise RenderError(f"invalid NET_MCP_SUBNET (site.env): {subnet!r}")
    if net.prefixlen > 30:
        raise RenderError(f"NET_MCP_SUBNET (site.env) is too small for a bridge: {subnet}")
    return f"http://{net.network_address + 1}:{BROKER_PORT}/mcp"


def github_repos(text):
    """The site's GITHUB_REPOS -> {short name: "owner/repo"}. Empty: no repo may be granted."""
    repos = {}
    for item in text.split():
        short, _, full = item.partition("=")
        owner, _, repo = full.partition("/")
        if (not NAME_RE.match(short) or not GITHUB_OWNER_RE.match(owner) or not GITHUB_REPO_RE.match(repo)
                or repo in (".", "..")):
            raise RenderError(f"GITHUB_REPOS (site.env): {item!r} isn't name=owner/repo")
        if short in repos:
            raise RenderError(f"GITHUB_REPOS (site.env) names {short} twice")
        repos[short] = full
    return repos


def github_rule(name, full, level):
    """The gateway's allow rule for agent name on GitHub repo full (owner/repo) at a git level."""
    repo = "(?i:" + full.replace(".", "[.]") + ")"
    alts = []
    for lv in GIT_LEVELS[:GIT_LEVELS.index(level) + 1]:
        for method, path, query in GITHUB_ACCESS[lv]:
            alt = f'request.method == "{method}" && request.path.matches("^{path.replace("{repo}", repo)}$")'
            alts.append(f"({alt})" if query is None else f'({alt} && request.uri.matches("^[^?]*[?]{query}$"))')
    return GITHUB_RULE.format(name=name, alts=" || ".join(alts))


def unmapped_repos(p, repos):
    """The repos loaded profile p's git grant names that the site's GITHUB_REPOS ({short: owner/repo}) doesn't."""
    return [r for r in p["grants"]["git"] if r not in repos]


def unmapped_message(missing):
    which = "which isn't" if len(missing) == 1 else "which aren't"
    return (f"grants git on {', '.join(missing)}, {which} in GITHUB_REPOS (site.env): map it there "
            f"({missing[0]}=<owner>/<repo>), or remove the grant")


def cmd_github_grants(path, github_repos_text):
    """trellis spawn and recreate, install.sh: refuse a profile whose git grant names a repo GITHUB_REPOS doesn't
    map. (The gateway render only warns about one, for the agents already running.)"""
    missing = unmapped_repos(load_profile(path), github_repos(github_repos_text))
    if missing:
        raise RenderError(f"profile {Path(path).stem} {unmapped_message(missing)}")


def cmd_gateway(template, agents_dir, profiles_dir, notify_key_file, telegram_id, claude_token, mcp_subnet,
                github_repos_text):
    llm_keys, mcp_keys, telegram_keys = [], [], []
    # ADR 0032 step 4: keys and rules on the GitHub listener, for agents with a git grant only. The keys are the
    # agent's token in both forms clients send: gh's `token <t>`, and git's Basic base64(x-access-token:<t>).
    repos = github_repos(github_repos_text)
    github_keys, github_rules = [], ["false"]   # never matches: no grants is deny-all, not allow-all (ADR 0024)
    # claude_token: yes if trellis gives the gateway the operator's Claude token (ADR 0034). Without it,
    # no key may use claude-* (fail closed for Claude only; the gateway would refuse a missing file).
    if claude_token not in ("yes", "no"):
        raise RenderError(f"claude-token must be yes or no, not {claude_token!r}")
    claude, no_claude = claude_token == "yes", []
    # trellis's own key for the notify listener (ADR 0029): only trellis holds it, no agent does.
    notify_keys = [{"key": read_token(notify_key_file), "metadata": {"user": "trellis-notify"}}]
    chat_id = notify_chat_id(telegram_id)
    try:
        dirs = sorted(Path(agents_dir).iterdir())
    except OSError as e:
        raise RenderError(f"{agents_dir}: {e}")
    for d in dirs:
        entry = agent_entry(d, profiles_dir)
        if entry is None:
            continue
        name, profile, token = entry
        p = load_profile(Path(profiles_dir) / f"{profile}.yaml")
        if p["claude_model"] and not claude:
            no_claude.append(name)
        models = [p["model"]] + (["claude-*"] if p["claude_model"] and claude else [])
        llm_keys.append({
            "key": token,
            "metadata": {"name": name, "user": name},
            "allowedModels": models,
            # Windows are fixed 24h periods from midnight UTC, not rolling (agentgateway's `rolling` field).
            "budgets": [{"name": "usd-24h", "limit": {"unit": "USD", "amount": p["usd_per_day"]},
                         "window": {"rolling": "24h"}, "onBudgetExceeded": "Block"},
                        {"name": "tokens-24h", "limit": {"unit": "Tokens", "amount": p["tokens_per_day"]},
                         "window": {"rolling": "24h"}, "onBudgetExceeded": "Block"}],
        })
        mcp_keys.append({"key": token, "metadata": {"user": name}})
        if p["telegram"]:
            telegram_keys.append({"key": telegram_key(name, token), "metadata": {"user": name}})
        # A grant GITHUB_REPOS doesn't map is left out with a warning, not refused: one agent's grant must never
        # stop the render that revokes another agent's key (destroy) or lifts the kill switch (resume). spawn and
        # recreate refuse such a profile (github-grants), and install.sh refuses one an agent uses.
        missing = unmapped_repos(p, repos)
        if missing:
            warn(f"agent {name}'s profile {profile} {unmapped_message(missing)}; its GitHub access to it is left "
                 "off the gateway until then")
        granted = {r: lv for r, lv in p["grants"]["git"].items() if r in repos}
        for repo, level in granted.items():
            github_rules.append(github_rule(name, repos[repo], level))
        if granted:
            import base64
            github_keys += [{"key": base64.b64encode(f"x-access-token:{token}".encode()).decode(),
                             "metadata": {"user": name}},
                            {"key": token, "metadata": {"user": name}}]
    # ADR 0024, pending the operator's choice: all Telegram agents share the one bot, so each could read the
    # others' updates (and Telegram's getUpdates serves one poller: two would steal each other's updates).
    # Until there is one bot per agent, at most one agent may have the Telegram channel.
    if len(telegram_keys) > 1:
        raise RenderError("agents " + ", ".join(k["metadata"]["user"] for k in telegram_keys) + " all have the "
                          "Telegram channel, but they share one bot, so each could read the others' messages "
                          "(ADR 0024). Keep one and destroy the others "
                          "(trellis destroy <name> [--keep-workspace]).")
    if no_claude:
        warn(f"no Claude token for the gateway: agents {', '.join(no_claude)} are left off the claude-* route "
             "until it's stored (bin/claude-token) and the gateway restarted (trellis up gateway)")
    lines = Path(template).read_text().splitlines(keepends=True)
    # JSON is valid YAML flow syntax, so this needs no YAML quoting rules. Comment lines may mention the
    # placeholders; only code lines are substituted, and each placeholder must appear on exactly one.
    for placeholder, value in (("@AGENT_LLM_KEYS@", llm_keys), ("@AGENT_MCP_KEYS@", mcp_keys),
                               ("@MCP_RULES@", MCP_DENY_ALL + [BROKER_RULE]), ("@BROKER_URL@", broker_url(mcp_subnet)),
                               ("@MODEL_CATALOG@", [{"inline": load_catalog()}]),
                               ("@AGENT_TELEGRAM_KEYS@", telegram_keys), ("@NOTIFY_KEYS@", notify_keys),
                               ("@NOTIFY_CHAT_ID@", chat_id),
                               ("@CLAUDE_AUTH@", CLAUDE_AUTH if claude else None),
                               ("@GITHUB_KEYS@", github_keys), ("@GITHUB_RULES@", github_rules)):
        hits = [i for i, line in enumerate(lines)
                if placeholder in line and not line.lstrip().startswith("#")]
        if len(hits) != 1:
            raise RenderError(f"{template}: expected {placeholder} on one non-comment line, found {len(hits)}")
        lines[hits[0]] = lines[hits[0]].replace(placeholder, json.dumps(value, separators=(",", ":")))
    sys.stdout.write("".join(lines))


def cmd_github_request(github_repos_text):
    """trellis github-token: the body of POST /app/installations/<id>/access_tokens. The token is limited to the
    mapped repos (names within the installation's account, so they share one owner) and GITHUB_PERMISSIONS."""
    repos = github_repos(github_repos_text)
    owners = {full.split("/")[0].lower() for full in repos.values()}
    if not repos:
        raise RenderError("GITHUB_REPOS (site.env) is empty: no repo to mint a token for")
    if len(owners) > 1:
        raise RenderError(f"GITHUB_REPOS (site.env) names repos of several owners ({', '.join(sorted(owners))}); "
                          "one GitHub App installation covers one account")
    body = {"repositories": sorted({full.split("/")[1] for full in repos.values()}), "permissions": GITHUB_PERMISSIONS}
    sys.stdout.write(json.dumps(body, separators=(",", ":")) + "\n")


def cmd_github_creds():
    """trellis github-token: GitHub's answer on stdin -> two lines, the installation token (the gateway's REST
    credential) and base64(x-access-token:<token>) (git's Basic credential). Refuses anything but a token."""
    import base64
    raw = sys.stdin.read(1 << 20)
    try:
        answer = json.loads(raw)
    except ValueError:
        answer = None
    token = answer.get("token") if isinstance(answer, dict) else None
    if not isinstance(token, str) or not GITHUB_TOKEN_RE.match(token):
        # GitHub's message, or the start of an answer that isn't JSON; never a JSON answer's other fields
        said = str(answer.get("message") or "") if isinstance(answer, dict) else "" if answer is not None else raw[:200]
        said = "".join(c for c in said if c.isprintable())[:300]
        if not said and isinstance(answer, dict):
            said = f"(no message; fields: {', '.join(sorted(map(str, answer))) or 'none'}"
            if isinstance(token, str):
                odd = sorted({"newline" if c == "\n" else "other" if not c.isprintable() else c
                              for c in token if not (c.isascii() and (c.isalnum() or c in "_.-"))})
                said += (f"; a token not of the shape {GITHUB_TOKEN_RE.pattern}: {len(token)} characters,"
                         f" starting {token[:4]!r}, other characters: {', '.join(odd) or 'none'}")
            said += ")"
        raise RenderError(f"GitHub gave no installation token; it said: {said or '(nothing)'}")
    sys.stdout.write(token + "\n" + base64.b64encode(f"x-access-token:{token}".encode()).decode() + "\n")


def cmd_notify_body(telegram_id):
    """trellis notify (ADR 0029): stdin -> {"chat_id": ID, "text": TEXT} as one line of JSON. The text must be
    UTF-8, at most NOTIFY_MAX_BYTES; control characters other than newline and tab are removed (Telegram shows
    plain text: no parse_mode is ever sent, and the gateway refuses one)."""
    chat_id = notify_chat_id(telegram_id)
    raw = sys.stdin.buffer.read(NOTIFY_MAX_BYTES + 1)
    if len(raw) > NOTIFY_MAX_BYTES:
        raise RenderError(f"the message is longer than {NOTIFY_MAX_BYTES} bytes")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise RenderError("the message isn't valid UTF-8")
    text = "".join(c for c in text if c in "\n\t" or not (ord(c) < 0x20 or 0x7f <= ord(c) < 0xa0))
    text = text.strip()
    if not text:
        raise RenderError("the message is empty")
    sys.stdout.write(json.dumps({"chat_id": chat_id, "text": text}, separators=(",", ":")) + "\n")


# ---------------------------------------------------------------- ps (ADR 0014)
def parse_time(value):
    """RFC 3339 from Docker or the gateway (nanoseconds, Z) -> aware datetime, or None."""
    from datetime import datetime
    m = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)$", value or "")
    if not m:
        return None
    frac = (m.group(2) or ".0")[:7]
    tz = "+00:00" if m.group(3) == "Z" else m.group(3)
    try:
        return datetime.fromisoformat(m.group(1) + frac + tz)
    except ValueError:
        return None


def num(value):
    """A token count or price from JSON (number or decimal string) -> float, else 0."""
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and re.match(r"^[0-9]+(\.[0-9]+)?([eE]-?[0-9]+)?$", value):
        return float(value)
    return 0.0


def fmt_tokens(n):
    n = int(n)
    if n < 1000:
        return str(n)
    if n < 10**6:
        return f"{n / 1000:.0f}k" if n >= 10**4 else f"{n / 1000:.1f}k"
    return f"{n / 10**6:.1f}M" if n < 10**8 else f"{n / 10**6:.0f}M"


def fmt_usd(x):
    return "<$0.01" if 0 < x < 0.005 else f"${x:.2f}"


def fmt_ago(seconds):
    s = int(seconds)
    if s < 60:
        return f"{s}s ago"
    if s < 3600:
        return f"{s // 60}m ago"
    return f"{s // 3600}h{(s % 3600) // 60:02d}m ago"


def fmt_mem(usage):
    """Docker's '175.5MiB / 1GiB' -> '176M/1G'."""
    def one(part):
        m = re.match(r"^([0-9.]+)\s*([KMGT]?)i?B$", part.strip())
        return f"{float(m.group(1)):.0f}{m.group(2)}" if m else "?"
    parts = usage.split("/")
    return "/".join(one(x) for x in parts) if len(parts) == 2 else "?"


def read_log_usage(lines):
    """Per-agent totals from the gateway's JSON access log: LLM chat calls only."""
    usage = {}
    for line in lines:
        if not line.startswith("{"):
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        user = r.get("agentgateway.user")
        if r.get("gen_ai.operation.name") != "chat" or not isinstance(user, str) or not NAME_RE.match(user):
            continue
        t = parse_time(r.get("time"))
        u = usage.setdefault(user, {"calls": 0, "errors": 0, "in": 0, "cached": 0, "out": 0, "cost": 0.0,
                                    "priced": True, "last": None, "ctx": None, "finish": None})
        u["calls"] += 1
        if r.get("http.status") != 200:
            u["errors"] += 1
        else:
            u["in"] += num(r.get("gen_ai.usage.input_tokens"))
            u["cached"] += num(r.get("gen_ai.usage.cache_read.input_tokens"))
            u["out"] += num(r.get("gen_ai.usage.output_tokens"))
            if "agw.ai.usage.cost.total" in r:
                u["cost"] += num(r.get("agw.ai.usage.cost.total"))
            else:
                u["priced"] = False
        if t and (u["last"] is None or t >= u["last"]):
            u["last"] = t
            reasons = r.get("gen_ai.response.finish_reasons")
            u["finish"] = reasons[0] if isinstance(reasons, list) and reasons and isinstance(reasons[0], str) else None
            if r.get("http.status") == 200:
                u["ctx"] = num(r.get("gen_ai.usage.input_tokens"))
    return usage


def read_budgets(path):
    """{agent: {budget name: (used, limit, exceeded)}} from /api/budgets/status, or None if unavailable."""
    try:
        data = json.loads(Path(path).read_text() or "null")
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("budgets"), list):
        return None
    out = {}
    for b in data["budgets"]:
        if not isinstance(b, dict):
            continue
        key, name = b.get("apiKeyName"), b.get("name")
        if not (isinstance(key, str) and NAME_RE.match(key) and name in ("usd-24h", "tokens-24h")):
            continue
        used = num((b.get("usage") or {}).get("used"))
        limit = num((b.get("limit") or {}).get("amount"))
        out.setdefault(key, {})[name] = (used, limit, bool((b.get("usage") or {}).get("exceeded")))
    return out


def cmd_ps(agents_file, stats_file, budgets_file, profiles_dir, since, started):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    since_t, started_t = parse_time(since), parse_time(started)
    usage = read_log_usage(sys.stdin)
    budgets = read_budgets(budgets_file)
    stats = {}
    for line in Path(stats_file).read_text().splitlines():
        f = line.split("\t")
        if len(f) == 3:
            stats[f[0]] = (f[1].strip(), fmt_mem(f[2]))

    head = ("AGENT", "KIND", "STATE", "CPU", "MEM", "CTX", "IN TODAY", "OUT", "COST", "BUDGET TODAY", "LAST CALL")
    rows, notes = [], set()
    for line in Path(agents_file).read_text().splitlines():
        f = line.split("\t")
        if len(f) != 4 or not NAME_RE.match(f[0]) or f[1] not in ("zeroclaw", "pi"):
            continue
        name, kind, prof, running = f
        container = ("pi-" if kind == "pi" else "zc-") + name
        u = usage.get(name)
        cpu, mem = stats.get(container, ("-", "-"))

        if running != "true":
            state = "down"
        elif u and u["last"] and ((now - u["last"]).total_seconds() < 60
                                  or (u["finish"] == "tool_calls" and (now - u["last"]).total_seconds() < 600)):
            state = "working"
        else:
            state = "idle"

        # Limits from the profile; usage from the gateway's own counter, or summed from today's log.
        usd_limit = tok_limit = None
        if NAME_RE.match(prof):
            try:
                pr = load_profile(Path(profiles_dir) / f"{prof}.yaml")
                usd_limit, tok_limit = pr["usd_per_day"], pr["tokens_per_day"]
            except RenderError:
                pass
        b = (budgets or {}).get(name, {})
        if "usd-24h" in b:
            usd_used, lim, exceeded = b["usd-24h"]
            usd_limit, approx = lim or usd_limit, ""
        elif budgets is not None:   # the gateway answered, with no usage for this key yet
            usd_used, exceeded, approx = 0.0, False, ""
        else:
            usd_used, exceeded, approx = (u["cost"] if u else 0.0), False, "~"
            notes.add("~ budget summed from today's log (gateway admin API unavailable)")
        if usd_limit:
            pct = 100 * usd_used / usd_limit
            budget = f"{approx}{fmt_usd(usd_used)}/${usd_limit:g} {pct:.0f}%"
            if exceeded or pct >= 100:
                budget = "EXCEEDED " + budget
        else:
            budget = "?"
        tok_used = b["tokens-24h"][0] if "tokens-24h" in b else ((u["in"] + u["out"]) if u else 0)
        if tok_limit and tok_used >= tok_limit / 2:
            budget += f", tokens {100 * tok_used / tok_limit:.0f}%"

        if u:
            cached = f" ({100 * u['cached'] / u['in']:.0f}%)" if u["in"] else ""
            cost = fmt_usd(u["cost"]) + ("" if u["priced"] else "+?")
            if not u["priced"]:
                notes.add("+? some calls had no price (model missing from gateway/model-catalog.json?)")
            if u["errors"]:
                notes.add("! calls that failed today (e.g. 429 budget exceeded): trellis logs gateway")
            row = (name, kind, state, cpu, mem, fmt_tokens(u["ctx"]) if u["ctx"] is not None else "-",
                   fmt_tokens(u["in"]) + cached, fmt_tokens(u["out"]), cost, budget,
                   (fmt_ago((now - u["last"]).total_seconds()) if u["last"] else "-")
                   + (f" !{u['errors']}" if u["errors"] else ""))
        else:
            row = (name, kind, state, cpu, mem, "-", "0", "0", "$0.00", budget, "-")
        rows.append(row)

    widths = [max(len(r[i]) for r in [head] + rows) for i in range(len(head))]
    for r in [head] + rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip())
    if not rows:
        print("(no agents)")
    print()
    print("Today: since 00:00 UTC, when budgets reset. CTX: input tokens of the agent's latest call. "
          "IN (x%): share read from cache.")
    if since_t and started_t and started_t > since_t:
        print(f"The gateway started at {started_t:%H:%M} UTC: the log-based columns cover only the time since.")
    for n in sorted(notes):
        print(n)


def cmd_status_json(profiles_dir, killed_since):
    """trellis status --json (ADR 0028): the stack's state for scripts, one JSON object on stdout.
    stdin, tab-separated, from trellis: `service NAME UNIT_STATE` and
    `agent NAME KIND PROFILE COMPLETE UNIT_STATE CONTAINER RUNNING OWNER` (PROFILE `-` if unknown; RUNNING
    true, false or absent; OWNER an agent or `operator`). killed_since: the kill switch's time, or `-` when
    it isn't set. The contract (schema 1) is in ADR 0028: fields may be added, never renamed or removed."""
    def grants(prof):
        try:
            return load_profile(Path(profiles_dir) / f"{prof}.yaml")["grants"] if NAME_RE.match(prof) else None
        except RenderError:
            return None

    services, agents = {}, []
    for line in sys.stdin.read().splitlines():
        f = line.split("\t")
        if f[0] == "service" and len(f) == 3 and f[1] in ("gateway", "resolver"):
            services[f[1]] = {"unit": f[2] or "unknown"}
        elif f[0] == "agent" and len(f) == 9 and NAME_RE.match(f[1]) and f[2] in ("zeroclaw", "pi"):
            _, name, kind, prof, complete, unit, container, running, owner = f
            agents.append({"name": name, "kind": kind, "profile": prof if NAME_RE.match(prof) else None,
                           "complete": complete == "true", "unit": unit or "unknown", "container": container,
                           "state": {"true": "running", "false": "stopped"}.get(running, "absent"),
                           "owner": owner if NAME_RE.match(owner) else None, "grants": grants(prof)})
    profiles = sorted(p.stem for p in Path(profiles_dir).glob("*.yaml") if NAME_RE.match(p.stem))
    killed = killed_since != "-"
    json.dump({"schema": 1, "killed": killed, "killed_since": killed_since if killed else None,
               "name_pattern": NAME_RE.pattern, "profiles": profiles, "services": services, "agents": agents},
              sys.stdout, indent=2)
    print()


COMMANDS = {"profile": (cmd_profile, 1), "agent-config": (cmd_agent_config, 5),
            "pi-models": (cmd_pi_models, 2), "pi-mcp": (cmd_pi_mcp, 2), "gateway": (cmd_gateway, 8),
            "notify-body": (cmd_notify_body, 1), "ps": (cmd_ps, 6),
            "status-json": (cmd_status_json, 2), "dominates": (cmd_dominates, 2),
            "github-request": (cmd_github_request, 1), "github-creds": (cmd_github_creds, 0),
            "github-grants": (cmd_github_grants, 2)}

def run_command(args):
    if not args or args[0] not in COMMANDS or len(args) - 1 != COMMANDS[args[0]][1]:
        raise RenderError(f"usage: render.py {{{'|'.join(COMMANDS)}}} ARGS (see the docstring)")
    fn, _ = COMMANDS[args[0]]
    fn(*args[1:])


def serve():
    """Persistent renderer for one trellis invocation (lib/trellis/common.sh render): NUL-framed requests
    and replies on stdin/stdout, so a command that renders several files pays Python's import cost once.
    Requests: count, then count arg strings. Replies: return code, stdout, stderr (each NUL-terminated)
    so trellis's own redirections still apply."""
    import io
    req, out = sys.stdin.buffer, sys.stdout.buffer
    real_out, real_err = sys.stdout, sys.stderr

    def token():
        data = bytearray()
        while True:
            b = req.read(1)
            if not b:
                return None
            if b == b"\0":
                return data.decode()
            data += b

    while True:
        n = token()
        if n is None:
            return
        args = []
        for _ in range(int(n)):
            t = token()
            if t is None:
                return
            args.append(t)
        buf_out, buf_err = io.StringIO(), io.StringIO()
        rc = 0
        try:
            sys.stdout, sys.stderr = buf_out, buf_err
            run_command(args)
        except RenderError as e:
            print(f"render: {e}", file=buf_err)
            rc = 1
        finally:
            sys.stdout, sys.stderr = real_out, real_err
        out.write(str(rc).encode() + b"\0" + buf_out.getvalue().encode() + b"\0"
                  + buf_err.getvalue().encode() + b"\0")
        out.flush()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--server"]:
        serve()
    else:
        try:
            run_command(sys.argv[1:])
        except RenderError as e:
            print(f"render: {e}", file=sys.stderr)
            sys.exit(1)
