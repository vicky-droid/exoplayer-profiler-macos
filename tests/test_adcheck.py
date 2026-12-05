"""VMAP/VAST check for ad tags in a session (plan section 16, T4). No network: a fake opener serves fixtures."""
import os
import sys
import unittest
import urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bridge import adcheck  # noqa: E402
from bridge.ffprobe import ProbeError  # noqa: E402

TAG_HASH = "abc123"
TAG_URL = "https://ads.example.test/vmap?sid=secret-token&ppid=1"

VMAP_OK = b"""<?xml version="1.0"?>
<vmap:VMAP xmlns:vmap="http://www.iab.com/VAST/VMAP/1.0" version="1.0">
  <vmap:AdBreak timeOffset="start" breakType="linear" breakId="pre">
    <vmap:AdSource id="1" allowMultipleAds="false" followRedirects="true">
      <vmap:AdTagURI templateType="vast3"><![CDATA[https://ads.example.test/vast/pre?x=1]]></vmap:AdTagURI>
    </vmap:AdSource>
  </vmap:AdBreak>
  <vmap:AdBreak timeOffset="00:10:00.000" breakType="linear" breakId="mid">
    <vmap:AdSource id="2" allowMultipleAds="false" followRedirects="true">
      <vmap:VASTAdData><VAST version="3.0"><Ad id="x"><InLine><Creative><Linear><MediaFiles>
        <MediaFile>a.mp4</MediaFile></MediaFiles></Linear></Creative></InLine></Ad></VAST></vmap:VASTAdData>
    </vmap:AdSource>
  </vmap:AdBreak>
</vmap:VMAP>"""

VMAP_NO_TAG = b"""<vmap:VMAP xmlns:vmap="http://www.iab.com/VAST/VMAP/1.0" version="1.0">
  <vmap:AdBreak timeOffset="start" breakType="linear"><vmap:AdSource id="1"/></vmap:AdBreak>
</vmap:VMAP>"""

VAST_WRAPPER = b"""<VAST version="3.0"><Ad id="w"><Wrapper>
  <AdSystem>Test</AdSystem>
  <VASTAdTagURI>https://ads.example.test/vast/inline</VASTAdTagURI>
  <Impression><![CDATA[https://track.example.test/imp]]></Impression>
</Wrapper></Ad></VAST>"""

VAST_INLINE = b"""<VAST version="4.0"><Ad id="i"><InLine><AdSystem>Test</AdSystem>
  <Creative><Linear><MediaFiles><MediaFile type="video/mp4">https://cdn.example.test/a.mp4</MediaFile>
  </MediaFiles></Linear></Creative></InLine></Ad></VAST>"""

VAST_LOOP = b"""<VAST version="3.0"><Ad><Wrapper>
  <VASTAdTagURI>https://ads.example.test/vast/loop</VASTAdTagURI></Wrapper></Ad></VAST>"""

VAST_DTD = b"""<!DOCTYPE VAST [<!ENTITY a "aaaa">]><VAST version="3.0">&a;</VAST>"""


class FakeResponse:
    def __init__(self, status, body):
        self.status = status
        self._body = body

    def read(self, n=-1):
        return self._body[:n] if n >= 0 else self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    """Serves fixtures by URL and records every URL it was asked for."""

    allow_private = True

    def __init__(self, routes):
        self.routes = routes
        self.requested = []

    def open(self, request, timeout=None):
        url = request.full_url
        self.requested.append(url)
        if url not in self.routes:
            raise urllib.error.URLError("no route")
        status, body = self.routes[url]
        if status >= 400:
            raise urllib.error.HTTPError(url, status, "err", {}, None)
        return FakeResponse(status, body)


def tag_event(uri=TAG_URL, uri_hash=TAG_HASH, redacted_uri=False):
    details = {"uriHash": uri_hash, "uriRedacted": "https://ads.example.test/vmap?sid=***"}
    if not redacted_uri:
        details["uriRaw"] = uri
    return {"category": "ADS", "event": "TagRequested", "tMs": 100, "details": details}


