import io
import json
import os
import runpy
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

CLI = Path(__file__).resolve().parents[2] / "cli" / "twinax"


class StatusOutput(unittest.TestCase):
    def invoke(self, reply, *flags):
        with patch.dict(os.environ, {"TWINAX_TOKEN": "fixture"}, clear=True):
            main = runpy.run_path(str(CLI))["main"]
        fetch = Mock(return_value=reply)
        output = io.StringIO()
        with patch.dict(main.__globals__, plus=fetch), redirect_stdout(output), \
                patch.object(sys, "argv", ["twinax", "status", *flags]):
            self.assertEqual(main(), 0)
        fetch.assert_called_once_with("GET", "/status")
        return output.getvalue()

    def test_empty_text_unchanged(self):
        reply = dict(twinax="demo", cpu_pct=0, mem_used_mb=1, mem_total_mb=2,
                     disk_used_gb=3, disk_total_gb=4, running=[])
        self.assertEqual(self.invoke(reply),
                         "twinax lab demo  CPU 0%  RAM 1/2 MB  disk 3/4 G\n  no nodes running\n")

    def test_json_preserves_server_fields(self):
        for rows in [[], [{"name": "例", "value": None}]]:
            reply = {"running": rows, "extra": {"ready": False, "count": 0}}
            self.assertEqual(json.loads(self.invoke(reply, "--json")), reply)
