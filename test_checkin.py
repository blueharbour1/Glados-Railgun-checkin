import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs
from urllib.error import HTTPError
from urllib.request import Request

import checkin as app


COOKIE = "koa:sess=sample_only; koa:sess.sig=dummy"
NO = {"code": 0, "checkedIn": False, "points": 399}
YES = {"code": 0, "checkedIn": True, "points": 400}
EXPIRED = {"code": -2, "message": "private text"}


class CheckinTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.summary = Path(self.temp.name) / "summary.md"
        env = patch.dict(os.environ, {"RAILGUN_COOKIES": COOKIE,
                         "GITHUB_STEP_SUMMARY": str(self.summary)}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        pause = patch("checkin.time.sleep")
        pause.start()
        self.addCleanup(pause.stop)

    def run_app(self, responses, expected_exit=0):
        log = io.StringIO()
        with patch("checkin.send", side_effect=responses) as send, redirect_stdout(log):
            self.assertEqual(app.main(), expected_exit)
        text = log.getvalue() + self.summary.read_text(encoding="utf-8")
        for private in [COOKIE, "sample_only", "private text", "push-key", "400"]:
            self.assertNotIn(private, text)
        requests = [args[0][0] for args in send.call_args_list]
        return requests, text

    def test_new_checkin_only_on_railgun_then_verified(self):
        requests, text = self.run_app([NO, {"code": 0}, YES])
        self.assertIn("签到成功，已复核", text)
        self.assertEqual([r.full_url for r in requests],
                         ["https://railgun.info/api/user/" + p
                          for p in ("points", "checkin", "points")])
        self.assertEqual(json.loads(requests[1].data), {"token": "railgun.info"})
        self.assertTrue(all(r.get_header("Cookie") == COOKIE for r in requests))

    def test_already_checked_in_does_not_spend_points(self):
        os.environ["RAILGUN_EXCHANGE_PLAN"] = "plan100"
        requests, text = self.run_app([YES])
        self.assertIn("今日已签到", text)
        self.assertEqual(len(requests), 1)

    def test_calendar_and_history_fallback(self):
        day = "2026-12-29"
        self.assertTrue(app.checked({"today": day, "checkedDates": [day]}))
        data = {"today": day, "history": [{"business": "checkin:" + day, "change": "2"}]}
        self.assertTrue(app.checked(data))
        data["history"] = [{"business": "checkin", "detail": day, "change": 1}]
        self.assertTrue(app.checked(data))
        data["history"] = [{"business": "exchange", "detail": day, "change": -100}]
        self.assertFalse(app.checked(data))
        data["history"] = [{"business": "checkin:2026-12-28", "change": 2}]
        self.assertFalse(app.checked(data))

    def test_missing_secret(self):
        os.environ["RAILGUN_COOKIES"] = ""
        self.run_app([], 1)

    def test_login_error_does_not_submit(self):
        requests, text = self.run_app([EXPIRED], 1)
        self.assertIn("登录已失效", text)
        self.assertEqual(len(requests), 1)

    def test_multi_account_failure_isolated(self):
        os.environ["RAILGUN_COOKIES"] = "Cookie: " + COOKIE + "\nother=2\nother=2"
        requests, text = self.run_app([EXPIRED, YES], 1)
        self.assertEqual([r.get_header("Cookie") for r in requests], [COOKIE, "other=2"])
        self.assertIn("账号 2 · 今日已签到", text)
        self.assertEqual(list(app.cookies(COOKIE + "&" + COOKIE)), [COOKIE, COOKIE])

    def test_missing_state_fails_closed(self):
        self.run_app([{"code": 0, "points": 400}], 1)

    def test_unconfirmed_success_and_repeat_fail(self):
        for code in (0, 1):
            with self.subTest(code=code):
                requests, _ = self.run_app([NO, {"code": code}, NO, NO, NO], 1)
                self.assertEqual(sum(r.get_method() == "POST" for r in requests), 1)

    def test_recheck_after_timeout_or_duplicate(self):
        for result in (app.CheckError("超时"), {"code": 1}):
            with self.subTest(result=result):
                requests, text = self.run_app([NO, result, NO, YES])
                self.assertIn("今日已签到", text)
                self.assertEqual(sum(r.get_method() == "POST" for r in requests), 1)

    def test_pushdeer_never_gets_cookie(self):
        os.environ["PUSHDEER_SENDKEY"] = "push-key"
        requests, _ = self.run_app([YES, {"code": 0, "data": {"leftDays": "1.2"}},
                                    {"code": 0}])
        push = requests[-1]
        self.assertEqual(push.full_url, "https://api2.pushdeer.com/message/push")
        self.assertIsNone(push.get_header("Cookie"))
        self.assertNotIn(b"sample_only", push.data)
        form = parse_qs(push.data.decode())
        self.assertEqual(form["text"], ["Railgun 每日签到"])
        self.assertEqual(form["pushkey"], ["push-key"])
        self.assertIn("今日已签到，积分 400，剩余 1 天", form["desp"][0])

    def test_rejected_notification_is_reported_once(self):
        os.environ["PUSHDEER_SENDKEY"] = "push-key"
        requests, text = self.run_app([YES, {"code": 0}, {"code": 1}], 1)
        self.assertIn("PushDeer 通知失败", text)
        self.assertEqual(sum(r.host == "api2.pushdeer.com" for r in requests), 1)

    def test_exchange_requires_explicit_plan_matching_price_and_balance(self):
        state = dict(YES, plans={"plan100": {"points": 100}}, points=555)
        self.run_app([NO, {"code": 0}, state])
        os.environ["RAILGUN_EXCHANGE_PLAN"] = "plan100"
        self.run_app([NO, {"code": 0}, dict(state, points=98)])
        self.run_app([NO, {"code": 0}, dict(state, plans={})], 1)
        requests, _ = self.run_app([NO, {"code": 0}, state, {"code": 0}])
        self.assertEqual(json.loads(requests[-1].data), {"planType": "plan100"})

    @patch("checkin.build_opener")
    def test_redirects_errors_and_non_json(self, build):
        opener = build.return_value
        for status in (302, 403, 429):
            opener.open.side_effect = HTTPError(app.ORIGIN, status, "denied", {}, None)
            with self.assertRaises(app.CheckError):
                app.send(Request(app.ORIGIN))
        opener.open.side_effect = None
        for response in (b"<html>", b'{"code":false}', b"[]"):
            opener.open.return_value = io.BytesIO(response)
            with self.assertRaises(app.CheckError):
                app.send(Request(app.ORIGIN))
        self.assertIsNone(app.NoRedirect().redirect_request(
            None, None, 302, "", {}, "https://example.org"))

    @patch("checkin.build_opener")
    def test_transport_retries_only_reads(self, build):
        opener = build.return_value
        opener.open.side_effect = [TimeoutError(), io.BytesIO(b'{"code":0}')]
        self.assertEqual(app.send(Request(app.ORIGIN)), {"code": 0})
        self.assertEqual(opener.open.call_count, 2)
        opener.open.side_effect = TimeoutError()
        with self.assertRaises(app.CheckError):
            app.send(Request(app.ORIGIN, data=b"{}"))
        self.assertEqual(opener.open.call_count, 3)


if __name__ == "__main__":
    unittest.main()
