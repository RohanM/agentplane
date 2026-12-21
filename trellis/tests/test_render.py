"""bin/render.py: profile validation, config rendering, the model catalog and `ps` (ADR 0022)."""
import base64
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from support import PROFILES, REPO, RenderCase, token

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None

GOOD = {
    "kind": "pi", "network": "sealed", "memory": "1g", "pids": 512,
    "models": {"model": "deepseek-v4.1-flash"},
    "budget": {"usd_per_day": 5, "tokens_per_day": 200000000},
    "mcp_tools": [],
}


def variant(**changes):
    """GOOD with top-level keys changed; a value of ... deletes the key."""
    p = json.loads(json.dumps(GOOD))
    for k, v in changes.items():
        if v is ...:
            p.pop(k, None)
        else:
            p[k] = v
    return p


class Profiles(RenderCase):
    def profile(self, data, name="p.yaml"):
        text = data if isinstance(data, str) else yaml.safe_dump(data)
        return self.write(name, text)

    def test_every_repo_profile_loads(self):
        names = sorted(p.stem for p in PROFILES.glob("*.yaml"))
        self.assertTrue(names)
        for n in names:
            with self.subTest(profile=n):
                p = self.render.load_profile(PROFILES / f"{n}.yaml")
                self.assertIn(p["kind"], ("zeroclaw", "pi"))

    def test_profile_command_output(self):
        out = self.call(self.render.cmd_profile, PROFILES / "pi-claude.yaml")
        self.assertEqual(out.splitlines(), [
            "P_KIND=pi", "P_NETWORK=web", "P_MEMORY=2g", "P_PIDS=1024", "P_MODEL=deepseek-v4.1-flash",
            "P_CLAUDE_MODEL=claude-opus-5-5", "P_SKILLS=grilling grill-me deslop", "P_SUBAGENTS=4",
            "P_SPAWN=", "P_SPAWN_MAX=0", "P_CONTROL=", "P_NOTIFY=false", "P_GIT="])
        out = self.call(self.render.cmd_profile, PROFILES / "pi-lead.yaml")
        self.assertEqual(out.splitlines()[-5:], ["P_SPAWN=pi-dev pi-claude", "P_SPAWN_MAX=3", "P_CONTROL=",
                                                 "P_NOTIFY=true", "P_GIT=pergola=merge"])
        out = self.call(self.render.cmd_profile, PROFILES / "web.yaml")
        self.assertIn("P_KIND=zeroclaw", out)          # kind defaults to zeroclaw
        self.assertIn("P_CLAUDE_MODEL=\n", out + "\n")
        self.assertIn("P_SKILLS=\n", out + "\n")         # no skills key: none
        self.assertIn("P_SUBAGENTS=\n", out + "\n")      # zeroclaw: no pi subagents

    def test_good_variant_loads(self):
        p = self.render.load_profile(self.profile(GOOD))
        self.assertEqual((p["kind"], p["usd_per_day"], p["claude_model"]), ("pi", 5, ""))

    def test_bad_values(self):
        cases = {
            "kind": [("docker", "kind must be"), ("", "kind must be"), (None, "kind must be")],
            "network": [("host", "network must be"), (None, "network must be"), (...,  "network must be")],
            "memory": [("1G", "memory"), ("0m", "memory"), ("100000m", "memory"), (1024, "memory"),
                       ("1g; rm -rf /", "memory"), (..., "memory")],
            "pids": [(15, "pids"), (4097, "pids"), ("256", "pids"), (True, "pids"), (256.0, "pids"),
                     (..., "pids")],
        }
        for key, values in cases.items():
            for value, match in values:
                with self.subTest(key=key, value=value):
                    self.dies(self.render.load_profile, self.profile(variant(**{key: value})), match=match)

    def test_bad_model(self):
        for m in ["Kimi-K3", "../etc", "", "a" * 65, "model with space", "-x", 5, None]:
            with self.subTest(model=m):
                self.dies(self.render.load_profile,
                          self.profile(variant(models={"model": m})), match="models.model")
        self.dies(self.render.load_profile, self.profile(variant(models=...)), match="models.model")

    def test_skills(self):
        # ADR 0033: names from images/pi/skills/, in a list, pi only.
        p = self.render.load_profile(self.profile(variant(skills=["grilling", "grill-me"])))
        self.assertEqual(p["skills"], ["grilling", "grill-me"])
        for v in (None, []):
            self.assertEqual(self.render.load_profile(self.profile(variant(skills=v)))["skills"], [])
        cases = [
            ("grilling", "must be a list"),                 # a string would be iterated per character
            ({"grilling": True}, "must be a list"),
            (["no-such-skill"], "no skill"),
            (["../grilling"], "skills entry"), (["Grilling"], "skills entry"), (["a--b"], "skills entry"),
            (["-a"], "skills entry"), (["a b"], "skills entry"), ([""], "skills entry"), ([5], "skills entry"),
            (["a" * 65], "no skill"),
            (["README.md"], "skills entry"),
            (["grilling", "grilling"], "twice"),
        ]
        for value, match in cases:
            with self.subTest(skills=value):
                self.dies(self.render.load_profile, self.profile(variant(skills=value)), match=match)
        zc = variant(kind="zeroclaw", channel="telegram", skills=["grilling"])
        self.dies(self.render.load_profile, self.profile(zc), match="skills need kind pi")

    def test_subagents(self):
        self.assertEqual(self.render.load_profile(self.profile(GOOD))["subagents"], 4)   # pi's default
        for v in (1, 10):
            self.assertEqual(self.render.load_profile(self.profile(variant(subagents=v)))["subagents"], v)
        for v in (0, 11, -1, "4", 4.0, True, None):
            with self.subTest(subagents=v):
                self.dies(self.render.load_profile, self.profile(variant(subagents=v)), match="from 1 to 10")
        zc = variant(kind="zeroclaw", channel="telegram", subagents=2)
        self.dies(self.render.load_profile, self.profile(zc), match="subagents need kind pi")

    def test_unpriced_model(self):
        self.dies(self.render.load_profile, self.profile(variant(models={"model": "kimi-k3"})),
                  match="has no price")

    def test_budget_types(self):
        bad_usd = [0, -1, 1000.01, 1001, True, False, "5", None, [5]]
        for v in bad_usd:
            with self.subTest(usd=v):
                self.dies(self.render.load_profile,
                          self.profile(variant(budget={"usd_per_day": v, "tokens_per_day": 1000})),
                          match="usd_per_day")
        bad_tokens = [0, -5, 1.5, True, "100", 10**10 + 1, None]
        for v in bad_tokens:
            with self.subTest(tokens=v):
                self.dies(self.render.load_profile,
                          self.profile(variant(budget={"usd_per_day": 5, "tokens_per_day": v})),
                          match="tokens_per_day")
        self.dies(self.render.load_profile, self.profile(variant(budget=...)), match="usd_per_day")
        for usd in (0.01, 1000, 2.5):
            p = self.render.load_profile(self.profile(variant(budget={"usd_per_day": usd, "tokens_per_day": 1})))
            self.assertEqual(p["usd_per_day"], usd)
        p = self.render.load_profile(self.profile(variant(budget={"usd_per_day": 1, "tokens_per_day": 10**10})))
        self.assertEqual(p["tokens_per_day"], 10**10)

    def test_claude_enabled_must_be_a_boolean(self):
        # "false" (a quoted string) is truthy in Python and used to enable Claude Code.
        for v in ("false", "true", "no", 0, 1, [], {}):
            with self.subTest(enabled=v):
                self.dies(self.render.load_profile,
                          self.profile(variant(claude_code={"enabled": v, "model": "claude-opus-5-5"})),
                          match=r"^p\.yaml: claude_code\.enabled must be true or false")
        p = self.render.load_profile(self.profile(variant(claude_code={"enabled": False, "model": "claude-opus-5-5"})))
        self.assertEqual(p["claude_model"], "")
        p = self.render.load_profile(self.profile(variant(claude_code={"model": "claude-opus-5-5"})))
        self.assertEqual(p["claude_model"], "")                        # absent: disabled
        p = self.render.load_profile(self.profile(variant(claude_code={"enabled": True, "model": "claude-opus-5-5"})))
        self.assertEqual(p["claude_model"], "claude-opus-5-5")

    def test_sections_must_be_mappings(self):
        for key in ("budget", "models", "claude_code"):
            for v in ([1, 2], "x", 5, True):
                with self.subTest(key=key, value=v):
                    self.dies(self.render.load_profile, self.profile(variant(**{key: v})),
                              match=rf"^p\.yaml: {key} must be a mapping, not {type(v).__name__}")
        # null is an empty section, as an absent one
        self.render.load_profile(self.profile(variant(claude_code=None)))

    def test_claude_code_only_for_pi(self):
        cc = {"enabled": True, "model": "claude-opus-5-5"}
        self.dies(self.render.load_profile, self.profile(variant(kind="zeroclaw", claude_code=cc)),
                  match="only the pi image")
        self.dies(self.render.load_profile, self.profile(variant(kind=..., claude_code=cc)),
                  match="only the pi image")
        p = self.render.load_profile(self.profile(variant(claude_code=cc)))
        self.assertEqual(p["claude_model"], "claude-opus-5-5")
        # disabled: the model isn't needed or checked
        p = self.render.load_profile(self.profile(variant(kind="zeroclaw", channel="telegram",
                                                          claude_code={"enabled": False})))
        self.assertEqual(p["claude_model"], "")

    def test_claude_model(self):
        for m in ["gpt-5", "Claude-opus", "claude opus", None, ""]:
            with self.subTest(model=m):
                self.dies(self.render.load_profile,
                          self.profile(variant(claude_code={"enabled": True, "model": m})), match="claude_code.model")

    def test_channel(self):
        # ADR 0024: zeroclaw always has the Telegram channel; pi has none.
        for kind, channel, match in (("zeroclaw", None, "needs channel: telegram"),
                                     ("zeroclaw", "slack", "needs channel: telegram"),
                                     ("pi", "telegram", "kind pi has no channel")):
            with self.subTest(kind=kind, channel=channel):
                self.dies(self.render.load_profile, self.profile(variant(kind=kind, channel=channel)), match=match)
        self.dies(self.render.load_profile, self.profile(variant(kind=...)), match="needs channel: telegram")
        self.assertTrue(self.render.load_profile(self.profile(variant(kind="zeroclaw", channel="telegram")))["telegram"])
        self.assertFalse(self.render.load_profile(self.profile(GOOD))["telegram"])

    def test_unknown_keys_refused(self):
        # A typo, or a key nothing reads, fails at every level, naming the profile and the key.
        cases = [
            (variant(grant={"spawn": []}), r"^p\.yaml: unknown key grant \("),
            (variant(runtime="runsc", autonomy="full"), r"^p\.yaml: unknown keys autonomy, runtime \("),
            (variant(telegram_token="gateway"), "unknown key telegram_token"),
            (variant(tools={"builtin": ["shell"]}), "unknown key tools"),
            (variant(fetch_domains=[]), "unknown key fetch_domains"),
            (variant(models={"model": "deepseek-v4.1-flash", "provider": "opencode-go"}), "unknown key models.provider"),
            (variant(budget={"usd_per_day": 5, "tokens_per_day": 1, "usd_per_dya": 9}), "unknown key budget.usd_per_dya"),
            (variant(claude_code={"enabled": False, "allowed_tools": ["Read"]}), "unknown key claude_code.allowed_tools"),
            (variant(grant=1, budget={"usd_per_day": 5, "tokens_per_day": 1, "x": 1}), "unknown keys grant, budget.x"),
            ("kind: pi\n1: x\n", "unknown key 1 "),
        ]
        for data, match in cases:
            with self.subTest(data=data):
                self.dies(self.render.load_profile, self.profile(data), match=match)
        # the profile is named by its file
        self.dies(self.render.load_profile, self.profile(variant(grant=1), name="pi-x.yaml"), match=r"^pi-x\.yaml: ")

    def test_mcp_tools_refused(self):
        self.dies(self.render.load_profile, self.profile(variant(mcp_tools=["fetch"])), match="mcp_tools")
        self.render.load_profile(self.profile(variant(mcp_tools=...)))

    def test_not_a_mapping_or_bad_yaml(self):
        self.dies(self.render.load_profile, self.profile("- a\n- b\n"), match="not a mapping")
        self.dies(self.render.load_profile, self.profile("a: [\n"))
        self.dies(self.render.load_profile, self.tmp / "missing.yaml")
        # safe_load: no Python object tags
        self.dies(self.render.load_profile, self.profile("!!python/object/apply:os.system ['true']\n"))


