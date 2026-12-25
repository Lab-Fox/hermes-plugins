"""Prompt control: naming the parts of Hermes's prompt, and taking them out of requests in every API format.

Run with Hermes's own Python:  python -m unittest discover -s <plugin>/tests
No network and no real Hermes home: the settings and marks live in a throwaway folder.
"""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_HOME = Path(tempfile.mkdtemp(prefix="desktop-extras-prompt-"))
os.environ["HERMES_HOME"] = str(_HOME)
os.environ.setdefault("HERMES_DISABLE_LAZY_INSTALLS", "1")
PLUGIN = Path(__file__).resolve().parent.parent
for parent in PLUGIN.parents:
    if (parent / "hermes-agent" / "persistence_assembly.py").exists():
        sys.path.insert(0, os.environ.get("HERMES_AGENT_SRC") or str(parent / "hermes-agent"))
        break


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pc = _load("_desktop_extras_prompt_control", PLUGIN / "prompt_control.py")  # the name plugin_api.py uses

import agent.prompt_builder as pb  # noqa: E402
from agent.coding_context import CODING_AGENT_GUIDANCE, WORKSPACE_BLOCK_HEADER  # noqa: E402

LINE = "═" * 46
PROJECT = ("# Project Context\n\nThe following project context files have been loaded and should be followed:\n\n"
           "## AGENTS.md\n\n# Execution discipline\nproject words\n\n## Skills\nBefore replying, scan the skills below. (mine)\n\n"
           + CODING_AGENT_GUIDANCE.split("\n\n")[0] + " (quoted)")
PARTS = [  # in the order Hermes writes them, for a chat inside a project folder
    ("identity", "You are Testy.\n\n# Tool-use enforcement\npersona words"),
    ("help", pb.HERMES_AGENT_HELP_GUIDANCE),
    ("workflow", pb.TASK_COMPLETION_GUIDANCE + "\n\n" + pb.MEMORY_GUIDANCE + " " + pb.SKILLS_GUIDANCE),
    ("tool_rules", pb.TOOL_USE_ENFORCEMENT_GUIDANCE + "\n\n" + pb.execution_guidance_text({"terminal", "read_file"})),
    ("coding", CODING_AGENT_GUIDANCE),
    ("project", PROJECT),
    ("workspace", WORKSPACE_BLOCK_HEADER + "\n- Root: C:\\x\n- Branch: main"),
    ("platform", "Python toolchain: uv.\n\n" + pb.PLATFORM_HINTS["desktop"]),
    ("skills", "## Skills\nBefore replying, scan the skills below.\n\n<available_skills>\n  - a: b\n</available_skills>"),
    ("memory", f"{LINE}\nMEMORY (your personal notes) [1%]\n{LINE}\nlikes tea\n\nsecond note"),
    ("user", f"{LINE}\nUSER PROFILE (who the user is) [1%]\n{LINE}\nName: T"),
    ("memory_plugin", "# Hindsight Memory\nUse recall."),
    ("plugins", "<!-- hermes-plugin-sections:start -->\n## Plugin Context: x\n\nActive Hermes profile: quoted\n\n"
                "# Hermes runtime environment\n\nquoted\n<!-- hermes-plugin-sections:end -->"),
    ("session", "Active Hermes profile: default. Other\n\nConversation started: Friday\nModel: m"),
    ("runtime", "# Hermes runtime environment\n\nHost: Windows\n\nShell: bash\n\n<!-- End Hermes runtime environment -->"),
    ("other", "Talk like a pirate.\n\nAlways."),
]
PROMPT = "\n\n".join(text.strip() for _, text in PARTS)
ALL = pc.ALL_IDS


