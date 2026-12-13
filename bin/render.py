#!/usr/bin/env python3
"""agentplane renderer: profile YAML -> agent config (ZeroClaw or pi) and gateway key lists.

Called by agentctl as `python3 -I /opt/agentplane/bin/render.py <command> ...`. It writes to stdout and
never touches Docker. Every value it substitutes is checked against a strict pattern first, so the
templates need no quoting or escaping.

  profile        <profile.yaml>                        shell assignments for agentctl (NETWORK=... etc.)
  agent-config   <template> <profile.yaml> <name> <token-file> <telegram-id>   (kind: zeroclaw)
  pi-models      <profile.yaml> <token-file>          pi's models.json                (kind: pi)
  gateway        <template> <agents-dir> <profiles-dir>
"""
import json
import re
import sys
from pathlib import Path

import yaml

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
TOKEN_RE = re.compile(r"^[0-9a-f]{64}$")
MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,63}$")
MEMORY_RE = re.compile(r"^[1-9][0-9]{0,4}[mg]$")
TELEGRAM_ID_RE = re.compile(r"^[1-9][0-9]{4,19}$")
CLAUDE_TOOL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,40}$")
CLAUDE_BLOCK_RE = re.compile(r"^# @CLAUDE_CODE_BEGIN@\n.*?^# @CLAUDE_CODE_END@\n", re.S | re.M)
PRICE_RE = re.compile(r"^(0|[1-9][0-9]{0,3})(\.[0-9]{1,6})?$")
# Model prices (ADR 0015), next to the gateway template: /opt/agentplane/gateway/model-catalog.json.
CATALOG = Path(__file__).resolve().parent.parent / "gateway" / "model-catalog.json"
# The gateway's OpenCode Go route is provider: openAI, which the cost catalog knows as `openai`.
GO_PROVIDER = "openai"
RATE_FIELDS = ("input", "cacheRead", "output")


def die(msg):
    print(f"render: {msg}", file=sys.stderr)
    sys.exit(1)


def check(pattern, value, what):
    if not isinstance(value, str) or not pattern.match(value):
        die(f"invalid {what}: {value!r}")
    return value


def load_catalog():
    """The model price catalog: {"providers": {...}}, checked field by field."""
    try:
        c = json.loads(CATALOG.read_text())
    except (OSError, ValueError) as e:
        die(f"{CATALOG}: {e}")
    providers = c.get("providers") if isinstance(c, dict) else None
    if not isinstance(providers, dict):
        die(f"{CATALOG}: no providers mapping")
    for prov, pv in providers.items():
        check(MODEL_RE, prov, f"{CATALOG}: provider id")
        models = pv.get("models") if isinstance(pv, dict) and set(pv) == {"models"} else None
        if not isinstance(models, dict):
            die(f"{CATALOG}: providers.{prov} must hold only a models mapping")
        for model, mv in models.items():
            check(MODEL_RE, model, f"{CATALOG}: model id under {prov}")
            rates = mv.get("rates") if isinstance(mv, dict) and set(mv) == {"rates"} else None
            if not isinstance(rates, dict) or set(rates) != set(RATE_FIELDS):
                die(f"{CATALOG}: {prov}/{model} must have rates with exactly {', '.join(RATE_FIELDS)}")
            for f in RATE_FIELDS:
                check(PRICE_RE, rates[f], f"{CATALOG}: {prov}/{model} rates.{f} (a decimal string)")
    return {"providers": providers}


def load_profile(path):
    path = Path(path)
    try:
        p = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as e:
        die(f"{path}: {e}")
    if not isinstance(p, dict):
        die(f"{path}: not a mapping")
    where = path.name

    kind = p.get("kind", "zeroclaw")
    if kind not in ("zeroclaw", "pi"):
        die(f"{where}: kind must be zeroclaw or pi, not {kind!r}")
    network = p.get("network")
    if network not in ("web", "sealed"):
        die(f"{where}: network must be web or sealed, not {network!r}")
    memory = check(MEMORY_RE, p.get("memory"), f"{where}: memory")
    pids = p.get("pids")
    if not isinstance(pids, int) or not 16 <= pids <= 4096:
        die(f"{where}: pids must be an integer from 16 to 4096")
    model = check(MODEL_RE, (p.get("models") or {}).get("model"), f"{where}: models.model")
    # ADR 0015: a daily USD budget (the guard), and a token budget as the backstop in case pricing fails.
    budget = p.get("budget") or {}
    usd = budget.get("usd_per_day")
    if isinstance(usd, bool) or not isinstance(usd, (int, float)) or not 0 < usd <= 1000:
        die(f"{where}: budget.usd_per_day must be a number above 0, at most 1000")
    tokens = budget.get("tokens_per_day")
    if isinstance(tokens, bool) or not isinstance(tokens, int) or not 0 < tokens <= 10**10:
        die(f"{where}: budget.tokens_per_day must be a positive integer, at most 10^10")
    # A USD budget charges nothing for a model the catalog can't price, so every profile's model must be in it.
    if model not in load_catalog()["providers"].get(GO_PROVIDER, {}).get("models", {}):
        die(f"{where}: model {model} has no price in {CATALOG} (provider {GO_PROVIDER}); add it (ADR 0015)")

    claude = p.get("claude_code") or {}
    if claude.get("enabled"):
        # ADR 0009: the image doesn't install Claude Code yet (versions.env CLAUDE_CODE_VERSION is empty).
        die(f"{where}: claude_code.enabled needs Claude Code in the agent image, which isn't built yet "
            "(ADR 0009 TODO); set it to false")
    claude_tools = [check(CLAUDE_TOOL_RE, t, f"{where}: claude_code.allowed_tools entry")
                    for t in claude.get("allowed_tools") or []]

    if p.get("mcp_tools"):
        # No MCP backends exist on the gateway yet, and the CEL variable for per-agent MCP rules is
        # unconfirmed (gateway/config.template.yaml TODO).
        die(f"{where}: mcp_tools needs MCP backends on the gateway, which aren't built yet; "
            "profiles that need them can't be spawned")

    return {
        "kind": kind, "network": network, "memory": memory, "pids": pids, "model": model,
        "usd_per_day": usd, "tokens_per_day": tokens,
        "claude": bool(claude.get("enabled")), "claude_tools": claude_tools,
    }