class Grants(RenderCase):
    """ADR 0032: grants, and the static no-escalation check on grants.spawn."""

    def profile(self, name, **changes):
        return self.write(f"{name}.yaml", yaml.safe_dump(variant(**changes)))

    def test_grants_load(self):
        self.profile("child")
        g = self.render.load_profile(self.profile(
            "p", network="web", grants={"spawn": ["child"], "spawn_max": 2, "control": ["lead-*", "x"],
                                        "git": {"trellis": "push"}, "notify": True}))["grants"]
        self.assertEqual(g, {"spawn": ["child"], "spawn_max": 2, "control": ["lead-*", "x"],
                             "git": {"trellis": "push"}, "notify": True, "tendril": False})
        none = {"spawn": [], "spawn_max": 0, "control": [], "git": {}, "notify": False, "tendril": False}
        self.assertEqual(self.render.load_profile(self.profile("q"))["grants"], none)
        self.assertEqual(self.render.load_profile(self.profile("r", grants=None))["grants"], none)

    def test_bad_grants(self):
        self.profile("child")
        cases = [
            ([], "grants must be a mapping"),
            ({"spawn": "child", "spawn_max": 1}, "grants.spawn must be a list"),
            ({"spawn": ["child"]}, "grants.spawn needs grants.spawn_max"),
            ({"spawn": ["child"], "spawn_max": 0}, "spawn_max, an integer from 1 to 100"),
            ({"spawn": ["child"], "spawn_max": 101}, "spawn_max"),
            ({"spawn": ["child"], "spawn_max": True}, "spawn_max"),
            ({"spawn": ["child"], "spawn_max": "2"}, "spawn_max"),
            ({"spawn_max": 2}, "grants.spawn_max without grants.spawn"),
            ({"spawn": [], "spawn_max": 2}, "grants.spawn_max without grants.spawn"),
            ({"spawn": ["Child"], "spawn_max": 1}, "invalid .*grants.spawn entry"),
            ({"spawn": ["child", "child"], "spawn_max": 2}, "grants.spawn lists a name twice"),
            ({"spawn": ["ghost"], "spawn_max": 1}, "grants.spawn names ghost, which isn't a profile"),
            ({"control": "lead-*"}, "grants.control must be a list"),
            ({"control": ["*"]}, "grants.control entry"),
            ({"control": ["Lead-*"]}, "grants.control entry"),
            ({"control": ["a**"]}, "grants.control entry"),
            ({"control": ["a*b"]}, "grants.control entry"),
            ({"control": ["a" * 32]}, "grants.control entry"),
            ({"git": ["trellis"]}, "grants.git must be a mapping"),
            ({"git": {"trellis": "admin"}}, "grants.git.trellis must be read, push or merge"),
            ({"git": {"trellis": None}}, "must be read, push or merge"),
            ({"git": {"Owner/Repo": "read"}}, "grants.git repo"),
            ({"notify": "true"}, "grants.notify must be true or false"),
            ({"tendril": 1}, "grants.tendril must be true or false"),
            ({"message": ["owner"]}, "grants.message needs trellis's messages, which aren't built yet"),
            ({"triggers": True}, "grants.triggers needs trellis's triggers"),
            ({"spawns": ["child"]}, "unknown key grants.spawns"),
        ]
        for grants, match in cases:
            with self.subTest(grants=grants):
                self.dies(self.render.load_profile, self.profile("p", grants=grants), match=match)
        # ADR 0032 step 4: what an agent with a git grant gets is in the pi image only
        self.dies(self.render.load_profile, self.profile("z", kind="zeroclaw", channel="telegram", network="web",
                                                         grants={"git": {"trellis": "read"}}),
                  match="grants.git needs kind pi")

    def test_spawn_only_what_it_dominates(self):
        # The parent is GOOD (sealed, 1g, 512 pids, $5, no Claude, no grants) plus a spawn grant; the child
        # holds more on one dimension each time, which the refusal names.
        self.profile("leaf")
        spawner = {"spawn": ["leaf"], "spawn_max": 1}
        cases = [
            ({"network": "web"}, "network"),
            ({"claude_code": {"enabled": True, "model": "claude-opus-5-5"}}, "claude_code"),
            ({"kind": "zeroclaw", "channel": "telegram"}, "channel"),
            ({"memory": "2g"}, "memory"),
            ({"memory": "1025m"}, "memory"),
            ({"pids": 513}, "pids"),
            ({"budget": {"usd_per_day": 5.5, "tokens_per_day": 200000000}}, "budget.usd_per_day"),
            ({"budget": {"usd_per_day": 5, "tokens_per_day": 200000001}}, "budget.tokens_per_day"),
            ({"grants": spawner}, "grants.spawn"),
            ({"grants": {**spawner, "spawn_max": 2}}, "grants.spawn, grants.spawn_max"),
            ({"grants": {"control": ["x"]}}, "grants.control"),
            ({"grants": {"git": {"trellis": "read"}}}, "grants.git"),
            ({"grants": {"notify": True}}, "grants.notify"),
        ]
        for changes, dimensions in cases:
            with self.subTest(child=changes):
                self.profile("child", **changes)
                msg = self.dies(self.render.load_profile, self.profile("p", grants={"spawn": ["child"], "spawn_max": 1}))
                self.assertEqual(msg, f"p.yaml: grants.spawn names child, which holds more power than p on: "
                                      f"{dimensions} (ADR 0032: an agent spawns only profiles it dominates)")
        # Equal or less on every dimension passes; 1024m is 1g.
        for changes in ({}, {"memory": "1024m", "pids": 16}, {"budget": {"usd_per_day": 0.5, "tokens_per_day": 1}}):
            with self.subTest(child=changes):
                self.profile("child", **changes)
                self.render.load_profile(self.profile("p", grants={"spawn": ["child"], "spawn_max": 1}))

    def test_dominance_within_grants(self):
        # Sets compare by subset, git levels by order (read < push < merge, per repo), control patterns by
        # what they name (a prefix covers longer prefixes and the names under it).
        self.profile("leaf")
        cases = [
            ({"spawn": ["leaf"], "spawn_max": 2}, {"spawn": ["leaf"], "spawn_max": 2}, True),
            ({"spawn": ["leaf"], "spawn_max": 1}, {"spawn": ["leaf"], "spawn_max": 2}, False),
            ({"git": {"trellis": "merge"}}, {"git": {"trellis": "push"}}, True),
            ({"git": {"trellis": "push"}}, {"git": {"trellis": "merge"}}, False),
            ({"git": {"trellis": "merge"}}, {"git": {"other": "read"}}, False),
            ({"control": ["lead-*"]}, {"control": ["lead-impl-*", "lead-x", "lead-*"]}, True),
            ({"control": ["lead-x"]}, {"control": ["lead-*"]}, False),
            ({"control": ["lead-*"]}, {"control": ["leader"]}, False),
            ({"notify": True}, {"notify": True}, True),
        ]
        for parent, child, ok in cases:
            with self.subTest(parent=parent, child=child):
                self.profile("child", grants=child)
                spawn = {"spawn": ["child"] + parent.get("spawn", []), "spawn_max": max(parent.get("spawn_max", 0), 1)}
                p = self.profile("p", grants={**parent, **spawn})
                if ok:
                    self.render.load_profile(p)
                else:
                    self.dies(self.render.load_profile, p, match="holds more power than p on: grants")

    def test_spawn_cycles_refused(self):
        def spawns(*names):
            return {"spawn": list(names), "spawn_max": 1}
        self.profile("a", grants=spawns("a"))
        self.dies(self.render.load_profile, self.tmp / "a.yaml", match=r"grants.spawn makes a cycle: a -> a \(")
        self.profile("a", grants=spawns("b"))
        self.profile("b", grants=spawns("a"))   # a and b dominate each other: only the cycle check stops them
        self.dies(self.render.load_profile, self.tmp / "a.yaml", match="cycle: a -> b -> a")
        self.profile("b", grants=spawns("c"))
        self.profile("c", grants=spawns("a"))
        for start, chain in (("a", "a -> b -> c -> a"), ("c", "c -> a -> b -> c")):
            with self.subTest(start=start):
                self.dies(self.render.load_profile, self.tmp / f"{start}.yaml", match=chain)
        # A deeper tree without a cycle is fine: A spawns B spawns C, and A lists C too (spawn: subset).
        self.profile("c")
        self.profile("b", grants=spawns("c"))
        self.profile("a", grants={"spawn": ["b", "c"], "spawn_max": 1})
        self.render.load_profile(self.tmp / "a.yaml")

    def test_dominates_command(self):
        self.call(self.render.cmd_dominates, PROFILES / "pi-lead.yaml", PROFILES / "pi-claude.yaml")
        self.call(self.render.cmd_dominates, PROFILES / "pi-web.yaml", PROFILES / "pi-web.yaml")
        self.dies(self.render.cmd_dominates, PROFILES / "pi-claude.yaml", PROFILES / "pi-lead.yaml",
                  match=r"^profile pi-lead holds more power than pi-claude on: grants.spawn, grants.spawn_max, "
                        r"grants.git, grants.notify$")
        self.dies(self.render.cmd_dominates, PROFILES / "pi-sealed.yaml", PROFILES / "pi-web.yaml", match="network")


