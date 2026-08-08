import unittest

from src.auth.session import SessionExpired, validate_session


class SessionTests(unittest.TestCase):
    def test_expired_session_symbols_exist(self):
        self.assertTrue(SessionExpired)
        self.assertTrue(validate_session)
