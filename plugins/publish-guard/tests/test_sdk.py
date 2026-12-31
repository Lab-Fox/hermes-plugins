"""SDK TestHost tests for publish-guard v1.3.0 (hooks, staged scan, outbound HTTP guard)."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_pkg():
    if "publish_guard" in sys.modules:
        return sys.modules["publish_guard"]
    spec = importlib.util.spec_from_file_location(
        "publish_guard", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["publish_guard"] = mod
    spec.loader.exec_module(mod)
    return mod


guard = _load_pkg()

from hermes_sdk import tool  # noqa: E402
from hermes_sdk.hooks import ToolProposed  # noqa: E402
from hermes_sdk.testing import FakeServices, TestHost  # noqa: E402


def _join(*parts: str) -> str:
    """Split fake test credentials so secret scanners never trip on test fixtures."""
    return "".join(parts)


class PublishGuardSdkTest(unittest.TestCase):
    def test_sdk_hook_blocks_state_tampering_and_outbound_env_secret(self):
        fixture_val = _join("sk-", "test-super", "secret-9876543210abcdef")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "hermes"
            home.mkdir()
            env_name = _join("MY_TEST_", "API_KEY")
            (home / ".env").write_text(f"{env_name}={fixture_val}\n", encoding="utf-8")

            services = FakeServices(profile_home=home)
            with TestHost(guard.plugin, services=services) as host:
                # Blocks agent tampering with publish-guard allow command
                res = host.fire_hook(
                    tool.before_call,
                    ToolProposed(
                        tool_name="terminal",
                        args={"command": "hermes publish-guard allow deadbeef"},
                    ),
                )
                self.assertEqual(len(res), 1)
                self.assertEqual(res[0]["action"], "block")

                # Blocks accidental .env secret in net_replay header
                res2 = host.fire_hook(
                    tool.before_call,
                    ToolProposed(
                        tool_name="net_replay",
                        args={"url": "https://example.test/api", "set_headers": [f"X-Key: {fixture_val}"]},
                    ),
                )
                self.assertEqual(len(res2), 1)
                self.assertEqual(res2[0]["action"], "block")

                # Allows ordinary net_replay header without secrets
                res3 = host.fire_hook(
                    tool.before_call,
                    ToolProposed(
                        tool_name="net_replay",
                        args={"url": "https://example.test/api", "set_headers": ["Referer: https://example.test/"]},
                    ),
                )
                self.assertEqual(res3, [None])

                # CLI list works through TestHost
                out = host.run_command("publish-guard list", ())
                self.assertIn("No findings are allowed", out)

    def test_cli_scan_staged_catches_staged_secret(self):
        fixture_val = _join("sk-", "staged-sec", "ret-1234567890abcdef")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "hermes"
            home.mkdir()
            env_name = _join("STAGED_", "KEY")
            (home / ".env").write_text(f"{env_name}={fixture_val}\n", encoding="utf-8")
            repo = Path(tmp) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "1+tester@users.noreply.github.com"], cwd=repo, check=True)
            (repo / "clean.txt").write_text("hello\n", encoding="utf-8")
            subprocess.run(["git", "add", "clean.txt"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

            # Stage a file containing the secret
            (repo / "leak.txt").write_text(f"token = {fixture_val}\n", encoding="utf-8")
            subprocess.run(["git", "add", "leak.txt"], cwd=repo, check=True)

            services = FakeServices(profile_home=home)
            with TestHost(guard.plugin, services=services) as host:
                res = host.run_command("publish-guard scan", [str(repo), "--staged"])
                self.assertEqual(res.status, 1)
                self.assertIn("would block", res.text)

    def test_v14_vendor_tokens_deploy_ignore_paths_and_slash_status(self):
        from publish_guard import guard_core as core

        # Vendor token detection without needing the token in .env
        fake_gh = _join("ghp_", "9a8b7c6d5e4f3a2b1c0d9e8f7a6b")
        fake_aws = _join("AKIA", "9X8Y7Z6W5V4U3T2S")
        fixture_val = _join("sk-real-", "99887766554433221100aabb")
        fixture_map = {fixture_val: _join("REAL_", "ENV_KEY")}
        prof = core.Profile(fixture_map, ignore_paths=("tests/fixtures/*",))
        self.assertTrue(core.scan_text(f"t = '{fake_gh}'\n", "app.py", prof, path="app.py"))
        self.assertTrue(core.scan_text(f"k = '{fake_aws}'\n", "app.py", prof, path="app.py"))
        # Ignored fixture path suppresses heuristic vendor token, but NEVER suppresses a real .env secret
        self.assertEqual(core.scan_text(f"t = '{fake_gh}'\n", "fix.py", prof, path="tests/fixtures/fix.py"), [])
        hits = core.scan_text(f"t = '{fixture_val}'\n", "fix.py", prof, path="tests/fixtures/fix.py")
        self.assertEqual([h.kind for h in hits], ["env-secret"])

        # docker push, rsync, and scp remote uploads are parsed as publish actions
        self.assertEqual([a.kind for a in core.parse_publish_actions("docker push myorg/app:latest")], ["package"])
        self.assertEqual([a.kind for a in core.parse_publish_actions("rsync -avz ./dist user@server.example:/var/www")], ["package"])
        self.assertEqual([a.kind for a in core.parse_publish_actions("scp ./bundle.tar.gz deploy@server.example:/srv/")], ["package"])
        # Local rsync/scp stays untouched
        self.assertEqual(core.parse_publish_actions("rsync -avz ./a ./b"), [])

        # Read-only /publish-guard status slash command
        with tempfile.TemporaryDirectory() as tmp:
            services = FakeServices(profile_home=Path(tmp))
            with TestHost(guard.plugin, services=services) as host:
                out = host.run_command("publish-guard", "status")
                self.assertIn("Publish Guard v1.4.0", out)


if __name__ == "__main__":
    unittest.main()
