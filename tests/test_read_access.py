import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bridge.bridge import _is_data_path, _read_access_ok

LAN_PEER = ("192.168.1.20", 50000)
LOOPBACK = ("127.0.0.1", 50001)


class ReadAccessTest(unittest.TestCase):

    def test_data_paths_are_guarded_and_static_paths_are_not(self):
        for p in ("/api/v3/sessions", "/api/v3/sessions/x/analysis", "/uploads/a.json",
                  "/uploaded-files", "/select-device", "/save-session", "/api/ad-check"):
            self.assertTrue(_is_data_path(p), p)
        for p in ("/", "/index.html", "/exoplayer_profiler_v4.html", "/version", "/favicon.ico", "/net-info"):
            self.assertFalse(_is_data_path(p), p)

    def test_loopback_is_always_trusted(self):
        self.assertTrue(_read_access_ok({}, environ={}, peer=LOOPBACK))

    def test_lan_peer_refused_when_no_read_token_is_set(self):
        self.assertFalse(_read_access_ok({}, environ={}, peer=LAN_PEER))
        self.assertFalse(_read_access_ok({"Authorization": "Bearer x"}, environ={}, peer=LAN_PEER))

    def test_lan_peer_needs_the_bearer_read_token(self):
        env = {"EXOPROFILER_READ_TOKEN": "s3cret"}
        self.assertTrue(_read_access_ok({"Authorization": "Bearer s3cret"}, environ=env, peer=LAN_PEER))
        self.assertFalse(_read_access_ok({"Authorization": "Bearer wrong"}, environ=env, peer=LAN_PEER))
        self.assertFalse(_read_access_ok({"Authorization": "s3cret"}, environ=env, peer=LAN_PEER))
        self.assertFalse(_read_access_ok({}, environ=env, peer=LAN_PEER))


if __name__ == "__main__":
    unittest.main()