class SegmentTest(unittest.TestCase):
    def test_every_part_is_named_even_when_other_text_quotes_the_headings(self):
        self.assertEqual([(p, t) for p, t in pc.segment(PROMPT)], [(p, t.strip()) for p, t in PARTS])

    def test_nothing_is_lost(self):
        self.assertEqual("\n\n".join(t for _, t in pc.segment(PROMPT)), PROMPT)
        self.assertEqual(pc.filter_prompt(PROMPT, frozenset()), PROMPT)
        self.assertEqual(pc.filter_prompt(PROMPT, {"tools", "notes"}), PROMPT)

    def test_each_part_can_be_left_out_alone(self):
        for part, text in PARTS:
            self.assertEqual(pc.filter_prompt(PROMPT, {part}),
                             "\n\n".join(t.strip() for p, t in PARTS if p != part), part)
        self.assertEqual(pc.filter_prompt(PROMPT, ALL), "")

    def test_a_prompt_from_elsewhere_still_can_be_left_out(self):
        self.assertEqual(pc.segment("Just a line."), [("identity", "Just a line.")])
        self.assertEqual(pc.filter_prompt("Just a line.", ALL), "")
        self.assertEqual(pc.segment(""), [])

    def test_the_real_builder_leaves_nothing_unrecognised(self):
        """Hermes's own texts, in Hermes's own order: a new block in a later Hermes would show up as 'other'."""
        texts = [pb.HERMES_AGENT_HELP_GUIDANCE_NO_SKILLS, pb.PARALLEL_TOOL_CALL_GUIDANCE, pb.USER_PROFILE_GUIDANCE,
                 pb.SESSION_SEARCH_GUIDANCE, pb.STEER_CHANNEL_NOTE, pb.GOOGLE_MODEL_OPERATIONAL_GUIDANCE]
        for hint in pb.PLATFORM_HINTS.values():
            found = pc.segment("\n\n".join(t.strip() for t in ["Me.", *texts, hint]))
            self.assertNotIn("other", [p for p, _ in found], hint[:50])
            self.assertEqual(found[-1][0], "platform", hint[:50])


TOOLS = [{"type": "function", "function": {"name": "terminal"}}]