class SelectTagTest(unittest.TestCase):

    def test_returns_raw_url_for_hash(self):
        self.assertEqual(adcheck.select_tag([tag_event()], TAG_HASH), TAG_URL)

    def test_redacted_session_is_refused(self):
        with self.assertRaises(ProbeError):
            adcheck.select_tag([tag_event()], TAG_HASH, redacted=True)

    def test_hash_not_in_session_is_refused(self):
        with self.assertRaises(ProbeError):
            adcheck.select_tag([tag_event()], "other")

    def test_missing_raw_url_is_refused(self):
        with self.assertRaises(ProbeError):
            adcheck.select_tag([tag_event(redacted_uri=True)], TAG_HASH)

    def test_non_http_scheme_is_refused(self):
        with self.assertRaises(ProbeError):
            adcheck.select_tag([tag_event(uri="ssai://dai?apiKey=x")], TAG_HASH)

    def test_body_url_is_never_used(self):
        # Only the hash is an input. A URL cannot be passed in.
        with self.assertRaises(TypeError):
            adcheck.run_ad_check([tag_event()], TAG_HASH, "https://evil.example.test/", redacted=False)

    def test_empty_hash_is_refused(self):
        with self.assertRaises(ProbeError):
            adcheck.select_tag([tag_event()], "")


class ParserTest(unittest.TestCase):

    def test_vmap_breaks_offsets_and_tags(self):
        vmap = adcheck.parse_vmap(VMAP_OK)
        self.assertEqual(vmap["breakCount"], 2)
        pre, mid = vmap["breaks"]
        self.assertEqual(pre["timeOffset"], "start")
        self.assertEqual(pre["vastUrl"], "https://ads.example.test/vast/pre?x=1")
        self.assertFalse(pre["inline"])
        self.assertEqual(mid["timeOffset"], "00:10:00.000")
        self.assertTrue(mid["inline"])
        self.assertIsNone(mid["vastUrl"])

    def test_vmap_break_without_tag_is_reported(self):
        vmap = adcheck.parse_vmap(VMAP_NO_TAG)
        self.assertFalse(vmap["breaks"][0]["hasTag"])
        self.assertIsNone(vmap["breaks"][0]["vastUrl"])

    def test_not_a_vmap_is_rejected(self):
        with self.assertRaises(ValueError):
            adcheck.parse_vmap(VAST_INLINE)

    def test_wrapper_reports_next_hop_and_tracking(self):
        info = adcheck.parse_vast(VAST_WRAPPER)
        self.assertTrue(info["isWrapper"])
        self.assertEqual(info["nextUrl"], "https://ads.example.test/vast/inline")
        self.assertTrue(info["trackingPresent"])
        self.assertEqual(info["version"], "3.0")

    def test_inline_counts_media_files(self):
        info = adcheck.parse_vast(VAST_INLINE)
        self.assertFalse(info["isWrapper"])
        self.assertEqual(info["mediaFiles"], 1)
        self.assertEqual(info["ads"], 1)
        self.assertEqual(info["version"], "4.0")

    def test_dtd_and_entities_are_refused(self):
        with self.assertRaises(ValueError):
            adcheck.parse_vast(VAST_DTD)

    def test_display_url_drops_query_and_userinfo(self):
        self.assertEqual(adcheck.display_url("https://user:pw@ads.example.test:8443/a/b?token=1#f"),
                         "https://ads.example.test:8443/a/b")