class AgentConfig(RenderCase):
    TEMPLATE = REPO / "profiles" / "templates" / "web.config.toml"

    def setUp(self):
        super().setUp()
        self.tok = token()
        self.tf = self.write("token", self.tok + "\n")

    def render_web(self, profile=PROFILES / "web.yaml", name="assistant", template=None, tg="123456789"):
        return self.call(self.render.cmd_agent_config, template or self.TEMPLATE, profile, name, self.tf, tg)

    def test_web_and_sealed_templates(self):
        for net in ("web", "sealed"):
            with self.subTest(template=net):
                out = self.render_web(template=REPO / "profiles" / "templates" / f"{net}.config.toml")
                code = "\n".join(l for l in out.splitlines() if not l.lstrip().startswith("#"))
                self.assertNotRegex(code, r"\$\{[A-Z_]+\}")
                self.assertIn(f'api_key = "{self.tok}"', out)
                self.assertIn("[agents.assistant]", out)
                self.assertIn('external_peers = ["123456789"]', out)
                self.assertIn('model = "deepseek-v4.1-flash"', out)
                self.assertIn(f'api_base_url = "http://assistant:{self.tok}@gateway:4100"', out)   # ADR 0024
                self.assertNotIn("[claude_code]", code)   # ZeroClaw has no Claude Code tool (ADR 0017)
                if tomllib:
                    cfg = tomllib.loads(out)
                    self.assertEqual(cfg["providers"]["models"]["custom"]["opencode-go"]["api_key"], self.tok)

    def test_bad_inputs(self):
        self.dies(self.render.cmd_agent_config, self.TEMPLATE, PROFILES / "web.yaml", "Bad", self.tf,
                  "123456789", match="agent name")
        self.dies(self.render.cmd_agent_config, self.TEMPLATE, PROFILES / "web.yaml", "a" * 32, self.tf,
                  "123456789", match="agent name")
        for tg in ("000000000", "12", "12345a", "123456789 ", ""):
            with self.subTest(telegram=tg):
                self.dies(self.render.cmd_agent_config, self.TEMPLATE, PROFILES / "web.yaml", "a", self.tf, tg,
                          match="TELEGRAM_USER_ID")
        self.dies(self.render.cmd_agent_config, self.TEMPLATE, PROFILES / "pi-web.yaml", "a", self.tf,
                  "123456789", match="kind: zeroclaw")

    def test_tokens(self):
        for bad in ("A" * 64, "a" * 63, "a" * 65, "g" * 64, "", token()[:32] + "\n" + token()[:32]):
            with self.subTest(token=bad):
                tf = self.write("bad-token", bad)
                self.dies(self.render.cmd_agent_config, self.TEMPLATE, PROFILES / "web.yaml", "a", tf,
                          "123456789", match="token")
        self.dies(self.render.read_token, self.tmp / "nope")

    def test_placeholders(self):
        t = self.write("t.toml", "# mentions ${UNKNOWN} in a comment\nname = \"${AGENT_NAME}\"\n")
        out = self.render_web(template=t)
        self.assertIn('name = "assistant"', out)
        self.assertIn("${UNKNOWN}", out)                 # comments may keep placeholders
        t2 = self.write("t2.toml", "key = \"${UNKNOWN}\"\n")
        self.dies(self.render.cmd_agent_config, t2, PROFILES / "web.yaml", "a", self.tf, "123456789",
                  match="unrendered placeholders")


class PiModels(RenderCase):
    def test_pi_models(self):
        tok = token()
        tf = self.write("token", tok + "\n")
        for prof in ("pi-web", "pi-sealed", "pi-claude"):
            with self.subTest(profile=prof):
                out = json.loads(self.call(self.render.cmd_pi_models, PROFILES / f"{prof}.yaml", tf))
                self.assertEqual(out, {"providers": {"opencode-go": {
                    "baseUrl": "http://gateway:4000/v1", "apiKey": tok}}})
        self.dies(self.render.cmd_pi_models, PROFILES / "web.yaml", tf, match="kind: pi")
        self.dies(self.render.cmd_pi_models, PROFILES / "pi-web.yaml", self.write("t2", "$OPENCODE_KEY"),
                  match="token")


class PiMcp(RenderCase):
    """ADR 0032: pi's mcp.json gives the broker's tools, through the gateway, to an agent with a broker grant."""

    def mcp(self, profile, tok):
        return json.loads(self.call(self.render.cmd_pi_mcp, profile, self.write("token", tok + "\n")))

    def test_pi_lead_gets_the_broker(self):
        tok = token()
        self.assertEqual(self.mcp(PROFILES / "pi-lead.yaml", tok), {"mcpServers": {"trellis": {
            "url": "http://gateway:3000/mcp", "headers": {"Authorization": f"Bearer {tok}"},
            "exposure": "direct", "timeout": 900}}})

    def test_no_broker_grant_no_servers(self):
        for prof in ("pi-web", "pi-sealed", "pi-claude", "pi-dev"):
            with self.subTest(profile=prof):
                self.assertEqual(self.mcp(PROFILES / f"{prof}.yaml", token()), {"mcpServers": {}})

    def test_which_grants_the_broker_serves(self):
        self.write("child.yaml", yaml.safe_dump(variant()))
        for grants, served in (({"spawn": ["child"], "spawn_max": 1}, True), ({"control": ["x-*"]}, True),
                               ({"notify": True}, True), ({"notify": False}, False), ({"tendril": True}, True),
                               ({"git": {"trellis": "merge"}}, False), ({}, False)):
            with self.subTest(grants=grants):
                p = self.write("p.yaml", yaml.safe_dump(variant(grants=grants)))
                self.assertEqual("trellis" in self.mcp(p, token())["mcpServers"], served)

    def test_refusals(self):
        self.dies(self.render.cmd_pi_mcp, PROFILES / "web.yaml", self.write("t", token()), match="kind: pi")
        # A token that isn't 64 hex could carry pi's ${NAME} or !command header forms.
        for bad in ("${HOME}", "!cat /etc/passwd", token()[:63]):
            with self.subTest(token=bad):
                self.dies(self.render.cmd_pi_mcp, PROFILES / "pi-lead.yaml", self.write("t", bad), match="token")


