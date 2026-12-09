import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest


class Transition(unittest.TestCase):
    def invoke(self, state, issues, *, fail_issues=False, force=False):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "gh").write_text("""#!/bin/bash
if [[ "$2" == "list" ]]; then
  [[ "$FAIL_ISSUES" != 1 ]] || exit 73
  echo "$ISSUES"
else
  printf '%s\n' "gh $2" >>"$TRACE"
fi
""")
            (root / "curl").write_text("""#!/bin/bash
echo telegram >>"$TRACE"
echo '{"ok":true}'
""")
            for cmd in ("gh", "curl"):
                (root / cmd).chmod(0o700)
            log = root / "trace"
            env = dict(os.environ, PATH=f"{temp}:{os.environ['PATH']}", STATE=state,
                       DETAILS="fixture", REPO="test/fixture", TG_TOKEN="fixture",
                       TG_CHAT="fixture", FORCE_ALERT="true" if force else "false",
                       TRACE=str(log), ISSUES=json.dumps(issues), FAIL_ISSUES="1" if fail_issues else "0")
            r = subprocess.run(["bash", "scripts/transition.sh"], env=env, capture_output=True, timeout=5)
            return r.returncode, log.read_text().splitlines() if log.exists() else []

    def test_create_once_then_mute(self):
        state = "unverified:fresh:warning"
        self.assertEqual(self.invoke(state, []), (0, ["gh create", "telegram"]))
        self.assertEqual(self.invoke(state, [{"number": 2, "body": f"<!-- uptime-state:{state} -->\nold"}]), (0, []))

    def test_change_updates_issue_and_recovery_closes(self):
        old = [{"number": 2, "body": "<!-- uptime-state:verified:fresh:warning -->"}]
        self.assertEqual(self.invoke("verified:fresh:critical", old), (0, ["gh edit", "telegram"]))
        self.assertEqual(self.invoke("verified:fresh:fresh", old), (0, ["gh close", "telegram"]))

    def test_alert_state_failure_cannot_create_dup(self):
        status, actions = self.invoke("unverified:fresh:warning", [], fail_issues=True)
        self.assertNotEqual(status, 0)
        self.assertEqual(actions, [])

    def test_manual_force_has_no_site_probe_write(self):
        self.assertEqual(self.invoke("verified:fresh:fresh", [], force=True), (0, ["telegram"]))


if __name__ == "__main__":
    unittest.main()
