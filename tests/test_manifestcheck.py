import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bridge import manifestcheck as mc

MPD_DYNAMIC = b"""<?xml version="1.0"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="dynamic" minimumUpdatePeriod="PT2S"
     timeShiftBufferDepth="PT30S"><Period id="1"/><Period id="2"/></MPD>"""
MPD_STATIC = b'<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT1M30.5S"><Period/></MPD>'
HLS_VOD = b"#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\na.ts\n#EXT-X-ENDLIST\n"
HLS_MASTER = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nlow.m3u8\n"


def manifest_event(uri_raw=None, uri_redacted="x", data="MANIFEST"):
    d = {"dataType": data, "uriRedacted": uri_redacted}
    if uri_raw:
        d["uriRaw"] = uri_raw
    return {"cat": "CHUNK", "details": d}


def refresh(kind="CONTENT", **details):
    return {"cat": "MANIFEST", "event": "Refresh", "contentKind": kind, "details": details}


class Opener:
    def __init__(self, body, status=200):
        self.body, self.status = body, status
        self.urls = []

    def open(self, request, timeout=None):
        self.urls.append(request.full_url)
        outer = self

        class R:
            status = outer.status

            def read(self, n=-1):
                return outer.body[:n] if n >= 0 else outer.body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return R()


class ManifestCheckTest(unittest.TestCase):

    def test_iso_duration(self):
        self.assertEqual(mc.iso_duration_ms("PT2S"), 2000)
        self.assertEqual(mc.iso_duration_ms("PT1M30.5S"), 90500)
        self.assertIsNone(mc.iso_duration_ms("P"))
        self.assertIsNone(mc.iso_duration_ms("soon"))
        self.assertIsNone(mc.iso_duration_ms(None))

    def test_parse_dash_dynamic_and_static(self):
        d = mc.parse_manifest(MPD_DYNAMIC)
        self.assertEqual((d["kind"], d["isLive"], d["minimumUpdatePeriodMs"], d["timeShiftBufferDepthMs"], d["periodCount"]),
                         ("DASH", True, 2000, 30000, 2))
        s = mc.parse_manifest(MPD_STATIC)
        self.assertFalse(s["isLive"])
        self.assertEqual(s["mediaPresentationDurationMs"], 90500)

    def test_parse_hls(self):
        v = mc.parse_manifest(HLS_VOD)
        self.assertEqual((v["kind"], v["ended"], v["isLive"], v["segments"]), ("HLS", True, False, 1))
        m = mc.parse_manifest(HLS_MASTER)
        self.assertTrue(m["isMaster"])
        self.assertFalse(m["isLive"])

    def test_garbage_and_broken_xml(self):
        self.assertIn("error", mc.parse_manifest(b"<html>nope</html>"))
        self.assertIn("error", mc.parse_manifest(b"<MPD><Period></MPD>"))

    def test_manifest_requests_dedupes_and_marks_redacted(self):
        events = [manifest_event("https://cdn.test/a.mpd"), manifest_event(uri_redacted="h1"),
                  manifest_event("https://cdn.test/a.mpd"), manifest_event(data="VIDEO", uri_raw="https://cdn.test/v.m4s")]
        reqs = mc.manifest_requests(events)
        self.assertEqual([r["url"] for r in reqs], ["https://cdn.test/a.mpd", None])
        self.assertEqual(reqs[0]["count"], 2)

    def test_compare_marks_mismatch_and_uncaptured(self):
        parsed = mc.parse_manifest(MPD_DYNAMIC)
        captured = {"isLive": False, "minimumUpdatePeriodMs": 2000, "timeShiftBufferDepthMs": None, "periodCount": 2}
        by = {c["check"]: c["status"] for c in mc.compare(parsed, captured)}
        self.assertEqual(by, {"isLive": "mismatch", "minimumUpdatePeriodMs": "match",
                              "timeShiftBufferDepthMs": "not captured", "periodCount": "match"})
        self.assertEqual({c["status"] for c in mc.compare(parsed, None)}, {"not captured"})

    def test_run_fetches_only_the_chosen_recorded_url(self):
        events = [manifest_event("https://cdn.test/a.mpd"),
                  refresh(manifestType="DASH", isLive=False, minimumUpdatePeriodMs=None, periodCount=1)]
        opener = Opener(MPD_STATIC)
        with mock.patch("bridge.adcheck.check_host_allowed"):
            report = mc.run_manifest_check(events, 0, opener=opener)
        self.assertEqual(opener.urls, ["https://cdn.test/a.mpd"])
        self.assertEqual(report["httpStatus"], 200)
        self.assertTrue(all(c["status"] == "match" for c in report["checks"]))

    def test_run_refuses_out_of_range_index_without_fetching(self):
        opener = Opener(MPD_STATIC)
        for bad in (1, -1, "0", True, None):
            report = mc.run_manifest_check([manifest_event("https://cdn.test/a.mpd")], bad, opener=opener)
            self.assertIn("error", report)
        self.assertEqual(opener.urls, [])

    def test_redacted_session_is_not_fetched(self):
        opener = Opener(MPD_STATIC)
        report = mc.run_manifest_check([manifest_event(uri_redacted="h1")], 0, opener=opener)
        self.assertIn("redacted", report["error"])
        self.assertEqual(opener.urls, [])


if __name__ == "__main__":
    unittest.main()