class Gateway(RenderCase):
    TEMPLATE = REPO / "gateway" / "config.template.yaml"
    NOTIFY_KEY = token(99)

    REPOS = "trellis=Acme/agent.plane pergola=Acme/agent.plane tools=acme/tools"   # pergola: the real profiles' repo

    def notify_args(self, chat_id="123456789", claude="yes", subnet="172.30.30.0/24", repos=REPOS, tendril=""):
        """cmd_gateway's last six arguments: trellis's notify key file and the site's Telegram ID (ADR 0029),
        whether the gateway has the Claude token (ADR 0034), the site's NET_MCP_SUBNET and GITHUB_REPOS
        (ADR 0032), and its TENDRIL_USER (ADR 0039)."""
        f = self.tmp / "notify_key"
        if not f.exists():
            f.write_text(self.NOTIFY_KEY)
        return f, chat_id, claude, subnet, repos, tendril

    def agent(self, name, profile, tok=None, token_file=True):
        d = self.tmp / "agents" / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "profile").write_text(profile + "\n")
        if token_file:
            (d / "token").write_text((tok or token()) + "\n")
        return d

    def gateway(self, template=None):
        (self.tmp / "agents").mkdir(exist_ok=True)
        out = self.call(self.render.cmd_gateway, template or self.TEMPLATE, self.tmp / "agents", PROFILES,
                        *self.notify_args())
        return out, yaml.safe_load(out)

    def test_no_agents(self):
        _, cfg = self.gateway()
        self.assertEqual(cfg["llm"]["policies"]["apiKey"]["keys"], [])
        self.assertEqual(cfg["mcp"]["policies"]["apiKey"]["keys"], [])
        # ADR 0024: never [] (allow-all in agentgateway), always the never-matching allow rule; then the
        # broker's tools (ADR 0032), whatever agents exist
        self.assertEqual(cfg["mcp"]["policies"]["mcpAuthorization"]["rules"], ["false", 'mcp.tool.target == "broker"'])
        self.assertEqual(cfg["gateways"]["telegram"]["apiKey"]["keys"], [])
        self.assertEqual(cfg["config"]["modelCatalog"], [{"inline": self.render.load_catalog()}])

    def test_notify_listener_and_route(self):
        # ADR 0029: trellis's key only, on its own listener; the route pins the chat and the method
        _, cfg = self.gateway()
        n = cfg["gateways"]["notify"]
        self.assertEqual(n["port"], 4101)
        self.assertEqual(n["apiKey"]["mode"], "strict")
        self.assertEqual(n["apiKey"]["keys"], [{"key": self.NOTIFY_KEY, "metadata": {"user": "trellis-notify"}}])
        self.assertNotIn(self.NOTIFY_KEY, yaml.safe_dump(cfg["gateways"]["telegram"]))
        route = [r for r in cfg["routes"] if r["name"] == "notify"]
        self.assertEqual(len(route), 1)
        r = route[0]
        self.assertEqual(r["gateways"], ["notify"])
        self.assertEqual(r["matches"], [{"path": {"exact": "/sendMessage"}, "method": "POST"}])
        rule, = r["policies"]["authorization"]["rules"]
        self.assertIn("json(request.body).chat_id == 123456789 &&", rule)
        self.assertIn("size(json(request.body)) == 2", rule)
        self.assertEqual(r["policies"]["urlRewrite"]["path"], {"full": "/bot$TELEGRAM_BOT_TOKEN/sendMessage"})
        # no other route uses the notify listener, and the notify route nothing else
        self.assertEqual([x["name"] for x in cfg["routes"] if "notify" in x["gateways"]], ["notify"])

    def test_notify_args_checked(self):
        (self.tmp / "agents").mkdir()
        for chat_id in ("", "12", "-123456789", "1e9", "9007199254740992", "123456789 || true"):
            with self.subTest(chat_id=chat_id):
                self.dies(self.render.cmd_gateway, self.TEMPLATE, self.tmp / "agents", PROFILES,
                          *self.notify_args(chat_id), match="TELEGRAM_USER_ID")
        for bad in ("", "x" * 64, self.NOTIFY_KEY[:-1]):
            with self.subTest(key=bad):
                self.write("bad_key", bad)
                self.dies(self.render.cmd_gateway, self.TEMPLATE, self.tmp / "agents", PROFILES,
                          self.tmp / "bad_key", "123456789", "yes", "172.30.30.0/24", self.REPOS, "", match="token")
        self.dies(self.render.cmd_gateway, self.TEMPLATE, self.tmp / "agents", PROFILES, self.tmp / "nope",
                  "123456789", "yes", "172.30.30.0/24", self.REPOS, "")

    def test_keys_models_and_budgets_per_profile(self):
        toks = {n: token(i + 1) for i, n in enumerate(("aa", "bb", "cc", "dd"))}
        self.agent("aa", "pi-claude", toks["aa"])
        self.agent("bb", "web", toks["bb"])
        self.agent("cc", "pi-sealed", toks["cc"])
        self.agent("dd", "pi-web", toks["dd"])
        self.agent("kept", "web", token_file=False)          # destroy --keep-workspace: skipped
        (self.tmp / "agents" / "stray-file").write_text("x")  # not a directory: skipped
        text, cfg = self.gateway()
        keys = {k["metadata"]["name"]: k for k in cfg["llm"]["policies"]["apiKey"]["keys"]}
        self.assertEqual(sorted(keys), ["aa", "bb", "cc", "dd"])
        for name, k in keys.items():
            prof = yaml.safe_load((PROFILES / f"{(self.tmp / 'agents' / name / 'profile').read_text().strip()}.yaml").read_text())
            with self.subTest(agent=name):
                self.assertEqual(k["key"], toks[name])
                self.assertEqual(k["metadata"], {"name": name, "user": name, "tags": {}})
                want = [prof["models"]["model"]] + (["claude-*"] if (prof.get("claude_code") or {}).get("enabled") else [])
                self.assertEqual(k["allowedModels"], want)
                self.assertEqual(k["budgets"], [
                    {"name": "usd-24h", "limit": {"unit": "USD", "amount": prof["budget"]["usd_per_day"]},
                     "window": {"rolling": "24h"}, "onBudgetExceeded": "Block"},
                    {"name": "tokens-24h", "limit": {"unit": "Tokens", "amount": prof["budget"]["tokens_per_day"]},
                     "window": {"rolling": "24h"}, "onBudgetExceeded": "Block"}])
        self.assertEqual(keys["aa"]["allowedModels"], ["deepseek-v4.1-flash", "claude-*"])
        self.assertEqual(cfg["mcp"]["policies"]["mcpAuthorization"]["rules"], ["false", 'mcp.tool.target == "broker"'])
        # only the telegram-channel (zeroclaw) agent gets a Telegram key: base64(name:token), ADR 0024
        self.assertEqual(cfg["gateways"]["telegram"]["apiKey"]["keys"], [
            {"key": base64.b64encode(f"bb:{toks['bb']}".encode()).decode(), "metadata": {"user": "bb"}}])
        self.assertEqual(cfg["gateways"]["telegram"]["apiKey"]["mode"], "strict")
        mcp = cfg["mcp"]["policies"]["apiKey"]["keys"]
        self.assertEqual(mcp, [{"key": toks[n], "metadata": {"user": n}} for n in ("aa", "bb", "cc", "dd")])
        # comments keep the placeholder names; no code line does
        for line in text.splitlines():
            if not line.lstrip().startswith("#"):
                self.assertNotRegex(line, r"@[A-Z_]+@")

    def test_broker_target(self):
        # ADR 0032: the one MCP target without Tendril; the gateway names the caller in a header it sets from the
        # key. ADR 0039: failOpen and prefixed tool names, with one target or two.
        self.agent("aa", "pi-web")
        _, cfg = self.gateway()
        self.assertEqual((cfg["mcp"]["failureMode"], cfg["mcp"]["prefixMode"]), ("failOpen", "always"))
        target, = cfg["mcp"]["targets"]
        self.assertEqual(target["name"], "broker")
        self.assertEqual(target["mcp"], {"host": "http://172.30.30.1:3100/mcp"})
        self.assertEqual(target["policies"], {"transformations": {"request": {"set": {"x-trellis-agent": "apiKey.user"}}},
                                              "http": {"requestTimeout": "900s"}})
        out = self.call(self.render.cmd_gateway, self.TEMPLATE, self.tmp / "agents", PROFILES,
                        *self.notify_args(subnet="10.20.0.0/16"))
        self.assertEqual(yaml.safe_load(out)["mcp"]["targets"][0]["mcp"]["host"], "http://10.20.0.1:3100/mcp")
        for bad in ("", "172.30.30.1/24", "172.30.30.0/31", "fd00::/64", "172.30.30.0/24 # x", "x"):
            with self.subTest(subnet=bad):
                self.dies(self.render.cmd_gateway, self.TEMPLATE, self.tmp / "agents", PROFILES,
                          *self.notify_args(subnet=bad), match="NET_MCP_SUBNET")

    def test_tendril_target(self):
        # ADR 0039: with TENDRIL_USER, a second target on port 3101, a short timeout, and an allow rule per agent
        # whose profile has grants.tendril; without it, nothing of Tendril's at all
        self.write("gardener.yaml", yaml.safe_dump(variant(grants={"tendril": True})))
        profiles = self.tmp / "profiles"
        profiles.mkdir()
        for f in [*PROFILES.glob("*.yaml"), self.tmp / "gardener.yaml"]:
            (profiles / f.name).write_text(f.read_text())
        self.agent("aa", "pi-web")
        self.agent("gg", "gardener")
        without = self.call(self.render.cmd_gateway, self.TEMPLATE, self.tmp / "agents", profiles, *self.notify_args())
        self.assertNotIn("tendril", "\n".join(l for l in without.splitlines() if not l.lstrip().startswith("#")))
        cfg = yaml.safe_load(self.call(self.render.cmd_gateway, self.TEMPLATE, self.tmp / "agents", profiles,
                                       *self.notify_args(tendril="tendril")))
        broker, tendril = cfg["mcp"]["targets"]
        self.assertEqual(broker, yaml.safe_load(without)["mcp"]["targets"][0])
        self.assertEqual(tendril, {"name": "tendril", "mcp": {"host": "http://172.30.30.1:3101/mcp"}, "policies": {
            "transformations": {"request": {"set": {"x-trellis-agent": "apiKey.user"}}},
            "http": {"requestTimeout": "10s"}}})
        self.assertEqual(cfg["mcp"]["policies"]["mcpAuthorization"]["rules"],
                         ["false", 'mcp.tool.target == "broker"', 'apiKey.user == "gg" && mcp.tool.target == "tendril"'])
        for bad in ("Tendril", "x y", "a" * 33, "-x", 'x"'):
            with self.subTest(user=bad):
                self.dies(self.render.cmd_gateway, self.TEMPLATE, self.tmp / "agents", profiles,
                          *self.notify_args(tendril=bad), match="TENDRIL_USER")

    def claude_route(self, cfg):
        route, = [m for m in cfg["llm"]["models"] if m["name"] == "claude-*"]
        return route

    def test_claude_token_in_the_gateway(self):
        # ADR 0034: the gateway sets Authorization from the file trellis mounts; only claude-cli may use it
        self.agent("cl", "pi-claude")
        self.agent("go", "pi-web")
        cfg, err = self.gateway_warnings()
        self.assertEqual(err, "")
        r = self.claude_route(cfg)
        self.assertEqual(r["auth"], {"key": {"value": {"file": "/run/secrets/claude_oauth_token"},
                                             "location": {"header": {"name": "authorization", "prefix": "Bearer "}}}})
        self.assertEqual(r["requestHeaders"], {"remove": ["x-trellis-token"]})
        self.assertEqual(r["authorization"]["rules"],
                         ['"user-agent" in request.headers && request.headers["user-agent"].startsWith("claude-cli/")'])
        keys = {k["metadata"]["name"]: k["allowedModels"] for k in cfg["llm"]["policies"]["apiKey"]["keys"]}
        self.assertEqual(keys, {"cl": ["deepseek-v4.1-flash", "claude-*"], "go": ["deepseek-v4.1-flash"]})

    def test_no_claude_token_no_claude_keys(self):
        # Fail closed for Claude only: no auth (the gateway would refuse a missing file), no key allowed
        # claude-*, and a warning that names the agents it affects.
        self.agent("cl", "pi-claude")
        self.agent("go", "pi-web")
        cfg, err = self.gateway_warnings(claude="no")
        self.assertIsNone(self.claude_route(cfg)["auth"])
        keys = {k["metadata"]["name"]: k["allowedModels"] for k in cfg["llm"]["policies"]["apiKey"]["keys"]}
        self.assertEqual(keys, {"cl": ["deepseek-v4.1-flash"], "go": ["deepseek-v4.1-flash"]})
        self.assertRegex(err, r"^render: warning: no Claude token for the gateway: agents cl are left off")
        shutil.rmtree(self.tmp / "agents" / "cl")   # no Claude agent: nothing to warn about
        self.assertEqual(self.gateway_warnings(claude="no")[1], "")
        for bad in ("", "true", "1", "/etc/trellis/secrets/claude/operator.oauth_token"):
            with self.subTest(claude=bad):
                self.dies(self.render.cmd_gateway, self.TEMPLATE, self.tmp / "agents", PROFILES,
                          *self.notify_args(claude=bad), match="claude-token must be yes or no")

    def test_bad_profile_yaml_dies(self):
        # A profile that exists but doesn't validate is the repo's error: the whole render stops.
        profiles = self.tmp / "profiles"
        profiles.mkdir()
        (profiles / "bad.yaml").write_text(yaml.safe_dump(variant(mcp_tools=["fetch"])))
        self.agent("ok", "bad")
        self.dies(self.render.cmd_gateway, self.TEMPLATE, self.tmp / "agents", profiles, *self.notify_args(),
                  match="mcp_tools")

    def gateway_warnings(self, claude="yes"):
        """Render the gateway config; return (config, stderr)."""
        (self.tmp / "agents").mkdir(exist_ok=True)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.render.cmd_gateway(self.TEMPLATE, self.tmp / "agents", PROFILES, *self.notify_args(claude=claude))
        return yaml.safe_load(out.getvalue()), err.getvalue()

    def test_unusable_agent_dirs_fail_closed_per_agent(self):
        # Review F12: an agent directory whose own files can't be used is skipped with a warning and its
        # key left off the gateway (fail closed for that agent); the other agents' keys still render.
        cases = [("Bad", "web", None, "not a valid agent name"),
                 ("ok", "../web", None, "invalid profile name"),
                 ("ok", "nosuch", None, "profile nosuch no longer exists"),
                 ("ok", "web", "A" * 64, "doesn't hold a valid token"),
                 ("ok", None, None, "No such file or directory")]
        for name, prof, tok, match in cases:
            with self.subTest(name=name, profile=prof):
                shutil.rmtree(self.tmp / "agents", ignore_errors=True)
                good = token(7)
                self.agent("good", "pi-web", good)
                bad_tok = tok or token(8)
                d = self.agent(name, prof or "web", bad_tok)
                if prof is None:
                    (d / "profile").unlink()
                cfg, err = self.gateway_warnings()
                self.assertRegex(err, r"^render: skipping .*" + match)   # trellis resume refuses on this prefix
                self.assertIn("left off the gateway", err)
                for section in (cfg["llm"]["policies"]["apiKey"]["keys"], cfg["mcp"]["policies"]["apiKey"]["keys"]):
                    self.assertEqual([k["key"] for k in section], [good])
                self.assertEqual(cfg["gateways"]["telegram"]["apiKey"]["keys"], [])
                self.assertNotIn(bad_tok, yaml.safe_dump(cfg))

    @unittest.skipIf(os.geteuid() == 0, "root reads any file")
    def test_unreadable_token_skipped(self):
        d = self.agent("ok", "web", token(9))
        (d / "token").chmod(0)
        self.addCleanup((d / "token").chmod, 0o600)
        cfg, err = self.gateway_warnings()
        self.assertRegex(err, r"render: skipping agent ok: .*Permission denied")
        self.assertEqual(cfg["llm"]["policies"]["apiKey"]["keys"], [])

    def test_unreadable_agents_dir_dies(self):
        self.dies(self.render.cmd_gateway, self.TEMPLATE, self.tmp / "nonexistent", PROFILES, *self.notify_args(),
                  match=r"nonexistent: .*No such file")

    def test_second_telegram_agent_refused(self):
        self.agent("one", "web")
        self.agent("two", "web")
        self.agent("pi", "pi-web")
        self.dies(self.render.cmd_gateway, self.TEMPLATE, self.tmp / "agents", PROFILES, *self.notify_args(),
                  match=r"agents one, two all have the Telegram channel")
        # a kept workspace (no token) doesn't count
        (self.tmp / "agents" / "two" / "token").unlink()
        _, cfg = self.gateway()
        self.assertEqual([k["metadata"]["user"] for k in cfg["gateways"]["telegram"]["apiKey"]["keys"]], ["one"])

    def github(self, cfg):
        """The GitHub listener's keys by user, and its rules."""
        gw = cfg["gateways"]["github"]
        keys = {}
        for k in gw["apiKey"]["keys"]:
            keys.setdefault(k["metadata"]["user"], []).append(k["key"])
        return keys, gw["authorization"]["rules"]

    def git_profiles(self, **grants):
        """A profiles dir with PROFILES' profiles plus g-<name>, kind pi with grants.git = each value."""
        profiles = self.tmp / "profiles"
        if not profiles.exists():
            shutil.copytree(PROFILES, profiles)
        for name, git in grants.items():
            (profiles / f"g-{name}.yaml").write_text(yaml.safe_dump(variant(grants={"git": git})))
        return profiles

    def test_github_listener(self):
        # ADR 0032 step 4: TLS on 4200 with trellis's certificate; only agents with a git grant hold a key,
        # in both forms (gh's token, git's Basic x-access-token); deny-all first; one rule per agent and repo
        lead, other = token(1), token(2)
        self.agent("lead", "pi-lead", lead)
        self.agent("aa", "pi-web", other)
        _, cfg = self.gateway()
        gw = cfg["gateways"]["github"]
        self.assertEqual(gw["port"], 4200)
        self.assertEqual(gw["tls"], {"cert": "/data/tls/gateway.crt", "key": "/data/tls/gateway.key"})
        self.assertEqual(gw["apiKey"]["mode"], "strict")
        keys, rules = self.github(cfg)
        self.assertEqual(keys, {"lead": [base64.b64encode(f"x-access-token:{lead}".encode()).decode(), lead]})
        self.assertEqual(rules[0], "false")
        self.assertEqual(len(rules), 2)
        self.assertTrue(rules[1].startswith('apiKey.user == "lead" && !request.path.matches("/[.][.]?(/|$)") && ('))
        self.assertIn("(?i:Acme/agent[.]plane)", rules[1])
        for rule in rules:                                 # no escapes to get wrong between YAML, JSON and CEL
            self.assertNotIn("\\", rule)
        # the routes: git to github.com, REST to api.github.com without /api/v3, each with the gateway's file
        routes = {r["name"]: r for r in cfg["routes"] if "github" in r["gateways"]}
        self.assertEqual(sorted(routes), ["github-api", "github-git"])
        for r in routes.values():
            self.assertEqual(r["gateways"], ["github"])
        git, api = routes["github-git"], routes["github-api"]
        self.assertEqual(git["backends"], [{"host": "github.com:443", "policies": {"backendTLS": {}}}])
        self.assertEqual(api["backends"], [{"host": "api.github.com:443", "policies": {"backendTLS": {}}}])
        self.assertEqual(git["policies"]["backendAuth"]["key"], {
            "value": {"file": "/tmp/github/git_basic"}, "location": {"header": {"name": "authorization", "prefix": "Basic "}}})
        self.assertEqual(api["policies"]["backendAuth"]["key"], {
            "value": {"file": "/tmp/github/api_token"}, "location": {"header": {"name": "authorization", "prefix": "Bearer "}}})
        self.assertEqual(api["policies"]["urlRewrite"], {"authority": {"full": "api.github.com"}, "path": {"prefix": "/"}})
        self.assertEqual(api["matches"], [{"path": {"pathPrefix": "/api/v3/"}}])
        # no agent token on any other GitHub line, and no listener but github routes to GitHub
        self.assertEqual([r["name"] for r in cfg["routes"] if "github.com" in json.dumps(r)], ["github-git", "github-api"])

    def test_github_no_grants_is_deny_all(self):
        self.agent("aa", "pi-web")
        _, cfg = self.gateway()
        self.assertEqual(self.github(cfg), ({}, ["false"]))
        (self.tmp / "agents" / "aa" / "profile").write_text("pi-lead\n")
        cfg = yaml.safe_load(self.call(self.render.cmd_gateway, self.TEMPLATE, self.tmp / "agents", PROFILES,
                                       *self.notify_args(repos="pergola=acme/pergola")))
        self.assertEqual(len(self.github(cfg)[1]), 2)

    def test_github_rules_per_level(self):
        # Each level allows its requests and the levels' before it; the native test (test_gateway_validate
        # GitHubRoute) checks what the gateway does with them.
        profiles = self.git_profiles(r={"trellis": "read"}, p={"trellis": "push"},
                                     m={"trellis": "merge", "tools": "read"})
        for name in "rpm":
            self.agent(name, f"g-{name}", token(ord(name)))
        cfg = yaml.safe_load(self.call(self.render.cmd_gateway, self.TEMPLATE, self.tmp / "agents", profiles,
                                       *self.notify_args()))
        keys, rules = self.github(cfg)
        self.assertEqual(sorted(keys), ["m", "p", "r"])
        by = {}
        for rule in rules[1:]:
            by.setdefault(rule.split('"')[1], []).append(rule)
        self.assertEqual({n: len(r) for n, r in by.items()}, {"m": 2, "p": 1, "r": 1})
        read, push = by["r"][0], by["p"][0]
        merge, tools = sorted(by["m"], key=lambda r: "tools" in r)
        self.assertIn("git-upload-pack", read)
        self.assertIn('request.uri.matches("^[^?]*[?]service=git-upload-pack$")', read)
        for absent in ("git-receive-pack", '"POST" && request.path.matches("^/api/v3/', "PATCH", "PUT", "/merge"):
            self.assertNotIn(absent, read)
        self.assertIn("git-receive-pack", push)
        self.assertIn('request.method == "POST" && request.path.matches("^/api/v3/repos/(?i:Acme/agent[.]plane)/pulls$")', push)
        self.assertNotIn("/merge", push)
        self.assertIn('request.method == "PUT" && request.path.matches("^/api/v3/repos/(?i:Acme/agent[.]plane)/pulls/[0-9]+/merge$")', merge)
        self.assertTrue(read in tools.replace("acme/tools", "Acme/agent[.]plane").replace('"m"', '"r"'))
        self.assertNotIn("graphql", json.dumps(rules))

    def test_github_repos_checked(self):
        # The gateway leaves out a grant on a repo GITHUB_REPOS doesn't map, with a warning, and renders every
        # agent's other keys: one agent's grant can't block another's revocation. github-grants (spawn, recreate,
        # install.sh) refuses such a profile.
        profiles = self.git_profiles(x={"other": "read"}, y={"trellis": "push", "other": "read"})
        self.agent("x", "g-x", token(1))
        self.agent("y", "g-y", token(2))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.render.cmd_gateway(self.TEMPLATE, self.tmp / "agents", profiles, *self.notify_args())
        cfg = yaml.safe_load(out.getvalue())
        self.assertRegex(err.getvalue(), r"^render: warning: agent x's profile g-x grants git on other, which isn't "
                                         r"in GITHUB_REPOS")
        self.assertIn("agent y's profile g-y grants git on other", err.getvalue())
        self.assertNotIn("render: skipping", err.getvalue())
        self.assertEqual(sorted(k["metadata"]["name"] for k in cfg["llm"]["policies"]["apiKey"]["keys"]), ["x", "y"])
        keys, rules = self.github(cfg)
        self.assertEqual(sorted(set(keys)), ["y"])
        self.assertEqual(len(rules), 2)
        self.assertNotIn("acme/other", json.dumps(rules))
        self.call(self.render.cmd_github_grants, profiles / "g-y.yaml", "trellis=acme/trellis other=acme/other")
        self.call(self.render.cmd_github_grants, PROFILES / "pi-web.yaml", "")
        self.dies(self.render.cmd_github_grants, profiles / "g-x.yaml", self.REPOS,
                  match=r"^profile g-x grants git on other, which isn't in GITHUB_REPOS")
        self.dies(self.render.cmd_github_grants, PROFILES / "pi-lead.yaml", "",
                  match="grants git on pergola, which isn't in GITHUB_REPOS")
        for bad in ("trellis", "trellis=acme", "trellis=acme/", "Trellis=acme/x", "a=-acme/x",
                    "a=acme/x/y", "a=acme/..", "a=acme/.", "a=ac me/x", "a=acme/x a=acme/y", "a=acme/x;rm",
                    "a=acme/" + "x" * 101):
            with self.subTest(repos=bad):
                self.dies(self.render.github_repos, bad, match="GITHUB_REPOS")
        self.assertEqual(self.render.github_repos(" a=acme/x.y  b=Acme-2/_z \n"), {"a": "acme/x.y", "b": "Acme-2/_z"})

    def test_placeholder_rules(self):
        base = self.TEMPLATE.read_text()
        # each placeholder on exactly one non-comment line
        for ph in ("@AGENT_LLM_KEYS@", "@AGENT_MCP_KEYS@", "@MCP_RULES@", "@MODEL_CATALOG@", "@AGENT_TELEGRAM_KEYS@",
                   "@NOTIFY_KEYS@", "@NOTIFY_CHAT_ID@", "@CLAUDE_AUTH@", "@MCP_TARGETS@", "@GITHUB_KEYS@",
                   "@GITHUB_RULES@"):
            with self.subTest(placeholder=ph, case="missing"):
                t = self.write("t.yaml", "\n".join(l for l in base.splitlines()
                                                   if ph not in l or l.lstrip().startswith("#")) + "\n")
                self.dies(self.render.cmd_gateway, t, self.tmp, PROFILES, *self.notify_args(), match=ph)
            with self.subTest(placeholder=ph, case="twice"):
                t = self.write("t.yaml", base + f"extra: {ph}\n")
                self.dies(self.render.cmd_gateway, t, self.tmp, PROFILES, *self.notify_args(), match=ph)
            with self.subTest(placeholder=ph, case="extra comment"):
                t = self.write("t.yaml", base + f"  # see {ph}\n")
                out = self.call(self.render.cmd_gateway, t, self.tmp, PROFILES, *self.notify_args())
                self.assertTrue(out.endswith(f"  # see {ph}\n"))


