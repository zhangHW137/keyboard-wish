"""运行 python skills/keyboard-wish/scripts/test_workflow.py，无需 EDA 或实板。"""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from board_snapshot import snapshot
from collections import Counter
import smt_stock
import workflow


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def run_cli(self, *args):
        log = io.StringIO()
        with contextlib.redirect_stderr(log), contextlib.redirect_stdout(log):
            rc = workflow.main(list(map(str, args)))
        return rc, log.getvalue()

    def test_no_overwrite(self):
        sentinel = self.root / "steps.json"
        sentinel.write_bytes(b"original")
        rc, _ = self.run_cli("pages", "--out", self.root)
        self.assertEqual(rc, 2)
        self.assertEqual(sentinel.read_bytes(), b"original")

    @patch("eda_cli.find_cli", return_value="eda")
    @patch("eda_cli.run")
    def test_session_ownership(self, run, find):
        run.side_effect = [
            {"value": {"connected": True, "versionMatch": True}},
            {"value": [{"sessionId": sid, "origin": owner, "status": status}
                       for sid, owner, status in [("mine", "cli", "alive"),
                                                  ("keep", "user", "alive"),
                                                  ("past", "user", "closed")]]}]
        self.assertEqual(workflow.preflight()["protected_user_sessions"], ["keep"])
        self.assertEqual([c.args for c in run.call_args_list],
                         [("eda", "doctor"), ("eda", "session", "list")])

    @patch("eda_cli.find_cli", return_value="eda")
    @patch("eda_cli.run", return_value={"value": {"connected": True, "versionMatch": False}})
    def test_bad_version_stops(self, run, find):
        self.assertEqual(self.run_cli("preflight")[0], 2)
        run.assert_called_once_with("eda", "doctor")

    def test_manual_and_failed_gates(self):
        manual = {"gate": "G1", "items": [{"type": "manual"}]}
        bad = {"gate": "G2", "items": []}
        with patch("gate_check.load_gates", return_value=[manual, bad]):
            self.assertEqual(self.run_cli("review", "--project", self.root, "--gate", "G1")[0], 2)
            self.assertEqual(self.run_cli("review", "--project", self.root)[0], 1)

    def test_stock_arguments(self):
        for args in ([], ["C123", "--snapshot", "unused"], ["C123", "--selftest"]):
            with self.assertRaises(SystemExit) as error, contextlib.redirect_stderr(io.StringIO()):
                smt_stock.main(args)
            self.assertEqual(error.exception.code, 2)

    def board(self, count=9, stale=False):
        path = self.root / "fixture.epcb2"
        lines = []
        def add(kind, key, value):
            header = json.dumps({"type": kind, "id": key})
            lines.append(header + "||" + (json.dumps(value) if value is not None else ""))
        add("DOCHEAD", "", {"docType": "PCB"})
        for i, key in enumerate(("Designator", "Footprint", "Device")):
            add("ATTR", i, {"key": key, "parentId": "u", "value": ["U1", "fp", "dev"][i]})
        add("COMPONENT", "u", {"x": 0, "y": 0, "layerId": 1, "angle": 0})
        for i in range(count):
            add("PAD_NET", json.dumps(["PAD_NET", "u", "41", i]), {"padNet": "GND"})
        for i, name in ((1, "TOP"), (2, "BOTTOM")):
            add("LAYER", i, {"layerType": name, "layerId": i, "use": True})
        add("POLY", "edge", {"layerId": 11, "path": [1, 2]})
        add("LINE", "old", {"layerId": 15})
        if not stale:
            add("LINE", "old", None)
        add("LINE", "new", {"layerId": 1})
        path.write_text("|\n".join(lines), encoding="utf-8")
        issues = []
        snapshot(path, {1, 2}, Counter({("GND", "U1.41"): 1}), issues)
        return issues

    def test_deleted_inner_track_and_multiple_pads(self):
        self.assertEqual(self.board(), [])
        self.assertIn("无效铜层", self.board(stale=True)[0])
        self.assertIn("U1.41", self.board(count=8)[0])


if __name__ == "__main__":
    unittest.main()