def cmd_profile(path):
    p = load_profile(path)
    # Values are already pattern-checked; agentctl evals these lines.
    print(f"P_KIND={p['kind']}\nP_NETWORK={p['network']}\nP_MEMORY={p['memory']}\nP_PIDS={p['pids']}\nP_MODEL={p['model']}")


def substitute(text, values):
    for key, val in values.items():
        text = text.replace("${" + key + "}", val)
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    left = re.findall(r"\$\{[A-Z_]+\}", code)
    if left:
        die(f"unrendered placeholders: {sorted(set(left))}")
    return text


def read_token(path):
    try:
        return check(TOKEN_RE, Path(path).read_text().strip(), f"token in {path}")
    except OSError as e:
        die(str(e))


def cmd_agent_config(template, profile_path, name, token_file, telegram_id):
    p = load_profile(profile_path)
    if p["kind"] != "zeroclaw":
        die(f"{profile_path}: agent-config needs a kind: zeroclaw profile")
    check(NAME_RE, name, "agent name")
    check(TELEGRAM_ID_RE, telegram_id, "TELEGRAM_USER_ID (site.env)")
    text = Path(template).read_text()
    if p["claude"]:
        text = text.replace("# @CLAUDE_CODE_BEGIN@\n", "").replace("# @CLAUDE_CODE_END@\n", "")
    else:
        text, n = CLAUDE_BLOCK_RE.subn("", text)
        if n != 1:
            die(f"{template}: expected one @CLAUDE_CODE_BEGIN@/@CLAUDE_CODE_END@ block, found {n}")
    sys.stdout.write(substitute(text, {
        "AGENT_NAME": name,
        "AGENT_TOKEN": read_token(token_file),
        "TELEGRAM_USER_ID": telegram_id,
        "MODEL": p["model"],
        "CLAUDE_ALLOWED_TOOLS": json.dumps(p["claude_tools"]),
    }))


def cmd_pi_models(profile_path, token_file):
    p = load_profile(profile_path)
    if p["kind"] != "pi":
        die(f"{profile_path}: pi-models needs a kind: pi profile")
    # pi's built-in opencode-go provider with only the base URL changed: pi keeps sending its own
    # per-conversation x-opencode-session for this provider id (ADR 0012). The key is the agent's gateway
    # token (a 64-hex literal, so pi's "$NAME" and "!command" key forms can't trigger).
    models = {"providers": {"opencode-go": {"baseUrl": "http://gateway:4000/v1",
                                            "apiKey": read_token(token_file)}}}
    sys.stdout.write(json.dumps(models, indent=2) + "\n")


def cmd_gateway(template, agents_dir, profiles_dir):
    llm_keys, mcp_keys = [], []
    for d in sorted(Path(agents_dir).iterdir()):
        token_file, profile_file = d / "token", d / "profile"
        # A directory with no token is a kept workspace (destroy --keep-workspace) or a failed spawn.
        if not d.is_dir() or not token_file.exists():
            continue
        name = check(NAME_RE, d.name, "agent directory name")
        profile = check(NAME_RE, profile_file.read_text().strip(), f"profile in {profile_file}")
        p = load_profile(Path(profiles_dir) / f"{profile}.yaml")
        token = read_token(token_file)
        models = [p["model"]] + (["claude-*"] if p["claude"] else [])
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
    lines = Path(template).read_text().splitlines(keepends=True)
    # JSON is valid YAML flow syntax, so this needs no YAML quoting rules. Comment lines may mention the
    # placeholders; only code lines are substituted, and each placeholder must appear on exactly one.
    for placeholder, value in (("@AGENT_LLM_KEYS@", llm_keys), ("@AGENT_MCP_KEYS@", mcp_keys),
                               ("@MCP_RULES@", []), ("@MODEL_CATALOG@", [{"inline": load_catalog()}])):
        hits = [i for i, line in enumerate(lines)
                if placeholder in line and not line.lstrip().startswith("#")]
        if len(hits) != 1:
            die(f"{template}: expected {placeholder} on one non-comment line, found {len(hits)}")
        lines[hits[0]] = lines[hits[0]].replace(placeholder, json.dumps(value, separators=(",", ":")))
    sys.stdout.write("".join(lines))


COMMANDS = {"profile": (cmd_profile, 1), "agent-config": (cmd_agent_config, 5),
            "pi-models": (cmd_pi_models, 2), "gateway": (cmd_gateway, 3)}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS or len(sys.argv) - 2 != COMMANDS[sys.argv[1]][1]:
        die(f"usage: render.py {{{'|'.join(COMMANDS)}}} ARGS (see the docstring)")
    fn, _ = COMMANDS[sys.argv[1]]
    fn(*sys.argv[2:])