class Catalog(RenderCase):
    def catalog(self, data):
        p = self.write("catalog.json", data if isinstance(data, str) else json.dumps(data))
        old = self.render.CATALOG
        self.render.CATALOG = p
        self.addCleanup(setattr, self.render, "CATALOG", old)

    @staticmethod
    def cat(rates=None, model="deepseek-v4.1-flash", provider="openai", extra_model=None, extra_prov=None):
        mv = {"rates": rates if rates is not None else {"input": "0.15", "cacheRead": "0.003", "output": "0.6"}}
        if extra_model:
            mv.update(extra_model)
        pv = {"models": {model: mv}}
        if extra_prov:
            pv.update(extra_prov)
        return {"providers": {provider: pv}}

    def test_repo_catalog(self):
        c = self.render.load_catalog()
        self.assertIn("deepseek-v4.1-flash", c["providers"]["openai"]["models"])
        self.assertNotIn("_comment", c)          # only providers are inlined into the gateway config

    def test_good(self):
        self.catalog(self.cat(rates={"input": "0", "cacheRead": "1234.123456", "output": "9999"}))
        self.render.load_catalog()

    def test_cache_write_rate_allowed(self):
        # Review F13: cacheWrite is an optional rate (agentgateway v1.8.1 prices cache writes with it).
        rates = {"input": "3", "cacheRead": "0.3", "output": "15", "cacheWrite": "3.75"}
        self.catalog(self.cat(rates=rates))
        self.assertEqual(self.render.load_catalog()["providers"]["openai"]["models"]["deepseek-v4.1-flash"]["rates"],
                         rates)

    def test_bad(self):
        r = {"input": "0.15", "cacheRead": "0.003", "output": "0.6"}
        cases = [
            ("not json", "{"),
            ("not a mapping", "[]"),
            ("no providers", {"x": 1}),
            ("providers a list", {"providers": []}),
            ("bad provider id", self.cat(provider="Open AI")),
            ("extra provider key", self.cat(extra_prov={"baseUrl": "x"})),
            ("bad model id", self.cat(model="../x")),
            ("extra model key", self.cat(extra_model={"tiers": []})),
            ("missing rate", self.cat(rates={"input": "1", "output": "1"})),
            ("extra rate", self.cat(rates={**r, "cacheWriteDetails": "1"})),
            ("unknown rate", self.cat(rates={**r, "cachewrite": "1"})),
            ("cacheWrite not a decimal string", self.cat(rates={**r, "cacheWrite": 1})),
            ("number not string", self.cat(rates={**r, "input": 0.15})),
            ("exponent", self.cat(rates={**r, "input": "1e3"})),
            ("negative", self.cat(rates={**r, "input": "-1"})),
            ("too big", self.cat(rates={**r, "input": "10000"})),
            ("too precise", self.cat(rates={**r, "input": "0.1234567"})),
            ("leading zero", self.cat(rates={**r, "input": "01"})),
        ]
        for what, data in cases:
            with self.subTest(case=what):
                self.catalog(data)
                self.dies(self.render.load_catalog)

    def test_profile_needs_priced_model(self):
        self.catalog(self.cat(model="kimi-k3"))
        self.dies(self.render.load_profile, PROFILES / "pi-web.yaml", match="has no price")


