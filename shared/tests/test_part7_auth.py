import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from repomind_common.auth import (Forbidden, Unauthorized, check_google_claims, cookie_value, read_session,
                                  sign_session)  # noqa: E402
from repomind_common.config import Settings  # noqa: E402


def settings(**kw):
    s = Settings()
    s.google_client_id, s.session_secret, s.session_days, s.allowed_emails = "cid.apps.googleusercontent.com", "x" * 40, 14, []
    for k, v in kw.items():
        setattr(s, k, v)
    return s


USER = {"id": "u1", "email": "dev@example.com", "name": "Dev", "picture": None}


class SessionTests(unittest.TestCase):
    def test_round_trip(self):
        s = settings()
        self.assertEqual(read_session(sign_session(USER, s), s)["email"], "dev@example.com")

    def test_tampered_or_foreign_tokens_are_rejected(self):
        s = settings()
        token = sign_session(USER, s)
        body, sig = token.split(".")
        self.assertIsNone(read_session(body + "x." + sig, s))
        self.assertIsNone(read_session(token, settings(session_secret="y" * 40)))
        for bad in (None, "", "abc", "a.b.c"):
            self.assertIsNone(read_session(bad, s))

    def test_expiry_and_allowlist(self):
        s = settings()
        token = sign_session(USER, s, now=time.time() - 15 * 86400)
        self.assertIsNone(read_session(token, s))
        fresh = sign_session(USER, s)
        self.assertIsNone(read_session(fresh, settings(allowed_emails=["boss@example.com"])))

    def test_short_secret_is_refused(self):
        with self.assertRaises(Exception):
            sign_session(USER, settings(session_secret="short"))


class CookieHeaderTests(unittest.TestCase):
    def test_finds_session_next_to_googles_g_state_cookie(self):
        # Regression: SimpleCookie gave up on g_state={"i_l":0}, which hid the session and bounced users to sign-in.
        for header in ['g_state={"i_l":0}; repomind_session=a.b', 'repomind_session=a.b; g_state={"i_l":0}',
                       'theme=x;g_state={"i_l":0,"i_ll":1};  repomind_session=a.b']:
            self.assertEqual(cookie_value(header, "repomind_session"), "a.b")
        self.assertIsNone(cookie_value('g_state={"i_l":0}', "repomind_session"))
        self.assertIsNone(cookie_value("repomind_session_old=x", "repomind_session"))


class GoogleClaimTests(unittest.TestCase):
    def claims(self, **kw):
        c = {"aud": "cid.apps.googleusercontent.com", "iss": "https://accounts.google.com", "exp": str(int(time.time()) + 600),
             "email": "Dev@Example.com", "email_verified": "true", "sub": "123", "name": "Dev"}
        c.update(kw)
        return c

    def test_valid(self):
        self.assertEqual(check_google_claims(self.claims(), settings())["email"], "dev@example.com")

    def test_invalid(self):
        for bad in ({"aud": "other"}, {"iss": "evil.com"}, {"exp": "1"}, {"email_verified": "false"}):
            with self.assertRaises(Unauthorized):
                check_google_claims(self.claims(**bad), settings())
        with self.assertRaises(Forbidden):
            check_google_claims(self.claims(), settings(allowed_emails=["boss@example.com"]))


if __name__ == "__main__":
    unittest.main()
