"""Runs the script the way an agent does, as a separate command, against a fake OpenGateway."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from unittest import mock

from fake_gateway import (
    ECO, HAIKU, KEY, LUNA, MODELS, MP3, MP4, WAV, Gateway, error, hang_up, png, slow,
)  # fmt: skip

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import og_http  # noqa: E402
import og_local  # noqa: E402
import opengateway  # noqa: E402

SOL = "openai/gpt-6-sol"
SCRIPT = os.path.join(ROOT, "scripts", "opengateway.py")


class Case(unittest.TestCase):
    def setUp(self):
        self.folder = os.path.realpath(tempfile.mkdtemp(prefix="og-skill-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.home, self.work = self.make("home"), self.make("work")
        self.gateway = Gateway()
        self.addCleanup(self.gateway.close)
        self.save_key(KEY)

    def make(self, name):
        path = os.path.join(self.folder, name)
        os.makedirs(path)
        return path

    def save_key(self, key):
        path = os.path.join(self.home, ".config", "opengateway", "key")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(key + "\n")
        return path

    def environment(self):
        env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        env.pop("OPENGATEWAY_API_KEY", None)
        env.update(HOME=self.home, USERPROFILE=self.home, OPENGATEWAY_BASE_URL=self.gateway.url)
        return env

    def start(self, *args, cwd=None, **env):
        return subprocess.Popen(
            [sys.executable, SCRIPT, *args],
            cwd=cwd or self.work,
            env={**self.environment(), **env},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def run_it(self, *args, code=0, stdin=b"", **more):
        process = self.start(*args, **more)
        out, err = (raw.decode("utf-8") for raw in process.communicate(stdin, timeout=60))
        self.assertEqual(process.returncode, code, f"{args}\n{out}\n{err}")
        self.assertNotIn(KEY, out + err)
        self.assertNotIn("Traceback", err)
        return out, err

    def result(self, *args, **more):
        return json.loads(self.run_it(*args, **more)[0])

    def error(self, *args, code=1, **more):
        return self.run_it(*args, code=code, **more)[1]

    def file(self, name, raw):
        path = os.path.join(self.folder, name)
        with open(path, "wb") as handle:
            handle.write(raw if isinstance(raw, bytes) else raw.encode("utf-8"))
        return path

    def read(self, path):
        with open(path, "rb") as handle:
            return handle.read()

    def records(self):
        folder = os.path.join(self.home, ".config", "opengateway", "requests")
        return [os.path.join(folder, name) for name in sorted(os.listdir(folder))]

    def record_fails(self, path):
        """Let the request to ``path`` succeed, and the record of it fail as on a broken disk."""

        def rule(http, body):
            folder = os.path.join(self.home, ".config", "opengateway", "requests")
            shutil.rmtree(folder)
            with open(folder, "w"):
                pass
            self.gateway.answer(http, path, body)

        self.gateway.next(path, rule)

    def sent(self, path, index=-1):
        return json.loads(self.gateway.posts(path)[index][3])


class KeyTest(Case):
    def test_missing_key_says_what_to_do(self):
        os.unlink(self.save_key(KEY))
        said = self.error("balance")
        self.assertIn("outside the sandbox", said)
        self.assertIn(f'"{SCRIPT}" login', said)
        self.assertEqual(self.gateway.requests, [])

    def test_environment_variable_wins(self):
        self.save_key("another-key-1234")
        self.assertEqual(self.result("balance", OPENGATEWAY_API_KEY=KEY)["balance"], 12.34)

    def test_login_is_refused_without_a_terminal(self):
        path = self.save_key(KEY)
        os.unlink(path)
        self.assertIn("own terminal", self.error("login", stdin=KEY.encode()))
        self.assertFalse(os.path.exists(path))

    @unittest.skipIf(os.name == "nt", "needs a Unix terminal")
    def test_login_hides_checks_and_protects_the_key(self):
        path = self.save_key(KEY)
        os.unlink(path)
        code, shown = self.type_in("login", "wrong-key-123456")
        self.assertEqual(code, 1, shown)
        self.assertFalse(os.path.exists(path))
        code, shown = self.type_in("login", KEY)
        self.assertEqual(code, 0, shown)
        self.assertIn("The balance is $12.34", shown)
        self.assertNotIn(KEY, shown)
        self.assertEqual(self.read(path).decode().strip(), KEY)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(self.result("balance")["balance"], 12.34)

    def type_in(self, command, words):
        import pty

        terminal, inner = pty.openpty()
        process = subprocess.Popen(
            [sys.executable, SCRIPT, command],
            cwd=self.work,
            env=self.environment(),
            stdin=inner,
            stdout=inner,
            stderr=inner,
            start_new_session=True,
        )
        os.close(inner)
        shown = b""
        while b"hidden" not in shown:
            shown += os.read(terminal, 1024)
        os.write(terminal, words.encode() + b"\n")
        while True:
            try:
                more = os.read(terminal, 1024)
            except OSError:  # How Linux reports the end of a terminal.
                break
            if not more:
                break
            shown += more
        os.close(terminal)
        return process.wait(), shown.decode()

    def test_key_in_an_error_or_a_prompt_stays_here(self):
        self.gateway.next("/credits", error(400, "odd", f"bad header Bearer {KEY}"))
        self.assertIn("[API key]", self.error("balance"))
        self.assertIn("key itself", self.error("chat", f"What is {KEY}?"))
        self.assertEqual(self.gateway.posts("/chat/completions"), [])

    def test_plain_http_is_refused(self):
        said = self.error("balance", OPENGATEWAY_BASE_URL="http://example.com/v1")
        self.assertIn("https://", said)


class ChatTest(Case):
    def test_answer_and_details_are_apart(self):
        out, err = self.run_it("chat", "안녕 😀", "--system", "Be brief", "--effort", "low")
        self.assertEqual(out.strip(), "You said: 안녕 😀")
        details = json.loads(err)
        self.assertEqual((details["cost_usd"], details["id"]), ("0.0001", "chatcmpl-1"))
        self.assertEqual(details["model"], ECO)
        self.assertNotIn("instead_of", details)
        self.assertNotIn("note", details)
        body = self.sent("/chat/completions")
        self.assertEqual((body["model"], body["extra"]), (ECO, {"fallbacks": [LUNA, HAIKU]}))
        self.assertEqual(body["messages"][0], {"role": "system", "content": "Be brief"})
        self.assertEqual(body["reasoning_effort"], "low")

    def test_files_stdin_and_pictures(self):
        notes = self.file("notes.md", "첫 줄\n둘째 줄")
        windows = self.file("windows.txt", "윈도우".encode("utf-16"))
        self.run_it("chat", "-", "--file", notes, "--file", windows, stdin="요약해줘".encode())
        asked = self.sent("/chat/completions")["messages"][0]["content"]
        expected = "요약해줘\n\n--- notes.md ---\n첫 줄\n둘째 줄\n\n--- windows.txt ---\n윈도우"
        self.assertEqual(asked, expected)
        self.run_it("chat", "What is this?", "--image", self.file("a.png", png()))
        content = self.sent("/chat/completions")["messages"][0]["content"]
        self.assertTrue(content[0]["image_url"]["url"].startswith("data:image/png;base64,"))

    def test_out_saves_instead_of_printing(self):
        self.run_it("chat", "hello")
        result = self.result("chat", "hello", "--out", "answer.txt")
        self.assertEqual(result["saved_to"], [os.path.join(self.work, "answer.txt")])
        self.assertEqual(self.read(result["saved_to"][0]), b"You said: hello")
        self.assertIn("nothing was billed now", result["note"])
        self.assertEqual(len(self.gateway.posts("/chat/completions")), 1)

    def test_model_that_only_has_responses(self):
        # On chat completions OpenGateway would pass over it and let a stand-in answer.
        out, err = self.run_it("chat", "hi", "--model", "openai/gpt-6-sol", "--max-tokens", "50")
        self.assertEqual(out.strip(), "Hello from responses")
        details = json.loads(err)
        self.assertEqual(details["model"], "openai/gpt-6-sol")
        self.assertEqual(details["estimated_cost_usd"], "0.000044")
        self.assertEqual(self.sent("/responses")["max_output_tokens"], 50)
        self.assertEqual(self.gateway.posts("/chat/completions"), [])
        self.gateway.next("/models", error(500, ""))
        self.run_it("chat", "ho", "--model", "openai/gpt-6-sol", "--fallback", "none")
        self.assertEqual(len(self.gateway.posts("/responses")), 2)

    def test_token_limit_must_be_positive(self):
        for model in (ECO, SOL):
            for limit in ("0", "-5", "1.5", "many"):
                said = self.error("chat", "hi", "--model", model, f"--max-tokens={limit}", code=2)
                self.assertIn("not a whole number of 1 or more", said)
        self.assertEqual(self.gateway.requests, [])
        self.run_it("chat", "hi", "--max-tokens", "1")
        self.assertEqual(self.sent("/chat/completions")["max_completion_tokens"], 1)
        self.run_it("chat", "hi", "--model", SOL, "--max-tokens", "1")
        self.assertEqual(self.sent("/responses")["max_output_tokens"], 1)

    def test_answer_that_cannot_be_saved_is_printed(self):
        def rule(http, body):
            os.rmdir(os.path.join(self.work, "out"))
            self.gateway.answer(http, "/chat/completions", body)

        self.gateway.next("/chat/completions", rule)
        out, err = self.run_it("chat", "hi", "--out", "out/", code=3)
        self.assertEqual(out.strip(), "You said: hi")
        self.assertIn("could not be saved", err)

    def test_web_search(self):
        self.gateway.next("/responses", error(400, "", "Unknown tool type web_search"))
        out, err = self.run_it("chat", "news?", "--web")
        details = json.loads(err)
        self.assertEqual((details["model"], details["searches"]), (ECO, 1))
        self.assertEqual(details["sources"], ["https://example.com/news"])
        self.assertIn("$0.007 per search", details["note"])
        self.assertIn("see: cost resp_1", details["note"])
        # Claude Haiku's page names no price for a search, so it doesn't stand in unasked.
        self.assertEqual(self.sent("/responses")["extra"], {"fallbacks": [LUNA]})
        self.assertEqual(self.sent("/responses", 0)["tools"], [{"type": "web_search"}])
        self.assertEqual(self.sent("/responses", 1)["tools"], [{"type": "web_search_preview"}])
        self.assertEqual(self.sent("/responses")["tool_choice"], "required")

    def test_answer_without_a_search_is_marked(self):
        done = {"id": "resp_2", "model": ECO, "status": "completed", "output": []}
        events = [
            {"type": "response.output_text.delta", "delta": "I guess"},
            {"type": "response.completed", "response": done},
        ]
        self.gateway.next("/responses", lambda http, _: http.stream(events, done=False))
        note = json.loads(self.run_it("chat", "news?", "--web")[1])["note"]
        self.assertIn("Nothing shows that the model searched", note)

    def test_broken_stream_keeps_what_came_and_is_not_repeated(self):
        events = [{"id": "chatcmpl-9", "choices": [{"delta": {"content": "Half an ans"}}]}]
        self.gateway.next("/chat/completions", lambda http, _: http.stream(events, done=False))
        said = self.error("chat", "hi", code=3)
        self.assertIn("Half an ans", said)
        self.assertIn("cost chatcmpl-9", said)
        self.assertIn("may have been billed", self.error("chat", "hi", code=3))
        self.assertEqual(len(self.gateway.posts("/chat/completions")), 1)
        self.run_it("chat", "hi", "--again")
        self.assertEqual(len(self.gateway.posts("/chat/completions")), 2)


class FallbackTest(Case):
    def details(self, *args):
        return json.loads(self.run_it("chat", "hi", *args)[1])

    def lines(self, path="/chat/completions"):
        """Who was asked, in which order, request by request."""
        bodies = [json.loads(request[3]) for request in self.gateway.posts(path)]
        return [[b["model"], *(b.get("extra") or {}).get("fallbacks", [])] for b in bodies]

    def test_the_next_model_answers_and_is_named(self):
        self.gateway.blocked[ECO] = (429, "")
        details = self.details()
        self.assertEqual((details["model"], details["instead_of"]), (LUNA, ECO))
        self.assertIn(f"{ECO} could not answer, so {LUNA} did, at $0.1 in, $0.5", details["note"])
        self.assertIn("instead of $0.03 in, $0.12 out", details["note"])
        self.assertEqual(self.lines(), [[ECO, LUNA, HAIKU]])
        again = self.details()  # The same request gives the same answer, still with its name.
        self.assertEqual((again["model"], again["instead_of"]), (LUNA, ECO))
        self.gateway.blocked[LUNA] = (503, "service_unavailable")
        self.assertEqual(self.details("--again")["model"], HAIKU)

    def test_the_price_is_that_of_the_model_that_answered(self):
        self.gateway.blocked[ECO] = (429, "")
        details = self.details("--web")
        self.assertEqual((details["model"], details["estimated_cost_usd"]), (LUNA, "0.0000022"))
        self.assertIn("could not answer", details["note"])
        self.assertIn("$0.010 per search", details["note"])

    def test_a_name_without_maker_or_with_a_date_is_understood(self):
        for number, (said, model) in enumerate(
            (("gpt-6-luna-2026-10-01", LUNA), ("deepseek-v4.1-flash-eco", ECO), ("else", "else"))
        ):
            events = [{"model": said, "choices": [{"delta": {}, "finish_reason": "stop"}]}]
            self.gateway.next("/chat/completions", lambda http, _, e=events: http.stream(e))
            details = json.loads(self.run_it("chat", f"hi {number}")[1])
            self.assertEqual(details["model"], model)
            self.assertEqual(details.get("instead_of"), ECO if model == LUNA else None)

    def test_all_blocked(self):
        self.gateway.blocked = {ECO: (429, ""), LUNA: (429, ""), HAIKU: (402, "")}
        self.assertIn("HTTP 402", self.error("chat", "hi"))
        self.assertEqual(len(self.lines()), 1)

    def test_switched_off_or_chosen(self):
        self.gateway.blocked[ECO] = (429, "")
        self.assertIn("HTTP 429", self.error("chat", "hi", "--fallback", "none", code=3))
        self.assertEqual(self.lines(), [[ECO]])
        self.assertEqual(self.details("--fallback", HAIKU, "--fallback", LUNA)["model"], HAIKU)
        self.assertEqual(self.lines()[-1], [ECO, HAIKU, LUNA])
        self.details("--model", LUNA)
        self.assertEqual(self.lines()[-1], [LUNA, HAIKU])

    def test_a_chosen_stand_in_that_cannot_help_is_an_error(self):
        for model in ("openai/gpt-6-lunar", "openai/gpt-6-sol", "old/retired"):
            self.assertIn(f"{model} can't stand in", self.error("chat", "hi", "--fallback", model))
        self.assertEqual(self.lines(), [])

    def test_refusals_before_the_start_go_on_by_themselves(self):
        denied = error(401, "model_access_denied")
        for number, refusal in enumerate((denied, error(400, "model_not_found"))):
            self.gateway.next("/chat/completions", refusal)
            details = json.loads(self.run_it("chat", f"hi {number}")[1])
            self.assertEqual((details["model"], details["instead_of"]), (LUNA, ECO))
            self.assertEqual(self.lines()[-2:], [[ECO, LUNA, HAIKU], [LUNA, HAIKU]])
        busy = error(429, "concurrency_limit_exceeded")
        self.gateway.next("/chat/completions", busy, busy, busy)
        self.assertEqual(self.details()["model"], LUNA)

    def test_a_model_that_cannot_search_is_passed_over(self):
        refusal = error(400, "", "This model does not support the web_search tool")
        self.gateway.next("/responses", refusal, refusal)
        details = self.details("--web", "--fallback", LUNA, "--fallback", HAIKU)
        self.assertEqual((details["model"], details["instead_of"]), (LUNA, ECO))
        self.assertEqual(self.lines("/responses")[-1], [LUNA, HAIKU])
        self.assertEqual(self.sent("/responses")["tools"], [{"type": "web_search"}])

    def test_what_must_not_move_on(self):
        self.assertIn("exact ID", self.error("chat", "hi", "--model", "openai/gpt-6-lunar"))
        self.gateway.next("/chat/completions", error(400, "content_filter", "Blocked content"))
        self.assertIn("Blocked content", self.error("chat", "hi"))
        self.gateway.next("/chat/completions", error(500, ""))
        self.assertIn("may already have been billed", self.error("chat", "ho", code=3))
        self.gateway.next("/chat/completions", hang_up)
        self.error("chat", "hu", code=3)
        self.assertEqual(len(self.lines()), 4)

    def test_overloaded_529_moves_on_after_retries(self):
        busy = error(529, "overloaded")
        self.gateway.next("/chat/completions", busy, busy, busy)
        self.assertEqual(self.details()["model"], LUNA)
        self.assertEqual(len(self.lines()), 4)

    def test_maybe_billed_never_switches_endpoint_or_falls_back(self):
        cases = (
            (500, "unsupported_endpoint"),
            (500, "model_access_denied"),
            (500, "model_not_found"),
            (500, "concurrency_limit_exceeded"),
            (529, ""),
            (529, "other"),
        )
        for status, code in cases:
            with self.subTest(status=status, code=code):
                before = len(self.gateway.posts("/chat/completions"))
                self.gateway.next("/chat/completions", error(status, code))
                prompt = f"doubt {status} {code}"
                said = self.error("chat", prompt, code=3)
                self.assertIn("may already have been billed", said)
                self.assertEqual(self.gateway.posts("/responses"), [])
                self.assertEqual(len(self.gateway.posts("/chat/completions")), before + 1)
                again = self.error("chat", prompt, code=3)
                self.assertIn("--again only if", again)
                self.assertEqual(len(self.gateway.posts("/chat/completions")), before + 1)


class CompareTest(Case):
    def ask(self, *args, models=(ECO, LUNA), **more):
        flags = [part for model in models for part in ("--compare", model)]
        return self.run_it("chat", *(args or ["hi"]), *flags, **more)

    def test_answers_come_under_each_other(self):
        self.gateway.blocked[LUNA] = (503, "service_unavailable")
        out, err = self.ask(models=[ECO, LUNA, SOL])
        out = out.replace("\r\n", "\n")  # Windows.
        self.assertIn(f"## {ECO}\n\nYou said: hi\n\n## {LUNA}\n\n(No answer. ", out)
        self.assertTrue(out.strip().endswith(f"## {SOL}\n\nHello from responses"), out)
        details = json.loads(err)
        eco, luna, sol = details["answers"]
        self.assertEqual((eco["model"], eco["cost_usd"]), (ECO, "0.0001"))
        self.assertIn("may already have been billed", luna["error"])
        self.assertEqual((sol["model"], sol["estimated_cost_usd"]), (SOL, "0.000044"))
        self.assertEqual(details["partial_estimated_total_cost_usd"], "0.000144")
        self.assertEqual(details["unpriced_models"], [LUNA])  # It may have been billed.
        bodies = [json.loads(r[3]) for r in self.gateway.posts("/chat/completions")]
        self.assertEqual([body for body in bodies if "extra" in body], [])  # Nobody stands in.
        again = json.loads(self.ask(models=[ECO, LUNA, SOL])[1])
        self.assertIn("nothing was billed now", again["note"])
        self.assertEqual(len(self.gateway.posts("/chat/completions")), 2)

    def test_the_models_are_asked_at_the_same_time(self):
        both = threading.Barrier(2, timeout=15)

        def rule(http, body):
            both.wait()
            self.gateway.answer(http, "/chat/completions", body)

        self.gateway.next("/chat/completions", rule, rule)
        self.assertEqual(json.loads(self.ask()[1])["total_cost_usd"], "0.0002")

    def test_no_model_answers(self):
        self.gateway.blocked = {ECO: (402, ""), LUNA: (402, "")}
        said = self.ask(code=1)[1]
        self.assertIn("No model answered", said)
        self.assertEqual(said.count("HTTP 402"), 2)
        self.gateway.blocked[LUNA] = (503, "")
        self.assertIn("No model answered", self.ask(code=3)[1])

    def test_the_price_has_a_total(self):
        shown = json.loads(self.ask("안녕" * 500, "--max-tokens", "1000", "--dry-run")[0])
        eco, luna = shown["models"]
        self.assertEqual((eco["model"], luna["model"]), (ECO, LUNA))
        self.assertEqual(eco["estimated_input_cost_usd"], "0.00003003")
        self.assertEqual(eco["estimated_cost_at_full_length_usd"], "0.00015003")
        self.assertEqual(shown["total_estimated_input_cost_usd"], "0.00013013")
        self.assertEqual(shown["total_estimated_cost_at_full_length_usd"], "0.00075013")
        self.assertEqual([r for r in self.gateway.requests if r[0] == "POST"], [])

    def without_price(self, model, *names):
        """Let the catalog leave out prices of ``model``."""
        models = json.loads(json.dumps(MODELS))
        pricing = next(m for m in models if m["id"] == model)["pricing"]
        for name in names:
            del pricing[name]
        catalog = lambda http, _: http.send(200, {"data": models})  # noqa: E731
        self.gateway.next("/models", catalog)

    def test_a_sum_without_every_price_is_no_total(self):
        for lost in (("prompt", "completion"), ("completion",)):
            self.without_price(SOL, *lost)
            details = json.loads(self.ask(" ".join(lost), models=[ECO, SOL])[1])
            self.assertEqual(details["partial_estimated_total_cost_usd"], "0.0001")
            self.assertEqual(details["unpriced_models"], [SOL])
            self.assertIn(f"the cost of {SOL} is not known", details["note"])
            self.assertEqual([name for name in details if name.endswith("total_cost_usd")],
                             ["partial_estimated_total_cost_usd"])  # fmt: skip
            self.assertNotIn("estimated_cost_usd", details["answers"][1])

    def searching(self, *counts):
        """Let the models asked first answer after that many searches each."""

        def rule(http, body):
            asked = json.loads(body)["model"]
            response = {
                "id": "resp_1", "model": asked, "status": "completed",
                "output": [{"type": "web_search_call"}] * counts[[ECO, LUNA].index(asked)],
                "usage": {"input_tokens": 2, "output_tokens": 4},
            }  # fmt: skip
            events = [
                {"type": "response.output_text.delta", "delta": "News"},
                {"type": "response.completed", "response": response},
            ]
            http.stream(events, done=False)

        self.gateway.next("/responses", *[rule] * len(counts))

    def test_known_search_prices_are_in_the_total(self):
        details = json.loads(self.ask("news?", "--web")[1])
        self.assertEqual(details["estimated_total_cost_usd"], "0.01700274")
        self.assertIn("includes $0.017 for web searches", details["note"])
        self.assertNotIn("unpriced_searches", details)
        self.searching(3, 2)
        details = json.loads(self.ask("more news?", "--web")[1])
        self.assertEqual(details["estimated_total_cost_usd"], "0.04100274")

    def test_unknown_search_prices_make_the_total_partial(self):
        details = json.loads(self.ask("news?", "--web", models=[ECO, SOL])[1])
        self.assertEqual(details["partial_estimated_total_cost_usd"], "0.00704454")
        self.assertNotIn("estimated_total_cost_usd", details)
        self.assertEqual(details["unpriced_searches"], [SOL])
        self.assertNotIn("unpriced_models", details)
        self.assertIn(f"leaves out what web searches cost with {SOL}", details["note"])

    def test_searches_that_were_not_counted_make_the_total_partial(self):
        self.searching(1, 0)
        details = json.loads(self.ask("news?", "--web")[1])
        self.assertEqual(details["partial_estimated_total_cost_usd"], "0.00700274")
        self.assertEqual(details["unpriced_searches"], [LUNA])

    def test_reported_costs_have_the_searches_in_them(self):
        def rule(http, body):
            done = {"id": "r", "status": "completed", "output": [{"type": "web_search_call"}],
                    "usage": {"input_tokens": 2, "output_tokens": 4, "cost": 0.01}}  # fmt: skip
            http.stream([{"type": "response.completed", "response": done}], done=False)

        self.gateway.next("/responses", rule, rule)
        details = json.loads(self.ask("news?", "--web")[1])
        self.assertEqual(details["total_cost_usd"], "0.02")
        self.assertNotIn("note", details)

    def test_the_price_beforehand_leaves_out_searches(self):
        shown = json.loads(self.ask("hi", "--web", "--max-tokens", "10", "--dry-run")[0])
        self.assertEqual(shown["partial_total_estimated_cost_at_full_length_usd"], "0.00000633")
        self.assertEqual([name for name in shown if name.startswith("total_")], [])
        self.assertEqual(shown["unpriced_searches"], [ECO, LUNA])
        self.assertIn("leaves out what web searches cost", shown["note"])

    def test_a_refused_model_cost_nothing_and_leaves_the_total_whole(self):
        self.gateway.blocked[LUNA] = (402, "")
        details = json.loads(self.ask()[1])
        self.assertEqual(details["total_cost_usd"], "0.0001")
        self.assertNotIn("unpriced_models", details)

    def test_the_price_beforehand_names_models_without_one(self):
        self.without_price(LUNA, "prompt", "completion")
        shown = json.loads(self.ask("hi", "--max-tokens", "10", "--dry-run")[0])
        self.assertEqual(shown["unpriced_models"], [LUNA])
        self.assertIn("There is no full total", shown["note"])
        self.assertEqual(shown["partial_total_estimated_input_cost_usd"], "0.00000003")
        self.assertEqual(shown["partial_total_estimated_cost_at_full_length_usd"], "0.00000123")
        self.assertEqual([name for name in shown if name.startswith("total_")], [])
        # The input alone has a full total when only the price of the output is missing.
        self.without_price(LUNA, "completion")
        shown = json.loads(self.ask("hi", "--max-tokens", "10", "--dry-run")[0])
        self.assertEqual(shown["total_estimated_input_cost_usd"], "0.00000013")
        self.assertIn("partial_total_estimated_cost_at_full_length_usd", shown)

    def with_pricing(self, model, pricing):
        """Let the catalog report ``pricing`` for ``model``."""
        models = json.loads(json.dumps(MODELS))
        next(m for m in models if m["id"] == model)["pricing"] = pricing
        catalog = lambda http, _: http.send(200, {"data": models})  # noqa: E731
        self.gateway.next("/models", catalog)

    def test_free_and_zero_input_models_are_priced(self):
        for number, pricing in enumerate(
            ({"prompt": "0", "completion": "0"}, {"prompt": 0, "completion": 0})
        ):
            with self.subTest(pricing=pricing):
                self.with_pricing(SOL, pricing)
                details = json.loads(self.ask(f"free {number}", models=[ECO, SOL])[1])
                self.assertEqual(details["answers"][1]["estimated_cost_usd"], "0")
                self.assertEqual(details["estimated_total_cost_usd"], "0.0001")
                self.assertNotIn("unpriced_models", details)
                self.with_pricing(SOL, pricing)
                args = (f"free {number}", "--max-tokens", "10", "--dry-run")
                shown = json.loads(self.ask(*args, models=[ECO, SOL])[0])
                sol = shown["models"][1]
                self.assertEqual(sol["price"], "$0 in, $0 out per 1M tokens")
                self.assertEqual(sol["estimated_input_cost_usd"], "0")
                self.assertEqual(sol["estimated_cost_at_full_length_usd"], "0")
                self.assertNotIn("unpriced_models", shown)
                self.assertEqual(shown["total_estimated_input_cost_usd"], "0.00000006")
                self.assertEqual(shown["total_estimated_cost_at_full_length_usd"], "0.00000126")
        self.with_pricing(SOL, {"prompt": "0", "completion": "0.00001"})
        shown = json.loads(self.ask("hi", "--max-tokens", "10", "--dry-run", models=[ECO, SOL])[0])
        sol = shown["models"][1]
        self.assertEqual(sol["price"], "$0 in, $10.00 out per 1M tokens")
        self.assertEqual(sol["estimated_input_cost_usd"], "0")
        self.assertEqual(sol["estimated_cost_at_full_length_usd"], "0.0001")
        self.assertNotIn("unpriced_models", shown)
        self.assertEqual(shown["total_estimated_input_cost_usd"], "0.00000003")
        self.assertEqual(shown["total_estimated_cost_at_full_length_usd"], "0.00010123")

    def test_blank_or_invalid_prices_are_unpriced(self):
        for number, bad in enumerate(("", "   ", "free", "nan", "inf", "-0.001", False, True)):
            with self.subTest(bad=bad):
                self.with_pricing(SOL, {"prompt": bad, "completion": "0.00001"})
                details = json.loads(self.ask(f"bad {number}", models=[ECO, SOL])[1])
                sol = details["answers"][1]
                self.assertNotIn("estimated_cost_usd", sol)
                self.assertEqual(sol["price"], "unknown in, $10.00 out per 1M tokens")
                self.assertEqual(details["unpriced_models"], [SOL])
                self.assertEqual(details["partial_estimated_total_cost_usd"], "0.0001")
                self.assertEqual(
                    [name for name in details if name.endswith("total_cost_usd")],
                    ["partial_estimated_total_cost_usd"],
                )
        self.with_pricing(SOL, {"prompt": "", "completion": "0.00001"})
        shown = json.loads(self.ask("hi", "--max-tokens", "10", "--dry-run", models=[ECO, SOL])[0])
        self.assertEqual(shown["unpriced_models"], [SOL])
        self.assertEqual(shown["models"][1]["price"], "unknown in, $10.00 out per 1M tokens")
        self.assertNotIn("estimated_input_cost_usd", shown["models"][1])
        self.assertNotIn("estimated_cost_at_full_length_usd", shown["models"][1])
        self.assertEqual(shown["partial_total_estimated_input_cost_usd"], "0.00000003")
        self.assertEqual(shown["partial_total_estimated_cost_at_full_length_usd"], "0.00000123")
        self.assertEqual([name for name in shown if name.startswith("total_")], [])
        self.with_pricing(SOL, {"prompt": "0.000002", "completion": ""})
        details = json.loads(self.ask("blank out", models=[ECO, SOL])[1])
        self.assertNotIn("estimated_cost_usd", details["answers"][1])
        self.assertEqual(details["answers"][1]["price"], "$2.00 in, unknown out per 1M tokens")
        self.assertEqual(details["unpriced_models"], [SOL])

    def test_zero_cache_read_rate_is_not_billed_at_prompt_price(self):
        self.gateway.cached = 1
        for number, cache_rate in enumerate((0, 0.0, "0")):
            with self.subTest(cache_rate=cache_rate):
                pricing = {
                    "prompt": "0.000002",
                    "completion": "0.00001",
                    "input_cache_read": cache_rate,
                }
                self.with_pricing(SOL, pricing)
                _, err = self.run_it("chat", f"cache {number}", "--model", SOL)
                details = json.loads(err)
                # 1 fresh * 2e-6 + 1 cached * 0 + 4 out * 1e-5 = 0.000042 (not 0.000044).
                self.assertEqual(details["estimated_cost_usd"], "0.000042")

    def test_wrong_choices_cost_nothing(self):
        self.assertIn("--compare alone", self.ask("hi", "--model", HAIKU, code=1)[1])
        self.assertIn("--compare alone", self.ask("hi", "--fallback", HAIKU, code=1)[1])
        self.assertIn("two to five", self.ask(models=[ECO, ECO], code=1)[1])
        self.assertEqual(self.gateway.requests, [])


class ConversationTest(Case):
    def ask(self, prompt, *args, **more):
        return json.loads(self.run_it("chat", prompt, *args, **more)[1])

    def kept(self):
        folder = os.path.join(self.home, ".config", "opengateway", "conversations")
        return [os.path.join(folder, name) for name in sorted(os.listdir(folder))]

    def test_a_chat_is_carried_on(self):
        picture = self.file("a.png", png())
        options = ("--system", "Be brief", "--effort", "low", "--model", LUNA)
        first = self.ask("one", "--image", picture, *options)
        before = self.sent("/chat/completions")
        self.gateway.cached = 2
        second = self.ask("two", "--continue", first["conversation"])
        self.assertEqual((second["tokens_in"], second["tokens_cached"]), (3, 2))
        body = self.sent("/chat/completions")
        # To the letter what went out before, or the cache would not know it.
        length = len(before["messages"])
        self.assertEqual(json.dumps(body["messages"][:length]), json.dumps(before["messages"]))
        self.assertEqual([m["role"] for m in body["messages"][length:]], ["assistant", "user"])
        self.assertEqual((body["model"], body["reasoning_effort"]), (LUNA, "low"))
        self.ask("three", "--continue", second["conversation"], "--model", ECO)
        body = self.sent("/chat/completions")
        self.assertEqual((body["model"], len(body["messages"])), (ECO, 6))

    def test_two_questions_after_one_answer_stay_apart(self):
        first = self.ask("one")["conversation"]
        for prompt in ("two", "other"):
            self.ask(prompt, "--continue", first)
            asked = [m["content"] for m in self.sent("/chat/completions")["messages"]]
            self.assertEqual(asked, ["one", "You said: one", prompt])
        # The same question after the same answer is a repeated command; later on it is a new one.
        again = self.ask("two", "--continue", first)
        self.assertIn("nothing was billed now", again["note"])
        self.ask("two", "--continue", again["conversation"])
        self.assertEqual(len(self.sent("/chat/completions")["messages"]), 5)
        self.assertEqual(len(self.gateway.posts("/chat/completions")), 4)

    def test_a_search_is_carried_on(self):
        first = self.ask("news?", "--web")["conversation"]
        self.ask("more?", "--web", "--continue", first)
        user, answer, _ = self.sent("/responses")["input"]
        self.assertEqual(user["content"], [{"type": "input_text", "text": "news?"}])
        said = [{"type": "output_text", "text": "Hello from responses"}]
        self.assertEqual((answer["role"], answer["content"]), ("assistant", said))

    def test_one_of_several_answers_is_carried_on(self):
        _, sol = self.ask("one", "--compare", ECO, "--compare", SOL)["answers"]
        self.assertEqual(self.ask("two", "--continue", sol["conversation"])["model"], SOL)

    def test_a_stand_in_carries_the_chat_on(self):
        self.gateway.blocked[ECO] = (429, "")
        first = self.ask("one")
        self.assertEqual((first["model"], first["instead_of"]), (LUNA, ECO))
        self.gateway.blocked.clear()
        second = self.ask("two", "--continue", first["conversation"])
        self.assertEqual(second["model"], LUNA)
        self.assertNotIn("instead_of", second)
        body = self.sent("/chat/completions")
        self.assertEqual((body["model"], body["extra"]), (LUNA, {"fallbacks": [HAIKU]}))

    def test_a_stand_in_that_does_not_say_its_name_carries_the_chat_on(self):
        events = [{"choices": [{"delta": {"content": "Hi"}, "finish_reason": "stop"}]}]
        self.gateway.next(
            "/chat/completions", error(401, "model_access_denied"),
            lambda http, _: http.stream(events),
        )  # fmt: skip
        first = self.ask("one")
        self.assertEqual((first["model"], first["instead_of"]), (LUNA, ECO))
        self.assertEqual(self.ask("two", "--continue", first["conversation"])["model"], LUNA)

    def test_the_price_counts_all_turns_as_if_nothing_were_cached(self):
        first = self.ask("a" * 400)["conversation"]
        shown = self.result("chat", "b" * 400, "--continue", first, "--dry-run")
        self.assertEqual(shown["about_input_tokens"], (400 + 10 + 400 + 400) // 4 + 1)
        self.assertIn("As if nothing came from the model's cache", shown["note"])

    def test_cached_tokens_are_cheaper(self):
        self.gateway.cached = 1
        self.assertEqual(self.ask("hi", "--web")["estimated_cost_usd"], "0.00000051")

    def test_chats_are_private_and_expire(self):
        first = self.ask("one")["conversation"]
        second = self.ask("two", "--continue", first)["conversation"]
        for path in self.kept() if os.name != "nt" else ():
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode), 0o700)
        almost, over = time.time() - 23 * 3600, time.time() - 25 * 3600
        for path in self.kept():
            os.utime(path, (almost, almost))
        self.ask("three", "--continue", second)  # Using a chat keeps all of it for another day.
        self.assertTrue(all(os.stat(path).st_mtime > almost + 60 for path in self.kept()))
        os.utime(next(path for path in self.kept() if first in path), (over, over))
        paid = len(self.gateway.posts("/chat/completions"))
        for wrong in (second, "../../key", "0123456789abcdef"):
            said = self.error("chat", "four", "--continue", wrong)
            self.assertIn("has no conversation", said)
        said = self.error("chat", "x", "--continue", self.ask("another")["conversation"], "--system", "y")
        self.assertIn("--system can't change", said)
        self.assertEqual(len(self.gateway.posts("/chat/completions")), paid + 1)

    def test_keeping_chats_can_be_switched_off(self):
        self.assertNotIn("conversation", self.ask("hi", OPENGATEWAY_KEEP_CHATS="off"))
        folder = os.path.join(self.home, ".config", "opengateway", "conversations")
        self.assertFalse(os.path.exists(folder))

    def test_unkept_answers_are_in_no_file_and_not_paid_twice(self):
        off = {"OPENGATEWAY_KEEP_CHATS": "off"}
        several = ("--compare", ECO, "--compare", SOL)
        for args in (("secret question",), ("secret question", *several)):
            self.run_it("chat", *args, **off)
            paid = len(self.gateway.requests)
            for env in (off, {}):
                said = self.error("chat", *args, code=3, **env)
                self.assertIn("answered and billed less than a minute ago", said)
                self.assertIn("Nothing was sent or billed now", said)
            posts = [r for r in self.gateway.requests[paid:] if r[0] == "POST"]
            self.assertEqual(posts, [])
        for path in self.records():
            self.assertEqual(sorted(json.loads(self.read(path))), ["at", "kind", "state"])
        for folder, _, names in os.walk(self.home):
            for name in names:
                raw = self.read(os.path.join(folder, name))
                for words in (b"You said", b"secret question", b"Hello from"):
                    self.assertNotIn(words, raw)
        self.assertEqual(self.run_it("chat", "secret question", "--again", **off)[0].strip(),
                         "You said: secret question")  # fmt: skip
        self.assertEqual(len(self.gateway.posts("/chat/completions")), 3)

    def test_other_results_are_still_kept_then(self):
        recording = self.file("a.mp3", MP3)
        for _ in range(2):
            self.run_it("transcribe", recording, OPENGATEWAY_KEEP_CHATS="off")
        self.assertEqual(len(self.gateway.posts("/audio/transcriptions")), 1)

    def test_an_answer_that_cannot_be_kept_still_arrives(self):
        self.file(os.path.join("home", ".config", "opengateway", "conversations"), "in the way")
        out, err = self.run_it("chat", "hi")
        self.assertEqual(out.strip(), "You said: hi")
        self.assertIn("can't be carried on", json.loads(err)["note"])


class MoneyTest(Case):
    def test_only_a_request_that_was_turned_away_goes_out_again(self):
        self.gateway.next(
            "/decisions",
            error(429, "concurrency_limit_exceeded", headers=[("Retry-After", "1")]),
            error(529, "overloaded"),
        )
        self.run_it("decide", "text", "--ask", "Is it?")
        self.assertEqual(len(self.gateway.posts("/decisions")), 3)
        for status, code, exit_code in ((500, "", 3), (429, "budget_exceeded", 3), (400, "x", 1)):
            self.gateway.next("/decisions", error(status, code))
            before = len(self.gateway.posts("/decisions"))
            self.error("decide", f"text {status}", "--ask", "Is it?", code=exit_code)
            self.assertEqual(len(self.gateway.posts("/decisions")), before + 1)

    def test_non_overloaded_529_and_unexpected_statuses_preserve_sent_record(self):
        cases = (
            (529, ""),
            (529, "other"),
            (429, ""),
            (429, "rate_limit_exceeded"),
            (499, ""),
            (409, "conflict"),
            (408, ""),
            (302, ""),
        )
        for status, code in cases:
            with self.subTest(status=status, code=code):
                before = len(self.gateway.posts("/decisions"))
                if status == 302:
                    rule = lambda http, _: http.send(  # noqa: E731
                        302, b"", headers=[("Location", "/elsewhere")]
                    )
                else:
                    rule = error(status, code)
                self.gateway.next("/decisions", rule)
                text = f"doubt {status} {code}"
                said = self.error("decide", text, "--ask", "Is it?", code=3)
                self.assertIn("may already have been billed", said)
                self.assertEqual(len(self.gateway.posts("/decisions")), before + 1)
                again = self.error("decide", text, "--ask", "Is it?", code=3)
                self.assertIn("--again only if", again)
                self.assertEqual(len(self.gateway.posts("/decisions")), before + 1)
        # Explicitly rejected 4xx (including 451) and budget_unavailable are not MAYBE_BILLED.
        self.gateway.next("/decisions", error(451, "legal"))
        said = self.error("decide", "legal text", "--ask", "Is it?", code=1)
        self.assertNotIn("may already have been billed", said)
        self.assertIn("answers", self.result("decide", "legal text", "--ask", "Is it?"))
        before = len(self.gateway.posts("/decisions"))
        self.gateway.next("/decisions", error(503, "budget_unavailable"))
        self.assertIn("answers", self.result("decide", "budget retry", "--ask", "Is it?"))
        self.assertEqual(len(self.gateway.posts("/decisions")), before + 2)

    def test_lost_answer_blocks_the_same_request(self):
        self.gateway.next("/images/generations", hang_up)
        self.assertIn("may already have been billed", self.error("image", "a cat", code=3))
        self.assertIn("--again only if", self.error("image", "a cat", code=3))
        self.assertEqual(len(self.gateway.posts("/images/generations")), 1)
        self.result("image", "a dog")
        self.result("image", "a cat", "--again")
        self.assertEqual(len(self.gateway.posts("/images/generations")), 3)

    def test_refused_request_can_be_repeated(self):
        self.gateway.next("/images/generations", error(402, "insufficient_balance"))
        self.assertIn("balance is used up", self.error("image", "a cat"))
        self.assertIn("saved_to", self.result("image", "a cat"))

    def test_killed_command_blocks_the_same_request(self):
        answer = slow(3, lambda http, body: http.send(200, MP3, "audio/mpeg"))
        self.gateway.next("/audio/speech", answer)
        process = self.start("speak", "hello")
        while not self.gateway.posts("/audio/speech"):
            time.sleep(0.05)
        self.assertIn("still running", self.error("speak", "hello", code=3))
        self.assertIn("still running", self.error("speak", "hello", "--again", code=3))
        process.kill()
        process.communicate()
        self.assertIn("less than a minute ago", self.error("speak", "hello", code=3))
        self.assertEqual(len(self.gateway.posts("/audio/speech")), 1)

    def start_together(self, *args, count=6):
        """Start the same command several times. The answer waits until all but one have ended."""
        ended = threading.Event()

        def rule(http, body):
            ended.wait(60)
            self.gateway.answer(http, "/images/generations", body)

        self.gateway.next("/images/generations", *[rule] * count)
        before = len(self.gateway.posts("/images/generations"))
        commands = [self.start(*args) for _ in range(count)]
        until = time.monotonic() + 30
        while sum(c.poll() is not None for c in commands) < count - 1 and time.monotonic() < until:
            time.sleep(0.05)
        ended.set()
        said = [command.communicate(timeout=60)[1].decode("utf-8") for command in commands]
        self.gateway.rules.clear()
        codes = sorted(command.returncode for command in commands)
        self.assertEqual(codes, [0] + [3] * (count - 1), said)
        self.assertEqual(sum("still running" in words for words in said), count - 1, said)
        self.assertEqual(len(self.gateway.posts("/images/generations")), before + 1)

    def test_commands_that_start_together_pay_once(self):
        self.start_together("image", "a cat")
        # The record of an earlier request that no longer counts must not open the way for two.
        record = json.loads(self.read(self.records()[0]))
        with open(self.records()[0], "w", encoding="utf-8") as handle:
            json.dump({**record, "at": time.time() - 2 * 3600}, handle)
        self.start_together("image", "a cat")
        self.start_together("image", "a cat", "--again")
        self.assertIn("nothing was billed now", self.result("image", "a cat")["note"])

    def test_result_arrives_though_its_record_fails(self):
        self.record_fails("/videos")
        out, err = self.run_it("video", "waves", code=3)
        self.assertEqual(json.loads(out)["job_id"], "video_1")
        self.assertIn("video-status video_1", json.loads(out)["next"])
        self.assertIn("carried out and billed", err)
        self.assertIn("don't send it again", err)

    def test_answer_arrives_though_its_record_fails(self):
        self.record_fails("/chat/completions")
        out, err = self.run_it("chat", "hi", code=3)
        self.assertEqual(out.strip(), "You said: hi")
        self.assertIn("carried out and billed", err)

    def test_full_disk_after_paying_still_blocks_the_same_request(self):
        work = mock.Mock(return_value={"job_id": "video_9"})
        replace, calls = os.replace, []

        def full(source, target):
            calls.append(target)
            if len(calls) == 2:  # The first one notes that the request goes out.
                raise OSError(28, "No space left on device")
            replace(source, target)

        self.addCleanup(og_local.unrecorded.clear)
        with mock.patch.object(og_local, "home", return_value=self.home):
            with mock.patch("os.replace", full):
                result, new = og_local.once("video", ["waves"], work)
            self.assertEqual((result, new), ({"job_id": "video_9"}, True))
            self.assertIn("No space left", og_local.unrecorded[0])
            self.assertEqual(len(os.listdir(os.path.join(self.home, "requests"))), 1)
            with self.assertRaises(og_local.Stop) as caught:
                og_local.once("video", ["waves"], work)
        self.assertEqual(caught.exception.code, og_local.MAYBE_BILLED)
        self.assertEqual(work.call_count, 1)

    def test_lock_files_do_not_pile_up(self):
        for number in range(3):
            self.run_it("chat", f"hi {number}")
        folder = os.path.join(self.home, ".config", "opengateway", "locks")
        self.assertLessEqual(len(os.listdir(folder)), 2)

    def test_same_request_gives_the_same_result(self):
        first = self.result("image", "a cat")
        again = self.result("image", "a cat")
        self.assertEqual(first["saved_to"], again["saved_to"])
        self.assertIn("nothing was billed now", again["note"])
        self.assertNotIn("estimated_cost_usd", again)
        elsewhere = self.result("image", "a cat", "--out", os.path.join(self.folder, "copy.png"))
        self.assertEqual(self.read(elsewhere["saved_to"][0]), png())
        self.assertEqual(len(self.gateway.posts("/images/generations")), 1)
        os.unlink(first["saved_to"][0])
        self.result("image", "a cat")
        self.assertEqual(len(self.gateway.posts("/images/generations")), 2)

    def test_dry_run_shows_the_price_and_sends_nothing(self):
        picture = self.file("a.png", png())
        for args, price in (
            (("video", "waves", "--seconds", "10"), "0.8"),
            (("video", "waves", "--resolution", "480p", "--image", picture), "0.228"),
            (("speak", "가" * 1000), "0.01"),
            (("image", "a cat", "--n", "3"), "0.03"),
        ):
            self.assertEqual(self.result(*args, "--dry-run")["estimated_cost_usd"], price)
        shown = self.result("chat", "hi", "--dry-run")
        self.assertIn("$0.03 in, $0.12 out", shown["price"])
        self.assertEqual([spare["model"] for spare in shown["if_blocked"]], [LUNA, HAIKU])
        self.assertIn("$0.1 in, $0.5 out", shown["if_blocked"][0]["price"])
        os.unlink(self.save_key(KEY))
        self.assertEqual(self.result("video", "waves", "--dry-run")["estimated_cost_usd"], "0.48")
        self.assertEqual([r for r in self.gateway.requests if r[0] == "POST"], [])

    def test_result_survives_a_missing_price(self):
        self.gateway.next("/models", error(500, ""))
        result = self.result("decide", "text", "--ask", "Is it?")
        self.assertEqual(result["answers"]["q1"]["probability_of_yes"], 0.9)

    def test_unreachable(self):
        said = self.error("image", "a cat", OPENGATEWAY_BASE_URL="http://127.0.0.1:9/v1")
        self.assertIn("Nothing was sent or billed", said)
        self.assertIn("outside the sandbox", said)
        self.result("image", "a cat")


class MediaTest(Case):
    def test_speak(self):
        result = self.result("speak", "안녕하세요", "--out", "hi.wav")
        self.assertEqual(result["saved_to"], [os.path.join(self.work, "hi.wav")])
        self.assertEqual(self.read(result["saved_to"][0]), WAV)
        self.assertEqual((result["voice"], result["estimated_cost_usd"]), ("sohee", "0.00005"))
        self.assertEqual(self.sent("/audio/speech")["response_format"], "wav")
        script = self.file("script.txt", "Hello there")
        self.assertTrue(self.result("speak", "--file", script)["saved_to"][0].endswith(".mp3"))
        self.assertEqual(self.sent("/audio/speech")["voice"], "ryan")

    def test_transcribe(self):
        recording = self.file("회의.mp3", MP3)
        out, err = self.run_it("transcribe", recording, "--language", "ko")
        self.assertEqual(out.strip(), "안녕하세요")
        self.assertIn("$0.002 per minute", json.loads(err)["price"])
        body = self.gateway.posts("/audio/transcriptions")[0][3]
        self.assertIn('filename="회의.mp3"'.encode(), body)
        self.assertIn(MP3, body)

    def test_images(self):
        result = self.result("image", "a cat", "--n", "2", "--size", "portrait", "--out", "art/")
        self.assertEqual(len(set(result["saved_to"])), 2)
        self.assertEqual(result["estimated_cost_usd"], "0.02")
        self.assertEqual(self.sent("/images/generations")["size"], "1024x1536")
        source = self.file("cat.png", png())
        edited = self.result("image", "make it blue", "--from", source, "--from", source)
        self.assertEqual(self.read(edited["saved_to"][0]), png())
        self.assertEqual(self.gateway.posts("/images/edits")[0][3].count(b'name="image"'), 2)

    def by_address(self, *files):
        """Answer with addresses at which ``files`` are found."""
        address = self.gateway.url + "/files/{}"
        for number, raw in enumerate(files):
            self.gateway.next(f"/files/{number}", lambda http, _, raw=raw: http.send(200, raw))
        data = [{"url": address.format(number)} for number in range(len(files))]
        data.append({"url": "http://10.0.0.1/x.png"})
        self.gateway.next("/images/generations", lambda http, _: http.send(200, {"data": data}))

    def test_image_by_address(self):
        self.by_address(png())
        result = self.result("image", "a cat", "--n", "2")
        self.assertEqual(self.read(result["saved_to"][0]), png())
        self.assertIn("Only 1 of 2", result["note"])

    def test_every_kind_of_picture_gets_its_own_extension(self):
        webp = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 40
        kinds = {".png": png(), ".jpg": b"\xff\xd8\xff\xe0" + b"\x00" * 40, ".webp": webp}
        self.by_address(*kinds.values())
        fetched = self.result("image", "a cat", "--n", "3", "--out", "cat.png")["saved_to"]
        data = [{"b64_json": base64.b64encode(raw).decode()} for raw in kinds.values()]
        self.gateway.next("/images/generations", lambda http, _: http.send(200, {"data": data}))
        sent = self.result("image", "a dog", "--n", "3", "--out", "dog.png")["saved_to"]
        for paths in (fetched, sent):
            self.assertEqual([os.path.splitext(path)[1] for path in paths], list(kinds))
            self.assertEqual([self.read(path) for path in paths], list(kinds.values()))

    def test_what_is_not_a_picture_is_not_saved(self):
        broken = (MP4, b"<html>Sorry</html>", b'{"error": "expired"}', b"\x89PN")
        for number, raw in enumerate(broken):
            self.by_address(raw)
            self.error("image", f"a cat {number}", code=3)
            self.by_address(raw, png())
            result = self.result("image", f"cats {number}", "--n", "2")
            self.assertEqual([self.read(path) for path in result["saved_to"]], [png()])
            self.assertIn("Only 1 of 2", result["note"])
            data = [{"b64_json": base64.b64encode(raw).decode()}, "odd"]
            answer = lambda http, _, data=data: http.send(200, {"data": data})  # noqa: E731
            self.gateway.next("/images/generations", answer)
            said = self.error("image", f"a dog {number}", code=3)
            self.assertIn("may already have been billed", said)
        self.assertEqual(len(os.listdir(self.work)), len(broken))

    def test_video_from_order_to_file(self):
        order = self.result("video", "waves", "--seconds", "8", "--ratio", "9:16")
        self.assertEqual((order["job_id"], order["estimated_cost_usd"]), ("video_1", "0.64"))
        self.assertIn("video-status video_1", order["next"])
        self.assertEqual(self.sent("/videos")["size"], "756x1344")
        repeated = self.result("video", "waves", "--seconds", "8", "--ratio", "9:16")
        self.assertIn("nothing was billed now", repeated["note"])
        self.assertEqual(len(self.gateway.posts("/videos")), 1)
        waiting = self.result("video-status", "video_1", "--wait", "0")
        self.assertEqual(waiting["status"], "in_progress")
        done = self.result("video-status", "video_1", "--wait", "1")
        self.assertEqual(self.read(done["saved_to"][0]), MP4)
        asked = len(self.gateway.requests)
        listed = self.result("video-status")["orders"][0]
        self.assertEqual((listed["saved_to"], listed["prompt"]), (done["saved_to"], "waves"))
        copied = self.result("video-status", "video_1", "--out", "copy.mp4")["saved_to"]
        self.assertEqual(copied, [os.path.join(self.work, "copy.mp4")])
        self.assertEqual(len(self.gateway.requests), asked)

    def test_video_from_a_picture_or_another_computer(self):
        self.result("video", "waves", "--image", self.file("a.png", png()))
        self.assertIn(b'name="input_reference"', self.gateway.posts("/videos")[0][3])
        shutil.rmtree(os.path.join(self.home, ".config", "opengateway", "requests"))
        self.assertIn("saved_to", self.result("video-status", "video_1", "--wait", "1"))

    def test_video_trouble(self):
        self.gateway.next("/videos", hang_up)
        self.error("video", "waves", code=3)
        self.assertIn("--again", self.error("video", "waves", code=3))
        self.assertIn("may have been billed", self.result("video-status")["orders"][0]["status"])
        self.result("video", "waves", "--again")
        failed = {"id": "video_1", "status": "failed", "error": {"message": "unsafe"}}
        self.gateway.next("/videos/video_1", error(502, ""), lambda http, _: http.send(200, failed))
        self.assertIn("failed: unsafe", self.error("video-status", "video_1", "--wait", "1"))
        self.result("video", "waves")  # A failed order may be repeated.
        self.assertEqual(len(self.gateway.posts("/videos")), 3)
        self.error("video", "waves", "--seconds", "16")

    def test_broken_download_leaves_no_file(self):
        self.gateway.video_polls_left = 0

        def cut(http, body):
            http.send_response(200)
            http.send_header("Content-Length", "9999")
            http.end_headers()
            http.wfile.write(MP4[:100])
            http.hang_up()

        self.gateway.next("/files/video_1.mp4", cut)
        result = self.result("video-status", "video_1")
        self.assertEqual(self.read(result["saved_to"][0]), MP4)
        self.assertEqual(len(os.listdir(self.work)), 1)


class JudgeTest(Case):
    def test_question_forms(self):
        exact = {"spam": {"type": "noul", "instructions": "Spam?", "criteria": {"true": "ads"}}}
        self.result(
            "decide", '{"ticket": "refund me"}', "--questions",
            self.file("q.json", json.dumps(exact)), "--ask", "Is it angry?", "--choose",
            "Which team? | billing = payment trouble | sales", "--rate", "How urgent? | low | high",
        )  # fmt: skip
        body = self.sent("/decisions")
        self.assertEqual(body["state"], {"ticket": "refund me"})
        self.assertEqual(body["model"], "sionic-ai/decider-4b")
        self.assertEqual(body["questions"], {
            **exact,
            "q2": {"type": "noul", "instructions": "Is it angry?"},
            "q3": {"type": "choice", "instructions": "Which team?",
                   "criteria": {"billing": "payment trouble", "sales": None}},
            "q4": {"type": "score", "instructions": "How urgent?", "criteria": ["low", "high"]},
        })  # fmt: skip
        self.error("decide", "text")
        self.error("decide", "text", "--choose", "Which? | one")

    def asked(self, first, last, *extra):
        """A command with q``first`` to q``last`` in a file and the ``extra`` questions."""
        entry = {"type": "noul", "instructions": "In the file?"}
        listed = {f"q{number}": entry for number in range(first, last + 1)}
        path = self.file("q.json", json.dumps(listed))
        flags = [part for question in extra for part in ("--ask", question)]
        return ("decide", "text", "--questions", path, *flags)

    def test_given_question_names_are_never_taken(self):
        entry = {"type": "noul", "instructions": "In the file?"}
        listed = {"q2": entry, "q4": entry}
        path = self.file("q.json", json.dumps(listed))
        result = self.result(
            "decide", "text", "--questions", path,
            "--ask", "One?", "--ask", "Two?", "--ask", "Three?",
        )  # fmt: skip
        sent = self.sent("/decisions")["questions"]
        self.assertEqual({name: sent[name] for name in listed}, listed)
        added = {name: q["instructions"] for name, q in sent.items() if name not in listed}
        self.assertEqual(added, {"q3": "One?", "q5": "Two?", "q6": "Three?"})
        self.assertEqual(set(result["answers"]), set(sent))

    def test_the_limit_counts_all_questions(self):
        args = self.asked(1, 63, "Another?")
        self.result(*args)
        self.assertEqual(len(self.sent("/decisions")["questions"]), 64)
        for first, last in ((1, 64), (2, 65)):
            args = self.asked(first, last, "Another?")
            self.assertIn("1 to 64 questions in all", self.error(*args))
        self.assertEqual(len(self.gateway.posts("/decisions")), 1)

    def test_at_most_eight_pictures(self):
        flags = ["--image", self.file("a.png", png())] * 8
        self.result("decide", "photo", "--ask", "A cat?", *flags)
        self.assertEqual(len(self.sent("/decisions")["images"]), 8)
        asked = len(self.gateway.requests)
        said = self.error("decide", "photo", "--ask", "A cat?", *flags, "--image", "missing.png")
        self.assertIn("at most 8 pictures", said)  # Said before any of them is read.
        self.assertEqual(len(self.gateway.requests), asked)

    def test_pictures_change_the_model(self):
        self.result("decide", "photo", "--ask", "A cat?", "--image", self.file("a.png", png()))
        self.assertEqual(self.sent("/decisions")["model"], "sionic-ai/jev-omni")

    def test_vectors_go_to_a_file(self):
        result = self.result("embed", "one", "three")
        self.assertEqual((result["count"], result["dimensions"]), (2, 2))
        rows = json.loads(self.read(result["saved_to"][0]))["data"]
        self.assertEqual(rows[1], {"text": "three", "embedding": [5.0, 1.0]})

    def test_again_keeps_vectors_that_arrived(self):
        self.result("embed", "one")
        self.assertIn("nothing was billed now", self.result("embed", "one", "--again")["note"])
        self.assertEqual(len(self.gateway.posts("/embeddings")), 1)
        self.assertIn("used again for free", " ".join(self.run_it("embed", "--help")[0].split()))

    def test_ranking(self):
        texts = self.file("texts.txt", "a\n\nlonger text\n")
        result = self.result("embed", "--file", texts, "--query", "a long query", "--top", "1")
        self.assertEqual([row["text"] for row in result["ranking"]], ["longer text"])
        self.assertNotIn("saved_to", result)
        self.assertEqual(self.sent("/embeddings", 0)["extra"], {"input_type": "query"})

    def test_later_batch_fails_without_paying_twice_for_the_first(self):
        texts = self.file("many.json", json.dumps([f"text {i}" for i in range(200)]))
        works = lambda http, body: self.gateway.answer(http, "/embeddings", body)  # noqa: E731
        self.gateway.next("/embeddings", works, error(400, "bad"))
        self.error("embed", "--file", texts)
        self.assertEqual(self.result("embed", "--file", texts)["count"], 200)
        sizes = [len(json.loads(post[3])["input"]) for post in self.gateway.posts("/embeddings")]
        self.assertEqual(sizes, [128, 72, 72])


class FileTest(Case):
    def test_secrets_are_not_sent(self):
        secret = self.file("id_rsa", "-----BEGIN OPENSSH PRIVATE KEY-----")
        renamed = self.file("photo.png", "API_KEY=abc")
        for args in (
            ("chat", "look", "--file", secret),
            ("chat", "look", "--file", self.file("notes.txt", "-----BEGIN PRIVATE KEY-----")),
            ("chat", "look", "--file", self.file(".env.local", "A=1")),
            ("speak", "--file", self.save_key(KEY)),
            ("chat", "look", "--image", renamed),
            ("image", "edit", "--from", renamed),
            ("transcribe", renamed),
            ("video", "go", "--image", renamed),
            ("chat", "look", "--file", "https://example.com/a.txt"),
        ):
            self.error(*args)
        self.assertEqual(self.gateway.requests, [])

    def test_results_never_overwrite(self):
        self.file("work/cat.png", b"mine")
        result = self.result("image", "a cat", "--out", "cat.png")
        self.assertEqual(result["saved_to"], [os.path.join(self.work, "cat-2.png")])
        self.assertEqual(self.read(os.path.join(self.work, "cat.png")), b"mine")

    def test_unsafe_places_cost_nothing(self):
        system = r"C:\Windows\x.png" if os.name == "nt" else "/etc/x.png"
        for place in (system, os.path.join(self.home, ".ssh", "x.png"), ".hidden.png"):
            self.assertIn("Nothing was sent", self.error("image", "a cat", "--out", place))
        self.assertIn("--out", self.error("image", "a cat", cwd=ROOT))
        self.assertEqual(self.gateway.requests, [])

    def test_records_are_private_and_expire(self):
        self.run_it("chat", "secret question")
        folder = os.path.join(self.home, ".config", "opengateway", "requests")
        path = os.path.join(folder, os.listdir(folder)[0])
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
        record = json.loads(self.read(path))
        for hours, posts in ((0.9, 1), (1.1, 2)):
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({**record, "at": time.time() - hours * 3600}, handle)
            self.run_it("chat", "secret question")
            self.assertEqual(len(self.gateway.posts("/chat/completions")), posts)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({**record, "at": time.time() - 25 * 3600}, handle)
        self.run_it("chat", "something else")
        self.assertFalse(os.path.exists(path))


class LookUpTest(Case):
    def test_models(self):
        out = self.run_it("models", "--for", "video")[0]
        self.assertIn("minimax/MiniMax-H3 | $0.13 per second at 2K", out)
        self.assertEqual(len(out.splitlines()), 1)
        everything = self.run_it("models")[0]
        self.assertIn("$0.010 per image (read 2026-12-26)", everything)
        self.assertNotIn("old/retired", everything)
        os.unlink(self.save_key(KEY))
        self.assertIn("gpt-6-luna", self.run_it("models", "--search", "LUNA")[0])

    def test_cost(self):
        self.gateway.next("/generation", error(404, "generation_pending"))
        self.assertEqual(self.result("cost", "chatcmpl-1")["total_cost"], 0.000123)


class PricingAndClassificationUnitTest(unittest.TestCase):
    def test_rate_parsing(self):
        for bad in (
            None,
            True,
            False,
            "",
            "   ",
            "abc",
            "nan",
            "inf",
            "-inf",
            float("nan"),
            float("inf"),
            float("-inf"),
            -0.01,
            "-1",
        ):
            self.assertIsNone(opengateway._rate(bad), repr(bad))
        self.assertEqual(opengateway._rate(0), 0.0)
        self.assertEqual(opengateway._rate("0"), 0.0)
        self.assertEqual(opengateway._rate("-0.0"), 0.0)
        self.assertEqual(opengateway._rate(" 0.00001 "), 0.00001)

    def test_price_text_distinguishes_free_unit_and_unknown_models(self):
        free_chat = {
            "id": "free/chat",
            "endpoints": ["chat_completions"],
            "pricing": {"prompt": "0", "completion": "0"},
        }
        self.assertEqual(opengateway.price_text(free_chat), "$0 in, $0 out per 1M tokens")
        missing = {"id": "free/missing", "endpoints": ["chat_completions"], "pricing": {}}
        self.assertEqual(
            opengateway.price_text(missing),
            "unknown here; see https://opengateway.ai/models/free/missing",
        )
        blank = {
            "id": "free/blank",
            "endpoints": ["chat_completions"],
            "pricing": {"prompt": "", "completion": "   "},
        }
        self.assertEqual(
            opengateway.price_text(blank),
            "unknown here; see https://opengateway.ai/models/free/blank",
        )
        unit_known = {
            "id": opengateway.IMAGE_MODEL,
            "endpoints": ["images_generations"],
            "pricing": {"prompt": "0", "completion": "0"},
        }
        self.assertIn("$0.010 per image", opengateway.price_text(unit_known))
        unit_unknown = {
            "id": "other/img",
            "endpoints": ["images_generations"],
            "pricing": {"prompt": "0", "completion": "0"},
        }
        self.assertEqual(
            opengateway.price_text(unit_unknown),
            "unknown here; see https://opengateway.ai/models/other/img",
        )
        embed_model = {
            "id": "embed/m",
            "endpoints": ["embeddings"],
            "pricing": {"prompt": "0.00000005", "completion": "0"},
        }
        self.assertEqual(opengateway.price_text(embed_model), "$0.05 in per 1M tokens")

    def test_cost_empty_usage_and_all_cached_zero_rate(self):
        gateway = og_http.Gateway()
        gateway.models = [
            {
                "id": "free/chat",
                "endpoints": ["chat_completions"],
                "pricing": {"prompt": "0", "completion": "0"},
            },
            {
                "id": "cached/chat",
                "endpoints": ["chat_completions"],
                "pricing": {
                    "prompt": "0.000002",
                    "completion": "0.00001",
                    "input_cache_read": 0,
                },
            },
        ]
        self.assertEqual(
            opengateway.cost(gateway, "free/chat"), {"price": "$0 in, $0 out per 1M tokens"}
        )
        usage = {"prompt_tokens": 5, "completion_tokens": 3}
        self.assertEqual(
            opengateway.cost(gateway, "free/chat", usage=usage),
            {"estimated_cost_usd": "0"},
        )
        self.assertEqual(
            opengateway.cost(
                gateway,
                "cached/chat",
                usage={
                    "input_tokens": 5,
                    "input_tokens_details": {"cached_tokens": 5},
                    "output_tokens": 0,
                },
            ),
            {"estimated_cost_usd": "0"},
        )
        # Blank usage.cost falls back to catalog pricing instead of reporting $0.
        self.assertEqual(
            opengateway.cost(
                gateway,
                "cached/chat",
                usage={"prompt_tokens": 2, "completion_tokens": 4, "cost": ""},
            ),
            {"estimated_cost_usd": "0.000044"},
        )

    def test_refused_and_is_blocked_classification(self):
        for status in (400, 401, 402, 403, 404, 405, 413, 415, 422, 451):
            exc = og_http.Refused(status, "x", "no", paid=True)
            self.assertEqual(exc.code, og_local.FAILED, status)
        for status, code in (
            (429, "concurrency_limit_exceeded"),
            (529, "overloaded"),
            (503, "budget_unavailable"),
        ):
            self.assertTrue(og_http._turned_away(status, code))
            exc = og_http.Refused(status, code, "no", paid=True)
            self.assertEqual(exc.code, og_local.FAILED)
        for status, code in (
            (529, ""),
            (529, "other"),
            (429, ""),
            (429, "rate_limit_exceeded"),
            (409, "conflict"),
            (499, ""),
            (408, ""),
            (302, ""),
            (500, "unsupported_endpoint"),
        ):
            self.assertFalse(og_http._turned_away(status, code))
            exc = og_http.Refused(status, code, "no", paid=True)
            self.assertEqual(exc.code, og_local.MAYBE_BILLED, (status, code))
        gateway = og_http.Gateway()
        overloaded = og_http.Refused(529, "overloaded", "no", paid=True)
        self.assertTrue(opengateway.is_blocked(overloaded, gateway, ECO))
        self.assertFalse(
            opengateway.is_blocked(og_http.Refused(529, "", "no", paid=True), gateway, ECO)
        )
        self.assertFalse(
            opengateway.is_blocked(
                og_http.Refused(500, "model_access_denied", "no", paid=True), gateway, ECO
            )
        )


class SkillFileTest(unittest.TestCase):
    """The limits of agentskills.io/specification and Antigravity's skills page."""

    def setUp(self):
        with open(os.path.join(ROOT, "SKILL.md"), encoding="utf-8") as handle:
            _, self.head, self.body = handle.read().split("---\n", 2)

    def test_front_matter(self):
        self.assertIn("name: opengateway\n", self.head)
        described = re.search(r"description: >-\n((?:  .*\n)+)", self.head).group(1)
        self.assertLessEqual(len(" ".join(described.split())), 1024)

    def test_body_fits_and_names_real_commands(self):
        self.assertLess(len(self.body.encode()), 24000)
        helped = subprocess.run([sys.executable, SCRIPT, "--help"], capture_output=True, text=True)
        commands = set(re.findall(r"^    ([a-z-]+)(?:  |$)", helped.stdout, re.MULTILINE))
        self.assertEqual(len(commands), 12)
        self.assertEqual([name for name in commands if f"`{name}" not in self.body], [])


if __name__ == "__main__":
    unittest.main()
