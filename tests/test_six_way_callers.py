"""Tests verifying full 6-way caller resolution, isolation, and self-delegation guards."""
import argparse
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def _load(rel_path, mod_name):
    full = ROOT / rel_path
    old_path = list(sys.path)
    sys.path.insert(0, str(full.parent))
    try:
        spec = importlib.util.spec_from_file_location(mod_name, full)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path[:] = old_path


web_host = _load("skills/cross-to/scripts/dsh/web_host.py", "_test_dsh_web_host")
anti_bridge = _load("skills/cross-to/scripts/antigravity/bridge.py", "_test_anti_bridge")
codex_bridge = _load("skills/cross-to/scripts/codex/codex_bridge.py", "_test_codex_bridge")


class SixWayCallerTests(unittest.TestCase):
    def test_dsh_target_accepts_codex_antigravity_and_dsh_with_isolation(self):
        # 1. Codex -> DSH (preserves bare CODEX_THREAD_ID for backward compatibility)
        self.assertEqual(
            web_host.resolve_owner({"CODEX_THREAD_ID": "codex-tid-1"}),
            "codex-tid-1",
        )
        # 2. Antigravity -> DSH (namespaced)
        self.assertEqual(
            web_host.resolve_owner({"ANTIGRAVITY_AGENT": "1", "ANTIGRAVITY_CONVERSATION_ID": "anti-cid-1"}),
            "antigravity:anti-cid-1",
        )
        # 3. DSH -> DSH (e.g. isolated War Room review; namespaced)
        self.assertEqual(
            web_host.resolve_owner({"DSH_SHELL": "1", "DSH_SESSION_ID": "session-abc"}),
            "dsh:session-abc",
        )
        # Active DSH_SHELL overrides inherited ambient env vars
        self.assertEqual(
            web_host.resolve_owner({
                "DSH_SHELL": "1",
                "DSH_SESSION_ID": "session-abc",
                "CODEX_THREAD_ID": "stale-codex",
            }),
            "dsh:session-abc",
        )
        # Missing caller returns None and run() raises clear error
        self.assertIsNone(web_host.resolve_owner({}))
        with tempfile.TemporaryDirectory() as tmp:
            args = argparse.Namespace(action="start", request="req_1234567890123456", session="session-abc", cwd=tmp, preset=None, review_model=None, effort=None)
            with self.assertRaisesRegex(ValueError, "Caller session ID is missing"):
                web_host.run(args, None, Path(tmp), "hello")
            # Self-attach to the calling DSH session is refused
            with self.assertRaisesRegex(ValueError, "calling DSH session"):
                web_host.run(args, "dsh:session-abc", Path(tmp), "hello")

    def test_antigravity_target_accepts_codex_and_dsh_and_blocks_self(self):
        # 1. Codex -> Antigravity (preserves bare CODEX_THREAD_ID)
        self.assertEqual(
            anti_bridge.resolve_owner({"CODEX_THREAD_ID": "codex-tid-2"}),
            "codex-tid-2",
        )
        # 2. DSH -> Antigravity (namespaced)
        self.assertEqual(
            anti_bridge.resolve_owner({"DSH_SHELL": "1", "DSH_SESSION_ID": "session-xyz"}),
            "dsh:session-xyz",
        )
        # Antigravity -> Antigravity self-delegation rejected
        with self.assertRaisesRegex(ValueError, "Antigravity to Antigravity"):
            anti_bridge.resolve_owner({"ANTIGRAVITY_AGENT": "1", "ANTIGRAVITY_CONVERSATION_ID": "anti-cid-2"})
        # Missing caller rejected
        with self.assertRaisesRegex(ValueError, "CODEX_THREAD_ID or DSH_SESSION_ID"):
            anti_bridge.resolve_owner({})

    def test_codex_target_accepts_antigravity_and_dsh_and_blocks_self(self):
        # 1. Antigravity -> Codex (preserves bare ANTIGRAVITY_CONVERSATION_ID)
        origin_anti, bucket_anti = codex_bridge.origin_bucket({
            "ANTIGRAVITY_AGENT": "1",
            "ANTIGRAVITY_CONVERSATION_ID": "anti-cid-3",
        })
        self.assertEqual(origin_anti, "anti-cid-3")

        # 2. DSH -> Codex (namespaced per DSH session, isolated from Antigravity)
        origin_dsh, bucket_dsh = codex_bridge.origin_bucket({
            "DSH_SHELL": "1",
            "DSH_SESSION_ID": "session-999",
        })
        self.assertEqual(origin_dsh, "dsh:session-999")
        self.assertNotEqual(bucket_anti, bucket_dsh)

        # Codex -> Codex self-delegation rejected
        with self.assertRaisesRegex(ValueError, "Codex Desktop to Codex Desktop"):
            codex_bridge.origin_bucket({"CODEX_THREAD_ID": "codex-tid-3"})

        # Local CLI fallback preserved when no harness env is set
        origin_local, _ = codex_bridge.origin_bucket({})
        self.assertEqual(origin_local, "local-coordinator")