class RequestTest(unittest.TestCase):
    def test_chat_completions(self):
        request = {"model": "m", "tools": TOOLS, "tool_choice": "auto", "messages": [
            {"role": "system", "content": [{"type": "text", "text": PROMPT[:9000]},
                                           {"type": "text", "text": PROMPT[9000:], "cache_control": {"type": "ephemeral"}}]},
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "", "reasoning_content": "r",
             "tool_calls": [{"id": "1", "function": {"name": "terminal", "arguments": '{"command": "ls"}'}}]},
            {"role": "tool", "tool_call_id": "1", "content": "a.txt"}, {"role": "assistant", "content": "One file."},
            {"role": "user", "content": "thanks"}]}
        before = json.dumps(request)
        out = pc.apply(request, ALL)
        self.assertEqual(json.dumps(request), before)  # the original is left alone
        self.assertEqual(set(out), {"model", "messages"})
        self.assertEqual([m["role"] for m in out["messages"]], ["user", "assistant", "user"])
        answer = out["messages"][1]
        self.assertNotIn("tool_calls", answer)
        self.assertEqual(answer["reasoning_content"], "r")
        for text in ("terminal", "a.txt", "One file."):
            self.assertIn(text, answer["content"])
        some = pc.apply(request, frozenset({"skills"}))
        self.assertEqual(some["tools"], TOOLS)
        self.assertEqual(some["messages"][1:], request["messages"][1:])
        self.assertEqual(len(some["messages"][0]["content"]), 1)
        self.assertEqual(some["messages"][0]["content"][0]["cache_control"], {"type": "ephemeral"})
        self.assertNotIn("<available_skills>", some["messages"][0]["content"][0]["text"])

    def test_a_later_system_message_is_part_of_the_chat(self):
        out = pc.apply({"messages": [{"role": "system", "content": PROMPT}, {"role": "user", "content": "a"},
                                     {"role": "system", "content": "The user switched the model."}]}, ALL)
        self.assertEqual([m["role"] for m in out["messages"]], ["user", "system"])

    def test_anthropic_keeps_the_line_a_claude_sign_in_needs(self):
        first = {"type": "text", "text": pc._CLAUDE_CODE_LINE}
        request = {"system": [first, {"type": "text", "text": PROMPT, "cache_control": {"type": "ephemeral"}}],
                   "tools": TOOLS, "messages": [
                       {"role": "user", "content": "hi"},
                       {"role": "assistant", "content": [{"type": "tool_use", "id": "1", "name": "terminal", "input": {"a": 1}}]},
                       {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1",
                                                     "content": [{"type": "text", "text": "out"}]}]},
                       {"role": "user", "content": "more"}]}
        out = pc.apply(request, ALL)
        self.assertEqual(out["system"], [first])
        self.assertNotIn("tool_use", json.dumps(out))
        self.assertNotIn("tool_result", json.dumps(out))
        self.assertEqual(out["messages"][2]["role"], "assistant")
        self.assertEqual(pc.filter_prompt(pc._CLAUDE_CODE_LINE + "\n\n" + PROMPT, ALL), pc._CLAUDE_CODE_LINE)
        self.assertNotIn("system", pc.apply({"system": PROMPT, "messages": []}, ALL))

    def test_bedrock(self):
        out = pc.apply({"system": [{"text": PROMPT}, {"cachePoint": {"type": "default"}}], "toolConfig": {"tools": []},
                        "messages": [{"role": "assistant", "content": [{"toolUse": {"name": "t", "input": {}}}]},
                                     {"role": "user", "content": [{"toolResult": {"content": [{"text": "r"}]}}]}]},
                       ALL - {"identity"})
        self.assertEqual(out["system"], [{"text": PARTS[0][1]}, {"cachePoint": {"type": "default"}}])
        self.assertNotIn("toolConfig", out)
        self.assertNotIn("toolUse", json.dumps(out))

    def test_responses_api(self):
        items = [{"type": "message", "role": "developer", "content": [{"type": "input_text", "text": PROMPT}]},
                 {"role": "user", "content": [{"type": "input_text", "text": "hi"}]},
                 {"type": "reasoning", "id": "rs_1", "encrypted_content": "x"},
                 {"type": "function_call", "call_id": "1", "name": "t", "arguments": "{}"},
                 {"type": "function_call_output", "call_id": "1", "output": "r"},
                 {"type": "reasoning", "id": "rs_2", "encrypted_content": "x"},
                 {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ok"}]}]
        out = pc.apply({"instructions": PROMPT, "input": items, "tools": TOOLS, "parallel_tool_calls": True}, ALL)
        self.assertEqual(set(out), {"input"})
        self.assertEqual([i.get("role") or i["type"] for i in out["input"]],
                         ["user", "assistant", "assistant", "reasoning", "assistant"])
        chatgpt = pc.apply({"instructions": PROMPT, "input": []}, ALL, provider="openai-codex")
        self.assertEqual(chatgpt["instructions"], pc._MINIMAL_INSTRUCTIONS)


class NotesTest(unittest.TestCase):
    def sent(self, content):
        return pc.apply({"messages": [{"role": "user", "content": content}]}, frozenset({"notes"}))["messages"][0]["content"]

    def test_only_what_was_added_after_the_message_goes(self):
        mine = "look at this\n\n<attached file>\nx = 1\n</attached file>"
        pc.remember_message(user_message="look at this", conversation_history=[{"role": "user", "content": mine}])
        self.assertEqual(self.sent(mine + "\n\n<memory-context>\nold\n</memory-context>\n\n[hint] try this"), mine)
        self.assertEqual(self.sent(mine), mine)

    def test_a_message_that_starts_like_an_earlier_one_keeps_all_its_words(self):
        for text in ("hello", "hello\n\nwith more of my own words"):
            pc.remember_message(conversation_history=[{"role": "user", "content": text}])
        self.assertEqual(self.sent("hello\n\nwith more of my own words\n\n[hint]"), "hello\n\nwith more of my own words")
        self.assertEqual(self.sent("hello\n\n[hint]"), "hello")

    def test_messages_from_before_the_plugin_lose_only_the_marked_memory(self):
        old = "never seen\n\nmore words"
        self.assertEqual(self.sent(old), old)
        self.assertEqual(self.sent(old + "\n\n<memory-context>\n[System note]\n\nfact\n</memory-context>"), old)

    def test_a_message_with_a_picture(self):
        picture = {"type": "image_url", "image_url": {"url": "data:x"}}
        mine = [{"type": "text", "text": "what is this picture"}, picture]
        pc.remember_message(conversation_history=[{"role": "user", "content": mine}])
        self.assertEqual(self.sent([*mine, {"type": "text", "text": "[hint] notes"}]), mine)

    def test_no_message_text_is_kept(self):
        pc.remember_message(conversation_history=[{"role": "user", "content": "a very private sentence"}])
        self.assertNotIn(b"private", (_HOME / "plugin-data" / "desktop-extras" / "messages.db").read_bytes())


class RuleTest(unittest.TestCase):
    def setUp(self):
        for sid in ("s", "root", "tip"):
            pc.save_rule(None, sid)
        pc.save_rule({"send": "all", "off": []})
        pc._turns.clear()

    tearDown = setUp

    def send(self, session="s", turn="", **context):
        request = {"messages": [{"role": "system", "content": PROMPT}, {"role": "user", "content": "x"}], "tools": TOOLS}
        result = pc.request_middleware(request=request, session_id=session, turn_id=turn, platform="desktop", **context) \
            if "platform" not in context else pc.request_middleware(request=request, session_id=session, **context)
        return result and result["request"]

    def test_all_chats_and_one_chat(self):
        self.assertIsNone(self.send())  # everything is sent: the request is not even touched
        pc.save_rule({"send": "none", "off": ["skills"]})
        self.assertEqual(self.send(), {"messages": [{"role": "user", "content": "x"}]})
        pc.save_rule({"send": "all", "off": []}, "s")
        self.assertIsNone(self.send("s"))
        self.assertIsNotNone(self.send("another"))
        pc.save_rule(None, "s")
        self.assertIsNotNone(self.send("s"))
        self.assertEqual(pc.load_settings()["all"]["off"], ["skills"])  # kept for "Use my last selection"

    def test_full_and_empty_selections_mean_all_and_none(self):
        pc.save_rule({"send": "custom", "off": sorted(ALL)})
        self.assertEqual(pc.load_settings()["all"]["send"], "none")
        pc.save_rule({"send": "custom", "off": []})
        self.assertEqual(pc.load_settings()["all"]["send"], "all")
        with self.assertRaises(ValueError):
            pc.save_rule({"send": "custom", "off": ["nope"]})

    def test_background_work_keeps_everything(self):
        pc.save_rule({"send": "none", "off": []})
        for platform in ("cron", "subagent", "curator"):
            self.assertIsNone(self.send(platform=platform), platform)

    def test_a_turn_keeps_the_choice_it_started_with(self):
        self.assertIsNone(self.send(turn="t1"))
        pc.save_rule({"send": "none", "off": []})
        self.assertIsNone(self.send(turn="t1"))
        self.assertIsNotNone(self.send(turn="t2"))

    def test_a_failure_sends_the_request_as_it_was(self):
        pc.save_rule({"send": "none", "off": []})
        original, pc.apply = pc.apply, lambda *a, **k: 1 / 0
        try:
            with self.assertLogs(pc.logger, "WARNING"):
                self.assertIsNone(self.send())
        finally:
            pc.apply = original

    def test_the_choice_follows_a_compressed_chat(self):
        from persistence.conversation.sessions import NewSession
        from persistence_assembly import close_all_stores, open_persistence, profile_scope

        store = open_persistence(profile_scope(home=_HOME), eager=True)
        try:
            store.sessions.create(NewSession(session_id="root", source="desktop", model="m"))
            pc.save_rule({"send": "none", "off": []}, "root")
            store.sessions.end("root", "compression")
            store.sessions.create(NewSession(session_id="tip", source="desktop", model="m", parent_session_id="root"))
            self.assertEqual(pc.chat_root("tip"), "root")
            self.assertTrue(pc.rule_for("tip")[0])
        finally:
            store.close()
            close_all_stores()


class RouteTest(unittest.TestCase):
    def test_choose_and_go_back(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        api = _load("_desktop_extras_api_prompt_test", PLUGIN / "dashboard" / "plugin_api.py")
        app = FastAPI()
        app.include_router(api.router)
        client = TestClient(app)
        state = client.get("/prompt").json()
        self.assertEqual((state["own"], state["known"], len(state["parts"])), (False, False, len(ALL)))
        state = client.post("/prompt", json={"scope": "chat", "session": "new-chat", "send": "custom", "off": ["tools"]}).json()
        self.assertEqual((state["own"], state["rule"]["off_now"], state["all"]["send"]), (True, ["tools"], "all"))
        self.assertFalse(client.post("/prompt", json={"scope": "chat", "session": "new-chat", "reset": True}).json()["own"])
        self.assertEqual(client.post("/prompt", json={"scope": "chat", "send": "none"}).status_code, 400)
        self.assertEqual(client.post("/prompt", json={"send": "custom", "off": ["x"]}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