class RunAdCheckTest(unittest.TestCase):

    def test_single_break_fetches_only_its_vast(self):
        opener = FakeOpener({
            TAG_URL: (200, VMAP_OK),
            "https://ads.example.test/vast/pre?x=1": (200, VAST_INLINE),
            "https://ads.example.test/vast/inline": (200, VAST_INLINE),
        })
        result = adcheck.run_ad_check([tag_event()], TAG_HASH, opener=opener, follow_vast=False, break_index=0)
        self.assertIsNone(result["error"])
        self.assertEqual(result["breakIndex"], 0)
        self.assertEqual(len(result["breaks"]), 1)
        self.assertEqual(result["breaks"][0]["chain"][0]["ads"], 1)
        self.assertNotIn("report", result)
        self.assertEqual(opener.requested, [TAG_URL, "https://ads.example.test/vast/pre?x=1"])

    def test_single_break_out_of_range_is_refused_without_vast_request(self):
        opener = FakeOpener({TAG_URL: (200, VMAP_OK)})
        for bad in (2, -1, "0", True):
            result = adcheck.run_ad_check([tag_event()], TAG_HASH, opener=opener, break_index=bad)
            self.assertIsNotNone(result["error"])
            self.assertEqual(result["breaks"], [])
        self.assertEqual(opener.requested, [TAG_URL] * 4)

    def test_vmap_with_valid_chain_reports_breaks(self):
        opener = FakeOpener({
            TAG_URL: (200, VMAP_OK),
            "https://ads.example.test/vast/pre?x=1": (200, VAST_WRAPPER),
            "https://ads.example.test/vast/inline": (200, VAST_INLINE),
        })
        result = adcheck.run_ad_check([tag_event()], TAG_HASH, opener=opener)
        self.assertIsNone(result["error"])
        self.assertEqual(result["kind"], "vmap")
        self.assertEqual(result["tag"], "https://ads.example.test/vmap")
        self.assertEqual(result["breakCount"], 2)
        first = result["breaks"][0]["chain"]
        self.assertEqual([s["parsed"] for s in first], [True, True])
        self.assertEqual(result["summary"], {"breaks": 2, "breaksWithAds": 1})

    def test_tracking_urls_are_never_fetched(self):
        opener = FakeOpener({
            TAG_URL: (200, VMAP_OK),
            "https://ads.example.test/vast/pre?x=1": (200, VAST_WRAPPER),
            "https://ads.example.test/vast/inline": (200, VAST_INLINE),
        })
        adcheck.run_ad_check([tag_event()], TAG_HASH, opener=opener)
        self.assertFalse(any("track.example.test" in u for u in opener.requested))
        self.assertFalse(any("cdn.example.test" in u for u in opener.requested))

    def test_wrapper_cycle_is_detected(self):
        opener = FakeOpener({
            TAG_URL: (200, VAST_LOOP),  # plain VAST tag
            "https://ads.example.test/vast/loop": (200, VAST_LOOP),
        })
        result = adcheck.run_ad_check([tag_event()], TAG_HASH, opener=opener)
        chain = result["breaks"][0]["chain"]
        self.assertTrue(any(s.get("error") == "Wrapper cycle." for s in chain))
        self.assertEqual(opener.requested.count("https://ads.example.test/vast/loop"), 1)

    def test_http_error_on_tag_is_reported(self):
        opener = FakeOpener({TAG_URL: (404, b"")})
        result = adcheck.run_ad_check([tag_event()], TAG_HASH, opener=opener)
        self.assertEqual(result["tagStatus"], 404)
        self.assertEqual(result["error"], "HTTP 404.")

    def test_broken_vmap_is_reported_not_crashed(self):
        opener = FakeOpener({TAG_URL: (200, b"<VMAP><not closed")})
        result = adcheck.run_ad_check([tag_event()], TAG_HASH, opener=opener)
        self.assertIn("Neither VMAP nor VAST", result["error"])

    def test_missing_wrapper_target_is_reported(self):
        bad_wrapper = b"<VAST version='3.0'><Ad><Wrapper></Wrapper></Ad></VAST>"
        opener = FakeOpener({TAG_URL: (200, bad_wrapper)})
        result = adcheck.run_ad_check([tag_event()], TAG_HASH, opener=opener)
        chain = result["breaks"][0]["chain"]
        self.assertEqual(chain[-1]["error"], "Wrapper has no usable VASTAdTagURI.")

    def test_private_host_is_refused_by_ssrf_guard(self):
        class Strict(FakeOpener):
            allow_private = False
        opener = Strict({TAG_URL: (200, VMAP_OK)})
        def resolver(host, port):
            return [(2, 1, 6, "", ("192.168.1.2", 443))]
        original = adcheck.check_host_allowed
        adcheck.check_host_allowed = lambda url, allow_private=False: original(url, allow_private=allow_private, resolver=resolver)
        try:
            result = adcheck.run_ad_check([tag_event()], TAG_HASH, opener=opener)
        finally:
            adcheck.check_host_allowed = original
        self.assertIn("private or local", result["error"])
        self.assertEqual(opener.requested, [])

    def test_fetch_budget_is_capped(self):
        routes = {}
        big = b"<VMAP xmlns='http://www.iab.com/VAST/VMAP/1.0'>" + b"".join(
            f"<AdBreak timeOffset='{i}'><AdSource><AdTagURI>https://ads.example.test/vast/{i}</AdTagURI>"
            f"</AdSource></AdBreak>".encode() for i in range(30)) + b"</VMAP>"
        routes[TAG_URL] = (200, big)
        for i in range(30):
            routes[f"https://ads.example.test/vast/{i}"] = (200, VAST_INLINE)
        opener = FakeOpener(routes)
        result = adcheck.run_ad_check([tag_event()], TAG_HASH, opener=opener)
        self.assertEqual(len(result["breaks"]), 30)
        self.assertLessEqual(len(opener.requested), adcheck.MAX_FETCHES)
        self.assertTrue(any(
            s.get("error") == "Fetch limit reached."
            for b in result["breaks"] for s in b["chain"]))