class Formatting(RenderCase):
    def test_helpers(self):
        r = self.render
        self.assertEqual([r.fmt_tokens(n) for n in (0, 999, 1000, 12345, 999999, 1500000, 250000000)],
                         ["0", "999", "1.0k", "12k", "1000k", "1.5M", "250M"])
        self.assertEqual([r.fmt_usd(x) for x in (0, 0.004, 0.005, 1.234)], ["$0.00", "<$0.01", "$0.01", "$1.23"])
        self.assertEqual([r.fmt_ago(s) for s in (5, 125, 3725)], ["5s ago", "2m ago", "1h02m ago"])
        self.assertEqual(r.fmt_mem("175.5MiB / 1GiB"), "176M/1G")
        self.assertEqual(r.fmt_mem("garbage"), "?")
        self.assertEqual([r.num(v) for v in (3, "2.5", True, "1e3", "x", None, "-1")],
                         [3.0, 2.5, 0.0, 1000.0, 0.0, 0.0, 0.0])
        t = r.parse_time("2026-12-14T10:11:12.123456789Z")
        self.assertEqual(t, datetime(2026, 12, 14, 10, 11, 12, 123456, tzinfo=timezone.utc))
        self.assertEqual(r.parse_time("2026-12-14T10:11:12+02:00").utcoffset(), timedelta(hours=2))
        for bad in ("", None, "yesterday", "2026-13-40T00:00:00Z"):
            self.assertIsNone(r.parse_time(bad))


