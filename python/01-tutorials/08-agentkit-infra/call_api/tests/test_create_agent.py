import json
import subprocess
import sys
import unittest
from pathlib import Path


SAMPLE_DIR = Path(__file__).resolve().parents[1]


class CreateAgentTest(unittest.TestCase):
    def test_dry_run_without_credentials(self):
        payload = json.loads(
            (SAMPLE_DIR / "CreateAgentPayload.json").read_text(encoding="utf-8")
        )
        for script in ("CreateAgent.py", "CreateHarness.py"):
            with self.subTest(script=script):
                result = subprocess.run(
                    [
                        sys.executable,
                        str(SAMPLE_DIR / script),
                        "--body-json-file",
                        "CreateAgentPayload.json",
                        "--dry-run",
                    ],
                    cwd=SAMPLE_DIR,
                    env={},
                    capture_output=True,
                    text=True,
                    check=True,
                )

                preview = json.loads(result.stdout)
                self.assertEqual(preview["Action"], "CreateAgent")
                self.assertEqual(preview["Body"]["Name"], payload["Name"])

    def test_live_call_requires_credentials(self):
        result = subprocess.run(
            [sys.executable, str(SAMPLE_DIR / "CreateAgent.py")],
            env={},
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("set VOLCENGINE_ACCESS_KEY/VOLCENGINE_SECRET_KEY", result.stderr)