class RobustnessTest(unittest.TestCase):

    def test_plain_vast_tag_is_fetched_once(self):
        opener = FakeOpener({
            TAG_URL: (200, VAST_WRAPPER),
            "https://ads.example.test/vast/inline": (200, VAST_INLINE),
        })
        result = adcheck.run_ad_check([tag_event()], TAG_HASH, opener=opener)
        self.assertEqual(opener.requested.count(TAG_URL), 1)
        self.assertEqual(len(opener.requested), 2)
        self.assertEqual(result["summary"], {"breaks": 1, "breaksWithAds": 1})

    def test_plain_vast_cycle_stops_without_refetching_tag(self):
        loop_url = "https://ads.example.test/vast/loop"
        opener = FakeOpener({loop_url: (200, VAST_LOOP)})
        result = adcheck.run_ad_check([tag_event(uri=loop_url)], TAG_HASH, opener=opener)
        self.assertEqual(opener.requested, [loop_url])
        self.assertEqual(result["breaks"][0]["chain"][-1]["error"], "Wrapper cycle.")

    def test_depth_limit_stops_a_long_chain(self):
        routes = {}
        for i in range(10):
            routes[f"https://ads.example.test/w/{i}"] = (200, (
                f"<VAST version='3.0'><Ad><Wrapper><VASTAdTagURI>https://ads.example.test/w/{i + 1}"
                "</VASTAdTagURI></Wrapper></Ad></VAST>").encode())
        opener = FakeOpener(routes)
        result = adcheck.run_ad_check([tag_event(uri="https://ads.example.test/w/0")], TAG_HASH, opener=opener)
        chain = result["breaks"][0]["chain"]
        self.assertEqual(chain[-1]["error"], "Wrapper depth limit reached.")
        self.assertEqual(len(opener.requested), adcheck.MAX_WRAPPER_DEPTH + 1)
        self.assertEqual(result["summary"]["breaksWithAds"], 0)

    def test_dtd_after_padding_comment_is_refused(self):
        data = b"<!--" + b"x" * 5000 + b"-->" + VAST_DTD
        with self.assertRaises(ValueError):
            adcheck.parse_vast(data)

    def test_dtd_in_utf16_is_refused(self):
        data = VAST_DTD.decode().encode("utf-16")
        with self.assertRaises(ValueError):
            adcheck.parse_vast(data)

    def test_vmap_plain_text_ad_tag_uri(self):
        vmap = adcheck.parse_vmap(b"""<vmap:VMAP xmlns:vmap="http://www.iab.com/VAST/VMAP/1.0" version="1.0">
          <vmap:AdBreak timeOffset="end"><vmap:AdSource><vmap:AdTagURI>
            https://ads.example.test/vast/post?a=1&amp;b=2 </vmap:AdTagURI></vmap:AdSource></vmap:AdBreak></vmap:VMAP>""")
        self.assertEqual(vmap["breaks"][0]["vastUrl"], "https://ads.example.test/vast/post?a=1&b=2")

    def test_vast2_wrapper_with_cdata_target(self):
        info = adcheck.parse_vast(b"""<VAST version="2.0"><Ad id="a"><Wrapper><AdSystem>S</AdSystem>
          <VASTAdTagURI><![CDATA[https://ads.example.test/vast/next]]></VASTAdTagURI></Wrapper></Ad></VAST>""")
        self.assertTrue(info["isWrapper"])
        self.assertEqual(info["nextUrl"], "https://ads.example.test/vast/next")
        self.assertEqual(info["version"], "2.0")

    def test_non_http_wrapper_target_is_not_followed(self):
        info = adcheck.parse_vast(b"<VAST><Ad><Wrapper><VASTAdTagURI>file:///etc/passwd</VASTAdTagURI></Wrapper></Ad></VAST>")
        self.assertIsNone(info["nextUrl"])
        self.assertTrue(info["hasNextTag"])

    def test_wrapper_to_private_host_is_refused_without_a_request(self):
        class Strict(FakeOpener):
            allow_private = False
        opener = Strict({TAG_URL: (200, VMAP_OK), "https://ads.example.test/vast/pre?x=1": (200, VAST_WRAPPER)})
        def resolver(host, port):
            ip = "10.0.0.5" if host == "internal.example.test" else "93.184.216.34"
            return [(2, 1, 6, "", (ip, 443))]
        original = adcheck.check_host_allowed
        adcheck.check_host_allowed = lambda url, allow_private=False: original(url, allow_private=allow_private, resolver=resolver)
        try:
            opener.routes["https://ads.example.test/vast/pre?x=1"] = (200, VAST_WRAPPER.replace(
                b"ads.example.test/vast/inline", b"internal.example.test/vast"))
            result = adcheck.run_ad_check([tag_event()], TAG_HASH, opener=opener)
        finally:
            adcheck.check_host_allowed = original
        self.assertFalse(any("internal.example.test" in u for u in opener.requested))
        self.assertIn("private or local", result["breaks"][0]["chain"][-1]["error"])

    def test_redirect_to_private_host_is_refused(self):
        from bridge import ffprobe
        handler = ffprobe._HttpOnlyRedirectHandler()
        original = ffprobe.check_host_allowed
        ffprobe.check_host_allowed = lambda url, allow_private=False: original(
            url, allow_private=allow_private, resolver=lambda h, p: [(2, 1, 6, "", ("127.0.0.1", 80))])
        try:
            with self.assertRaises(ProbeError):
                handler.redirect_request(None, None, 302, "Found", {}, "http://localhost.example.test/x?t=1")
            with self.assertRaises(ProbeError):
                handler.redirect_request(None, None, 302, "Found", {}, "file:///etc/passwd")
        finally:
            ffprobe.check_host_allowed = original

    def test_break_vast_urls_are_returned_without_query(self):
        vmap = b"""<VMAP xmlns="http://www.iab.com/VAST/VMAP/1.0"><AdBreak timeOffset="start" breakType="linear">
          <AdSource><AdTagURI>https://ads.example.test/vast?token=SECRET&amp;x=1</AdTagURI></AdSource>
          </AdBreak></VMAP>"""
        opener = FakeOpener({
            TAG_URL: (200, vmap),
            "https://ads.example.test/vast?token=SECRET&x=1": (200, VAST_INLINE),
        })
        result = adcheck.run_ad_check([tag_event()], TAG_HASH, opener=opener)
        self.assertNotIn("SECRET", repr(result))
        self.assertEqual(result["breaks"][0]["vastUrl"], "https://ads.example.test/vast")

    def test_library_errors_do_not_leak_the_url(self):
        import http.client

        class Boom(FakeOpener):
            def open(self, request, timeout=None):
                raise http.client.InvalidURL("URL can't contain control characters. '/vmap?sid=secret-token'")
        result = adcheck.run_ad_check([tag_event()], TAG_HASH, opener=Boom({}))
        self.assertNotIn("secret-token", str(result))
        self.assertIn("failed", result["error"])

    def test_oversized_document_is_refused(self):
        opener = FakeOpener({TAG_URL: (200, b"<VAST>" + b"x" * adcheck.MAX_XML_BYTES + b"</VAST>")})
        result = adcheck.run_ad_check([tag_event()], TAG_HASH, opener=opener)
        self.assertIn("larger than", result["error"])

    def test_details_that_are_not_a_dict_are_skipped(self):
        events = [{"category": "ADS", "event": "TagRequested", "details": "oops"}, tag_event()]
        self.assertEqual(adcheck.select_tag(events, TAG_HASH), TAG_URL)

    def test_non_string_hash_is_refused(self):
        for bad in (None, 5, ["abc123"], {"a": 1}):
            with self.assertRaises(ProbeError):
                adcheck.select_tag([tag_event()], bad)

    def test_display_url_survives_a_bad_port(self):
        self.assertEqual(adcheck.display_url("https://ads.example.test:99999999/a?t=1"), "unknown-url")