class StatusJson(RenderCase):
    def test_fields_and_bad_lines_skipped(self):
        lines = ["service\tgateway\tactive", "service\tresolver\t", "service\tevil\tactive",
                 "agent\tok\tpi\tpi-lead\ttrue\tactive\tpi-ok\ttrue\toperator\tgoal=G-12 task=T-345",
                 "agent\tnoprof\tzeroclaw\t../../etc/passwd\tfalse\t\tzc-noprof\tabsent\tok\t",
                 "agent\tbadowner\tpi\tpi-web\ttrue\tactive\tpi-badowner\ttrue\t../x\tGoal=x bad=a=b ok=1",
                 "agent\t../evil\tpi\tpi-web\ttrue\tactive\tpi-x\ttrue\toperator\t",
                 "agent\tx\tdocker\t-\ttrue\ta\tc\ttrue\toperator\t",
                 "agent\told\tpi\tpi-web\ttrue\tactive\tpi-old\ttrue\toperator", "agent\tshort\tpi", "garbage"]
        out = json.loads(self.call(self.render.cmd_status_json, PROFILES, "-", stdin="\n".join(lines) + "\n"))
        self.assertEqual(out["services"], {"gateway": {"unit": "active"}, "resolver": {"unit": "unknown"}})
        self.assertEqual([a["name"] for a in out["agents"]], ["ok", "noprof", "badowner"])
        self.assertEqual(out["agents"][1], {"name": "noprof", "kind": "zeroclaw", "profile": None, "complete": False,
                                            "unit": "unknown", "container": "zc-noprof", "state": "absent",
                                            "owner": "ok", "grants": None, "tags": {}})
        # ADR 0041: the tags, the malformed ones left out
        self.assertEqual([a["tags"] for a in out["agents"]], [{"goal": "G-12", "task": "T-345"}, {}, {"ok": "1"}])
        # ADR 0032: the owner, and the grants of the agent's profile
        self.assertEqual((out["agents"][0]["owner"], out["agents"][0]["grants"]),
                         ("operator", {"spawn": ["pi-dev", "pi-claude"], "spawn_max": 3, "control": [],
                                       "git": {"pergola": "merge"}, "notify": True, "tendril": False}))
        self.assertIsNone(out["agents"][2]["owner"])
        self.assertIn("pi-dev", out["profiles"])
        self.assertEqual((out["killed"], out["killed_since"]), (False, None))
        out = json.loads(self.call(self.render.cmd_status_json, PROFILES, "2026-12-14T00:00:00Z", stdin=""))
        self.assertEqual((out["killed"], out["killed_since"], out["agents"]), (True, "2026-12-14T00:00:00Z", []))


