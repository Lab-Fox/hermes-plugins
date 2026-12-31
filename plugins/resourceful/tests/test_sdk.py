"""SDK TestHost tests for resourceful v1.2.0."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PLUGINS_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PLUGINS_ROOT))

from hermes_sdk import turn, tool, session  # noqa: E402
from hermes_sdk.hooks import SessionClosing, ToolFinished, ToolResultReady, TurnInput  # noqa: E402
from hermes_sdk.services import PluginInventory, RegisteredTool, SkillInfo  # noqa: E402
from hermes_sdk.testing import FakeServices, TestHost  # noqa: E402

import resourceful  # noqa: E402


class ResourcefulSdkTest(unittest.TestCase):
    def _services(self, **settings):
        inv = PluginInventory(
            plugins=(),
            tools=(
                RegisteredTool("net_search", "netcrawler", "Keyless federated web search"),
                RegisteredTool("tool_search", "catalog", "Search deferred tools"),
            ),
        )
        skills = (
            SkillInfo(
                name="docker-compose-debugging",
                description="Diagnose failing docker compose services and networks",
                category="devops",
                enabled=True,
                path=Path("skills/devops/docker-compose-debugging/SKILL.md"),
            ),
        )
        return FakeServices(settings=settings, inventory=lambda: inv, skills=skills)

    def test_turn_hint_stuck_nudge_and_session_close_cleanup(self):
        with TestHost(resourceful.plugin, services=self._services()) as host:
            out = host.fire_hook(
                turn.before_start,
                TurnInput(
                    session_id="s1",
                    user_message="my docker compose service fails with Error: port already allocated",
                    conversation_history=[],
                    is_first_turn=True,
                ),
            )
            self.assertEqual(len(out), 1)
            self.assertIn("docker-compose-debugging", out[0]["context"])
            self.assertIn("net_search", out[0]["context"])

            # Repeating identical error twice triggers stuck note
            ev = ToolResultReady(
                tool_name="terminal",
                args={"command": "pytest"},
                result="Traceback: ModuleNotFoundError: foo",
                status="error",
                session_id="s1",
                conversation_id="s1",
            )
            first = host.fire_hook(tool.transform_result, ev)
            self.assertEqual(first, [None])
            second = host.fire_hook(tool.transform_result, ev)
            self.assertEqual(len(second), 1)
            self.assertIn("resourceful plugin", second[0])

            # Research tool resets tracker
            host.fire_hook(
                tool.finished,
                ToolFinished(
                    tool_name="net_search",
                    args={"query": "foo"},
                    result="{}",
                    session_id="s1",
                    conversation_id="s1",
                ),
            )
            third = host.fire_hook(tool.transform_result, ev)
            self.assertEqual(third, [None])

            # session.close forgets state cleanly
            host.fire_hook(session.close, SessionClosing(session_id="s1"))
            self.assertNotIn("s1", resourceful._STATE.hinter.sessions)
            self.assertNotIn("s1", resourceful._STATE.tracker.convs)

            # Slash command /resourceful status reports active config
            out = host.run_command("resourceful", "status")
            self.assertIn("Resourceful v1.3.0", out)

            # Targeted local recovery tip on PowerShell && error
            import json as _json
            resourceful._STATE.tracker.observe(
                "s2", "terminal", {"command": "a && b"},
                _json.dumps({"exit_code": 1, "output": "The token '&&' is not a valid statement separator in this version."}),
                web_tools=("net_search",),
            )
            nudge = resourceful._STATE.tracker.observe(
                "s2", "terminal", {"command": "a && b"},
                _json.dumps({"exit_code": 1, "output": "The token '&&' is not a valid statement separator in this version."}),
                web_tools=("net_search",),
            )
            self.assertIsNotNone(nudge)
            self.assertIn("PowerShell 5.1", nudge)


if __name__ == "__main__":
    unittest.main()
