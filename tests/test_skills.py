"""The pi skill library, images/pi/skills/ (ADR 0033), and how agentplane-pi passes skills to pi."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

from support import PROFILES, REPO

SKILLS = REPO / "images" / "pi" / "skills"
AGENTPLANE_PI = REPO / "images" / "pi" / "agentplane-pi"
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
# The Agent Skills spec's frontmatter fields (https://agentskills.io/specification; pi 1.10.0 docs/skills.md).
SPEC_FIELDS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools",
               "disable-model-invocation"}


def frontmatter(path):
    text = path.read_text()
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not m:
        raise AssertionError(f"{path}: no frontmatter")
    data = yaml.safe_load(m.group(1))
    if not isinstance(data, dict):
        raise AssertionError(f"{path}: frontmatter isn't a mapping")
    return data


class Library(unittest.TestCase):
    def skills(self):
        dirs = sorted(d for d in SKILLS.iterdir() if d.is_dir())
        self.assertTrue(dirs, "the skill library is empty")
        return dirs

    def test_only_skill_directories_and_the_readme(self):
        for p in SKILLS.iterdir():
            with self.subTest(path=p.name):
                self.assertFalse(p.is_symlink())
                self.assertTrue(p.is_dir() or p.name == "README.md", f"{p}: not a skill directory")

    def test_skill_md(self):
        for d in self.skills():
            with self.subTest(skill=d.name):
                fm = frontmatter(d / "SKILL.md")
                self.assertLessEqual(set(fm), SPEC_FIELDS, "frontmatter fields outside the Agent Skills spec")
                self.assertEqual(fm.get("name"), d.name, "name must equal the directory name")
                self.assertRegex(d.name, NAME_RE)
                self.assertLessEqual(len(d.name), 64)
                desc = fm.get("description")
                self.assertIsInstance(desc, str)
                self.assertTrue(0 < len(desc) <= 1024, "description: 1 to 1024 characters")
                if "disable-model-invocation" in fm:
                    self.assertIsInstance(fm["disable-model-invocation"], bool)

    def test_vendored_skills_keep_source_and_licence(self):
        for d in self.skills():
            if not (d / "UPSTREAM.md").exists():
                continue                                    # written here
            with self.subTest(skill=d.name):
                up = (d / "UPSTREAM.md").read_text()
                self.assertRegex(up, r"Source: https://")
                self.assertRegex(up, r"Commit: [0-9a-f]{40}\b")
                self.assertTrue((d / "LICENSE").is_file(), "a vendored skill carries its upstream licence")

    def test_no_symlinks_or_executables_outside_scripts(self):
        for d in self.skills():
            for p in d.rglob("*"):
                with self.subTest(path=str(p.relative_to(SKILLS))):
                    self.assertFalse(p.is_symlink(), "the image copy would point outside the library")
                    if p.is_file() and os.access(p, os.X_OK):
                        self.assertEqual(p.relative_to(d).parts[0], "scripts")

    def test_relative_links_between_skills_resolve(self):
        # e.g. grill-me reads ../grilling/SKILL.md: the target must be in the library.
        for d in self.skills():
            for target in re.findall(r"`(\.\./[^`]+)`", (d / "SKILL.md").read_text()):
                with self.subTest(skill=d.name, target=target):
                    self.assertTrue((d / target).resolve().is_relative_to(SKILLS.resolve()))
                    self.assertTrue((d / target).is_file())

    def test_profiles_name_only_library_skills(self):
        # render.py checks this too; here it also covers profiles that fail to load for other reasons.
        names = {d.name for d in self.skills()}
        for prof in sorted(PROFILES.glob("*.yaml")):
            skills = (yaml.safe_load(prof.read_text()) or {}).get("skills") or []
            with self.subTest(profile=prof.stem):
                self.assertLessEqual(set(skills), names)


class AgentplanePi(unittest.TestCase):
    """images/pi/agentplane-pi with a stub pi that prints its arguments, one per line."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ap-skills-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        stub = self.tmp / "pi"
        stub.write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done\n')
        stub.chmod(0o755)

    def run_pi(self, skills, *args, claude=""):
        env = {"PATH": f"{self.tmp}:/usr/bin:/bin", "AGENTPLANE_MODEL": "glm-5.3",
               "AGENTPLANE_SKILLS_DIR": str(SKILLS)}
        if skills is not None:
            env["AGENTPLANE_SKILLS"] = skills
        if claude:
            env["AGENTPLANE_CLAUDE_MODEL"] = claude
        return subprocess.run(["bash", str(AGENTPLANE_PI), *args], env=env, capture_output=True, text=True)

    def test_each_skill_becomes_a_skill_flag(self):
        r = self.run_pi("grilling grill-me", "--print")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            "--provider", "opencode-go", "--model", "glm-5.3",
            "--skill", f"{SKILLS}/grilling", "--skill", f"{SKILLS}/grill-me", "--print"])

    def test_claude_gets_the_same_skills(self):
        r = self.run_pi("grilling", "--continue", claude="claude-opus-5-5")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            "-e", "/opt/pi/node_modules/pi-claude-bridge", "--provider", "claude-bridge",
            "--model", "claude-opus-5-5", "--skill", f"{SKILLS}/grilling", "--continue"])

    def test_no_skills(self):
        for skills in (None, "", "  "):
            with self.subTest(skills=skills):
                r = self.run_pi(skills)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn("--skill", r.stdout.splitlines())

    def test_refuses_anything_but_library_skills(self):
        for skills in ("../grilling", "no-such-skill", "grilling ../../etc", "/etc", "Grilling", "a--b",
                       "README.md", "grilling;id", "a" * 65):
            with self.subTest(skills=skills):
                r = self.run_pi(skills)
                self.assertEqual(r.returncode, 2)
                self.assertEqual(r.stdout, "", "pi must not start")
                self.assertIn("not a skill", r.stderr)


if __name__ == "__main__":
    unittest.main()