class Ps(RenderCase):
    def iso(self, dt):
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%f") + "123Z"

    def log(self, user, ago, status=200, inp=1000, cached=0, out=100, cost=0.01, finish="stop", op="chat"):
        r = {"time": self.iso(datetime.now(timezone.utc) - timedelta(seconds=ago)),
             "agentgateway.user": user, "gen_ai.operation.name": op, "http.status": status,
             "gen_ai.usage.input_tokens": inp, "gen_ai.usage.cache_read.input_tokens": cached,
             "gen_ai.usage.output_tokens": out, "gen_ai.response.finish_reasons": [finish]}
        if cost is not None:
            r["agw.ai.usage.cost.total"] = cost
        return json.dumps(r)

    def ps(self, agents, stats="", budgets="", log_lines=(), since=None, started=None, profiles=PROFILES):
        now = datetime.now(timezone.utc)
        a = self.write("agents", "".join("\t".join(x) + "\n" for x in agents))
        s = self.write("stats", stats)
        b = self.write("budgets", budgets if isinstance(budgets, str) else json.dumps(budgets))
        since = since or now.strftime("%Y-%m-%dT00:00:00Z")
        started = started or "2026-01-01T00:00:00Z"
        out = self.call(self.render.cmd_ps, a, s, b, profiles, since, started,
                        stdin="".join(l + "\n" for l in log_lines))
        rows = {}
        for line in out.splitlines()[1:]:
            if not line.strip():
                break
            if line == "(no agents)":
                continue
            rows[line.split()[0]] = line
        return out, rows

    def test_rows_and_states(self):
        out, rows = self.ps(
            agents=[("alpha", "pi", "pi-web", "true"), ("beta", "zeroclaw", "web", "true"),
                    ("gamma", "pi", "pi-claude", "false"), ("delta", "pi", "pi-sealed", "true")],
            stats="pi-alpha\t12.5%\t175.5MiB / 1GiB\nzc-beta\t0.1%\t50MiB / 1GiB\n",
            log_lines=[self.log("alpha", 10, inp=4000, cached=2000, out=500, cost=0.02),
                       "not json", "{broken",
                       self.log("beta", 3000, cost=None),
                       self.log("beta", 4000, status=429, cost=None),
                       self.log("delta", 300, finish="tool_calls"),
                       self.log("alpha", 20, op="embeddings")])
        self.assertTrue(out.startswith("AGENT"))
        self.assertEqual(sorted(rows), ["alpha", "beta", "delta", "gamma"])
        self.assertRegex(rows["alpha"], r"alpha\s+pi\s+working\s+12.5%\s+176M/1G\s+4.0k\s+4.0k \(50%\)\s+500\s+\$0.02")
        self.assertRegex(rows["beta"], r"beta\s+zeroclaw\s+idle\s+0.1%\s+50M/1G")
        self.assertIn("+?", rows["beta"])             # an unpriced call
        self.assertIn("!1", rows["beta"])             # a failed call
        self.assertRegex(rows["gamma"], r"gamma\s+pi\s+down\s+-\s+-")
        self.assertRegex(rows["delta"], r"delta\s+pi\s+working")   # tool_calls within 10 min
        self.assertIn("~ budget summed from today's log", out)
        self.assertIn("+? some calls had no price", out)
        self.assertIn("! calls that failed today", out)
        self.assertIn("~$0.02/$5 0%", rows["alpha"])
        self.assertIn("/$300", rows["gamma"])

    def test_budgets_from_gateway(self):
        budgets = {"budgets": [
            {"apiKeyName": "alpha", "name": "usd-24h", "usage": {"used": "5.5", "exceeded": True},
             "limit": {"amount": 5}},
            {"apiKeyName": "alpha", "name": "tokens-24h", "usage": {"used": 150000000}, "limit": {"amount": 2e8}},
            {"apiKeyName": "../evil", "name": "usd-24h", "usage": {"used": 1}, "limit": {"amount": 1}},
            {"apiKeyName": "beta", "name": "other", "usage": {"used": 1}, "limit": {"amount": 1}},
            "junk"]}
        out, rows = self.ps(agents=[("alpha", "pi", "pi-web", "true"), ("beta", "zeroclaw", "web", "true")],
                            budgets=budgets)
        self.assertIn("EXCEEDED $5.50/$5 110%", rows["alpha"])
        self.assertIn("tokens 75%", rows["alpha"])
        self.assertIn("$0.00/$5 0%", rows["beta"])   # the gateway answered: no usage yet, not "~"
        self.assertNotIn("~", out.split("\n\n")[0])
        self.assertNotIn("evil", out)

    def test_malicious_names_skipped(self):
        evil = ["../evil", "Evil", "a b", "x\x1b[31mred", "", "a;rm -rf /", "a" * 32]
        agents = [(n, "pi", "pi-web", "true") for n in evil] + [("ok", "pi", "pi-web", "true"),
                                                              ("kindless", "docker", "pi-web", "true")]
        agents.append(("short", "pi"))                 # wrong field count
        log_lines = [self.log(n, 5) for n in evil] + [self.log("ok", 5)]
        out, rows = self.ps(agents=agents, log_lines=log_lines)
        self.assertEqual(list(rows), ["ok"])
        self.assertNotIn("\x1b", out)
        self.assertNotIn("evil", out.lower())
        # a bad profile name in the agents file: the row is shown, its budget unknown
        out, rows = self.ps(agents=[("ok", "pi", "../../etc/passwd", "true")])
        self.assertRegex(rows["ok"], r"\?\s+-$")

    def test_profile_that_doesnt_load(self):
        # A profile edited or deleted since the spawn: its agents are still listed, their budget unknown.
        profiles = self.tmp / "profiles"
        profiles.mkdir()
        (profiles / "bad.yaml").write_text("kind: pi\ngrant: {}\n")
        out, rows = self.ps(agents=[("one", "pi", "bad", "true"), ("two", "pi", "gone", "false")], profiles=profiles)
        self.assertRegex(rows["one"], r"^one\s+pi\s+idle\s.*\s\?\s+-$")
        self.assertRegex(rows["two"], r"^two\s+pi\s+down\s.*\s\?\s+-$")

    def test_no_agents_and_gateway_restart_note(self):
        now = datetime.now(timezone.utc)
        out, rows = self.ps(agents=[], since=now.strftime("%Y-%m-%dT00:00:00Z"),
                            started=self.iso(now))
        self.assertEqual(rows, {})
        self.assertIn("(no agents)", out)
        self.assertIn("The gateway started at", out)


class NotifyBody(unittest.TestCase):
    """render.py notify-body (ADR 0029), through the CLI: it reads bytes from stdin."""

    def body(self, data, chat_id="123456789"):
        return subprocess.run([sys.executable, "-I", str(REPO / "bin" / "render.py"), "notify-body", chat_id],
                              input=data, capture_output=True)

    def test_body(self):
        p = self.body("  issue tr-1: merged\n\tabc..def\x1b]52;c;evil\x07 \x1b[31mred\u009b \u00e9\n\n".encode())
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(p.stdout.endswith(b"\n"))
        self.assertEqual(p.stdout.count(b"\n"), 1)      # one line: trellis sends the key line before it
        out = json.loads(p.stdout)
        self.assertEqual(list(out), ["chat_id", "text"])
        self.assertEqual(out["chat_id"], 123456789)
        self.assertEqual(out["text"], "issue tr-1: merged\n\tabc..def]52;c;evil [31mred \u00e9")

    def test_refusals(self):
        for data, match in ((b"", "empty"), (b" \n\x1b\x07\t", "empty"), (b"\xff\xfe", "UTF-8"),
                            (b"x" * 2001, "longer than 2000")):
            with self.subTest(data=data[:10]):
                p = self.body(data)
                self.assertEqual(p.returncode, 1)
                self.assertIn(match, p.stderr.decode())
                self.assertEqual(p.stdout, b"")
        self.assertEqual(self.body(b"x" * 2000).returncode, 0)
        p = self.body(b"hi", chat_id="0")
        self.assertEqual(p.returncode, 1)
        self.assertIn(b"TELEGRAM_USER_ID", p.stderr)


class GitHubToken(unittest.TestCase):
    """render.py github-request and github-creds (trellis github-token, ADR 0032 step 4), through the CLI."""

    def run_cmd(self, *args, stdin=""):
        return subprocess.run([sys.executable, "-I", str(REPO / "bin" / "render.py"), *args],
                              input=stdin, capture_output=True, text=True)

    def test_request(self):
        p = self.run_cmd("github-request", "trellis=Acme/trellis tools=acme/tools t2=acme/tools")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout), {"repositories": ["tools", "trellis"], "permissions": {
            "contents": "write", "pull_requests": "write", "metadata": "read"}})
        for repos, match in (("", "empty"), ("a=acme/x b=other/y", "several owners"), ("a=acme", "GITHUB_REPOS")):
            with self.subTest(repos=repos):
                p = self.run_cmd("github-request", repos)
                self.assertEqual((p.returncode, p.stdout), (1, ""))
                self.assertIn(match, p.stderr)

    def test_creds(self):
        tok = "ghs_" + "A1b2-c3.d" * 43   # 391 characters, the shape GitHub sends since late 2026
        p = self.run_cmd("github-creds", stdin=json.dumps({"token": tok, "expires_at": "2026-12-19T12:00:00Z"}))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout, f"{tok}\n{base64.b64encode(f'x-access-token:{tok}'.encode()).decode()}\n")
        for answer, match in ((json.dumps({"message": "Bad credentials\x1b[31m"}), "it said: Bad credentials[31m"),
                              (json.dumps({"token": "ghp_" + "x" * 36}), "40 characters, starting 'ghp_'"),
                              (json.dumps({"token": tok + "\nx"}), "other characters: newline"),
                              (json.dumps({"token": tok + " x", "expires_at": "z"}),
                               "fields: expires_at, token; a token not of the shape"),
                              (json.dumps({"token": "ghs_" + "x" * 1001}), "1005 characters"),
                              (json.dumps({"token": 5}), "no message; fields: token)"),
                              ("{}", "no message; fields: none)"),
                              ("[1]", "no installation token"), ("<html>", "it said: <html>"),
                              ("", "it said: (nothing)")):
            with self.subTest(answer=answer):
                p = self.run_cmd("github-creds", stdin=answer)
                self.assertEqual((p.returncode, p.stdout), (1, ""))
                self.assertIn(match, p.stderr)
                self.assertNotIn(tok, p.stderr)


class Cli(unittest.TestCase):
    def test_usage(self):
        for args in ([], ["nope"], ["profile"], ["profile", "a", "b"], ["gateway", "a"]):
            with self.subTest(args=args):
                p = subprocess.run([sys.executable, "-I", str(REPO / "bin" / "render.py"), *args],
                                   capture_output=True, text=True)
                self.assertEqual(p.returncode, 1)
                self.assertIn("usage: render.py", p.stderr)

    def test_refusal_via_cli(self):
        # A RenderError from any command: one line on stderr, exit 1, nothing on stdout, no traceback.
        tmp = Path(tempfile.mkdtemp(prefix="tr-test-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        bad = tmp / "bad.yaml"
        bad.write_text("kind: pi\ngrant: {}\n")
        p = subprocess.run([sys.executable, "-I", str(REPO / "bin" / "render.py"), "profile", str(bad)],
                           capture_output=True, text=True)
        self.assertEqual((p.returncode, p.stdout), (1, ""))
        self.assertEqual(p.stderr, "render: bad.yaml: unknown key grant "
                                   "(render.py's PROFILE_KEYS lists the keys a profile may have)\n")

    def test_profile_via_cli(self):
        p = subprocess.run([sys.executable, "-I", str(REPO / "bin" / "render.py"), "profile",
                            str(PROFILES / "pi-web.yaml")], capture_output=True, text=True, check=True)
        self.assertIn("P_KIND=pi", p.stdout)


if __name__ == "__main__":
    unittest.main()