class ReportTest(unittest.TestCase):
    """The report groups breaks by VAST URL, fetches each URL once, and marks breaks that hit the fetch limit."""

    def _vmap(self, urls):
        breaks = "".join(
            '<vmap:AdBreak timeOffset="00:00:10.000" breakType="linear" breakId="b%d">'
            '<vmap:AdSource id="s%d" allowMultipleAds="false" followRedirects="true">'
            '<vmap:AdTagURI templateType="vast3"><![CDATA[%s]]></vmap:AdTagURI></vmap:AdSource></vmap:AdBreak>'
            % (i, i, url) for i, url in enumerate(urls)
        )
        return ('<?xml version="1.0"?><vmap:VMAP xmlns:vmap="http://www.iab.net/videosuite/vmap" version="1.0">'
                + breaks + "</vmap:VMAP>").encode()

    def test_same_vast_url_is_fetched_once_and_grouped(self):
        same = "https://ads.example.test/vast/same?token=secret"
        opener = FakeOpener({TAG_URL: (200, self._vmap([same, same, same])),
                             "https://ads.example.test/vast/same?token=secret": (200, VAST_INLINE)})
        result = adcheck.run_ad_check([tag_event()], TAG_HASH, opener=opener)
        report = result["report"]
        self.assertEqual(opener.requested.count("https://ads.example.test/vast/same?token=secret"), 1)
        self.assertEqual(report["uniqueVastUrls"], 1)
        self.assertEqual(report["positions"][0]["breaks"], 3)
        self.assertEqual(report["positions"][0]["withAds"], 3)
        self.assertEqual(report["verdict"], "ok")
        self.assertNotIn("token=secret", str(result))

    def test_breaks_past_the_fetch_limit_are_reported_not_checked(self):
        urls = ["https://ads.example.test/vast/%d" % i for i in range(25)]
        routes = {TAG_URL: (200, self._vmap(urls))}
        for url in urls:
            routes[url] = (200, VAST_INLINE)
        result = adcheck.run_ad_check([tag_event()], TAG_HASH, opener=FakeOpener(routes))
        report = result["report"]
        self.assertEqual(report["breaksInVmap"], 25)
        self.assertEqual(report["notChecked"], 25 - (adcheck.MAX_FETCHES - 1))
        self.assertEqual(report["verdict"], "partial")


if __name__ == "__main__":
    unittest.main()
