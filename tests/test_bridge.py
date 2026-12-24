import importlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cross-to/scripts/antigravity"))
desktop = importlib.import_module("desktop")
bridge = importlib.import_module("bridge")


class DesktopConversation(unittest.TestCase):
    def test_calls_and_reads_desktop_conversation(self):
        cid = str(uuid4())
        tag = str(uuid4())
        native = {"id": cid, "annotations": {"title": "Native task"},
                  "state": {"runState": "RUN_STATE_IDLE"}}
        with patch.object(desktop, "rpc", return_value={"conversation": native}) as rpc:
            result = desktop.handle({"action": "start", "title": "Native task", "tag": tag})
            self.assertEqual(result["conversation_id"], cid)
            rpc.assert_called_once_with("CreateConversation", {"title": "Native task", "tags": [tag]})
        with patch.object(desktop, "included_quota_only", return_value=False):
            with self.assertRaisesRegex(ValueError, "Overages"):
                desktop.handle({"action": "start", "title": "Native task", "tag": tag, "prompt": "test"})
        with patch.object(desktop, "included_quota_only", return_value=True):
            with patch.object(desktop, "rpc", return_value={"conversation": native}) as rpc:
                desktop.handle({"action": "start", "title": "Native task", "tag": tag, "prompt": "test",
                                "project_id": "verified-project", "model": "native-model"})
                self.assertEqual(rpc.call_args.args[1]["prompt"], [{"text": "test"}])
                self.assertEqual(rpc.call_args.args[1]["projectId"], "verified-project")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "brain" / cid / ".system_generated/logs/transcript.jsonl"
            transcript.parent.mkdir(parents=True)
            transcript.write_text(json.dumps({
                "step_index": 2, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "answer"
            }) + "\n")
            with patch.object(desktop, "APP", root), patch.object(desktop, "rpc", return_value=native):
                self.assertEqual(desktop.handle({"action": "status", "conversation_id": cid})["response"], "answer")

            job = root / "job.json"
            job.write_text(json.dumps({"task_id": tag}))
            with patch.object(bridge, "call", side_effect=[{"conversation_id": cid}, {"run_state": "RUN_STATE_IDLE"}]):
                self.assertEqual(bridge.status(job)["conversation_id"], cid)
                self.assertEqual(json.loads(job.read_text())["conversation_id"], cid)


if __name__ == "__main__":
    unittest.main()
