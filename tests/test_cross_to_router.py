"""Tests for the unified cross_to.py router CLI."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


def _load_router():
    full = ROOT / "skills/cross-to/scripts/cross_to.py"
    spec = importlib.util.spec_from_file_location("_test_cross_to_router", full)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


router = _load_router()


class CrossToRouterTests(unittest.TestCase):
    def test_detect_caller_precedence(self):
        self.assertEqual(router.detect_caller({}), "local")
        self.assertEqual(router.detect_caller({"CODEX_THREAD_ID": "tid-1"}), "codex")
        self.assertEqual(
            router.detect_caller({"ANTIGRAVITY_AGENT": "1", "ANTIGRAVITY_CONVERSATION_ID": "cid-1"}),
            "antigravity",
        )
        self.assertEqual(
            router.detect_caller({
                "DSH_SHELL": "1",
                "DSH_SESSION_ID": "session-1",
                "CODEX_THREAD_ID": "stale-tid",
            }),
            "dsh",
        )

    def test_resolve_target_aliases(self):
        self.assertEqual(router.resolve_target("codex"), "codex")
        self.assertEqual(router.resolve_target("codex-desktop"), "codex")
        self.assertEqual(router.resolve_target("antigravity"), "antigravity")
        self.assertEqual(router.resolve_target("anti"), "antigravity")
        self.assertEqual(router.resolve_target("DSH"), "dsh")
        with self.assertRaisesRegex(ValueError, "Unknown target"):
            router.resolve_target("unknown-agent")

    def test_self_delegation_guards(self):
        # Cross-agent calls pass
        router.check_self_delegation("codex", "antigravity", ["start"])
        router.check_self_delegation("codex", "dsh", ["start"])
        router.check_self_delegation("antigravity", "codex", ["start"])
        router.check_self_delegation("antigravity", "dsh", ["start"])
        router.check_self_delegation("dsh", "codex", ["start"])
        router.check_self_delegation("dsh", "antigravity", ["start"])

        # Same-agent general delegation blocked
        with self.assertRaisesRegex(ValueError, "Codex Desktop to Codex Desktop"):
            router.check_self_delegation("codex", "codex", ["start"])
        with self.assertRaisesRegex(ValueError, "Antigravity Desktop to Antigravity Desktop"):
            router.check_self_delegation("antigravity", "antigravity", ["start"])
        with self.assertRaisesRegex(ValueError, "DSH to DSH"):
            router.check_self_delegation("dsh", "dsh", ["start", "--request", "req-1"])

        # DSH isolated --review-model and probe remain allowed
        router.check_self_delegation("dsh", "dsh", ["start", "--review-model", "p", "m"])
        router.check_self_delegation("dsh", "dsh", ["models"])
        router.check_self_delegation("codex", "codex", ["probe"])
        router.check_self_delegation("antigravity", "antigravity", ["probe"])

    def test_target_scripts_exist(self):
        for name, script in router.TARGET_SCRIPTS.items():
            self.assertTrue(script.is_file(), f"Missing script for {name}: {script}")
