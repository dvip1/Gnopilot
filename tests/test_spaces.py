import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gnopilot.history import History, identity
from gnopilot.spaces import (
    context_layers,
    detect_space_change,
    effective_cwd,
    ensure_space,
    get_space,
    infer_space_from_cwd,
    list_spaces,
    normalize_space,
    parse_linked_repo,
    slugify,
    snapshot_scratch,
    space_fingerprint,
    space_prompt_context,
    split_space,
    strip_space_hint,
    write_readme,
)


class SpacesCoreTests(unittest.TestCase):
    def test_slugify_and_normalize_enforces_depth_and_safety(self):
        self.assertEqual(slugify("Linear Algebra!"), "linear-algebra")
        self.assertEqual(slugify("linux_agent"), "linux_agent")
        self.assertEqual(slugify("general"), "")
        self.assertEqual(slugify(".."), "")

        self.assertEqual(normalize_space("Maths"), "maths")
        self.assertEqual(normalize_space("maths/Probability/"), "maths/probability")
        self.assertIsNone(normalize_space("maths/probability/markov"))  # > 2 levels rejected
        self.assertIsNone(normalize_space("../escape"))
        self.assertIsNone(normalize_space("general"))
        self.assertIsNone(normalize_space(""))
        self.assertEqual(split_space("maths/probability"), ("maths", "probability"))
        self.assertEqual(split_space("general"), (None, None))

    def test_hierarchical_spaces_and_context_layers(self):
        with tempfile.TemporaryDirectory() as d:
            scratch = Path(d) / "scratch"
            sub = ensure_space(scratch, "maths/probability", title="Probability")
            self.assertEqual(sub.key, "maths/probability")
            self.assertEqual(sub.breadcrumb, "maths / probability")
            self.assertTrue((scratch / "maths" / "README.md").is_file())
            self.assertTrue((scratch / "maths" / "probability" / "README.md").is_file())

            write_readme(scratch, "maths", "# Mathematics\n\nPrefer visual intuition.\n")
            write_readme(scratch, "maths/probability", "# Probability\n\nShow Beta-Binomial shortcut.\n")

            spaces = list_spaces(scratch)
            self.assertEqual(len(spaces), 1)
            self.assertEqual(spaces[0].key, "maths")
            self.assertEqual(spaces[0].title, "Mathematics")
            self.assertEqual(spaces[0].subtopics, ("probability",))

            layers = context_layers(scratch, "maths/probability")
            self.assertEqual([rel for rel, _, _ in layers], ["maths/README.md", "maths/probability/README.md"])
            self.assertIn("visual intuition", layers[0][2])
            self.assertIn("Beta-Binomial", layers[1][2])
            self.assertEqual(effective_cwd(scratch, "maths/probability"), str(scratch / "maths" / "probability"))
            self.assertEqual(infer_space_from_cwd(scratch, str(scratch / "maths" / "probability")), "maths/probability")

    def test_linked_coding_project_uses_repo_cwd_and_scratch_notes(self):
        with tempfile.TemporaryDirectory() as d:
            scratch = Path(d) / "scratch"
            repo = Path(d) / "projects" / "linux_agent"
            (repo / "gnopilot").mkdir(parents=True)

            proj = ensure_space(scratch, "linux_agent", title="Linux Agent", linked_repo=repo)
            self.assertTrue(proj.is_project)
            self.assertEqual(proj.linked_repo.resolve(), repo.resolve())
            self.assertTrue((scratch / "linux_agent" / "README.md").is_file())
            self.assertEqual(parse_linked_repo(proj.readme.read_text()).resolve(), repo.resolve())

            # Coding project sessions open directly in the linked repository
            self.assertEqual(Path(effective_cwd(scratch, "linux_agent")).resolve(), repo.resolve())
            # Sessions recorded with repo or subdir cwd map back to linux_agent
            self.assertEqual(infer_space_from_cwd(scratch, str(repo)), "linux_agent")
            self.assertEqual(infer_space_from_cwd(scratch, str(repo / "gnopilot")), "linux_agent")
            # Notes stay outside the git repo
            self.assertFalse((repo / "README.md").exists())
            # Precomputed spaces / linked_repos match direct inference and fingerprint invalidates on edit.
            spaces = list_spaces(scratch)
            fp1 = space_fingerprint(scratch)
            linked = [(repo.resolve(), "linux_agent")]
            self.assertEqual(
                infer_space_from_cwd(scratch, str(repo / "gnopilot"),
                                     spaces=spaces, resolved_root=scratch.resolve(), linked_repos=linked),
                "linux_agent",
            )
            write_readme(scratch, "linux_agent", proj.readme.read_text() + "\nUpdated note.\n")
            self.assertNotEqual(space_fingerprint(scratch), fp1)

    def test_prompt_context_and_replay_stripping(self):
        with tempfile.TemporaryDirectory() as d:
            scratch = Path(d) / "scratch"
            scratch.mkdir()
            # Empty scratch + General produces zero extra prompt overhead
            self.assertEqual(space_prompt_context(scratch, None), "")

            ensure_space(scratch, "maths/probability")
            auto_ctx = space_prompt_context(scratch, None)
            self.assertIn("maths (subtopics: probability)", auto_ctx)
            self.assertEqual(strip_space_hint("Hello world" + auto_ctx), "Hello world")

            active_ctx = space_prompt_context(scratch, "maths/probability")
            self.assertIn("Active space: maths/probability", active_ctx)
            self.assertIn("maths/README.md", active_ctx)
            self.assertIn("maths/probability/README.md", active_ctx)
            self.assertEqual(strip_space_hint("Bayes question?" + active_ctx), "Bayes question?")

    def test_turn_diff_detects_dynamic_filing_and_updates(self):
        with tempfile.TemporaryDirectory() as d:
            scratch = Path(d) / "scratch"
            scratch.mkdir()
            before = snapshot_scratch(scratch)
            self.assertIsNone(detect_space_change(scratch, before, None))

            # Agent dynamically files an uncategorized chat into maths/probability
            ensure_space(scratch, "maths/probability")
            change = detect_space_change(scratch, before, None)
            self.assertIsNotNone(change)
            self.assertEqual(change.space, "maths/probability")
            self.assertTrue(change.created)

            # Subsequent edit in the same space captures previous_text for Undo
            before2 = snapshot_scratch(scratch)
            prev_content = get_space(scratch, "maths/probability").readme.read_text()
            write_readme(scratch, "maths/probability", prev_content + "\n- Prefer coin examples.\n")
            change2 = detect_space_change(scratch, before2, "maths/probability")
            self.assertIsNotNone(change2)
            self.assertEqual(change2.space, "maths/probability")
            self.assertFalse(change2.created)
            self.assertEqual(change2.previous_text, prev_content)

    def test_history_persists_chat_spaces_compatibly(self):
        with tempfile.TemporaryDirectory() as d:
            h = History(d)
            h.merge("agy", [{"sessionId": "s1", "title": "Bayes", "cwd": "/tmp", "updatedAt": "2026-12-19T12:00:00Z"}])
            self.assertIsNone(h.recent()[0]["space"])

            h.set_space("agy", "s1", "maths/probability")
            rows = {identity(r): r for r in h.recent()}
            self.assertEqual(rows["agy", "s1"]["space"], "maths/probability")

            # Merging session metadata from the agent does not wipe explicit space
            h.merge("agy", [{"sessionId": "s1", "title": "Bayes updated", "cwd": "/tmp", "updatedAt": "2026-12-19T12:05:00Z"}])
            rows = {identity(r): r for r in h.recent()}
            self.assertEqual(rows["agy", "s1"]["space"], "maths/probability")
            self.assertEqual(rows["agy", "s1"]["title"], "Bayes updated")

            # Moving back to General clears the explicit space
            h.set_space("agy", "s1", None)
            self.assertIsNone(h.recent()[0]["space"])

    def test_spaces_module_has_no_gtk_imports(self):
        code = "import sys, gnopilot.spaces; assert 'gi' not in sys.modules"
        res = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == "__main__":
    unittest.main()
