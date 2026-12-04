"""VMAP/VAST check for ad tags recorded in a session (plan section 16, T4).

The bridge never accepts a URL from the request body. The caller names an ad tag by its
``uriHash``, and the URL is taken from the session's ``ADS/TagRequested`` event. Every fetch
reuses the ffprobe SSRF guard (``check_host_allowed`` on each hop, http/https only).

Tracking, impression and error URLs are reported as present or absent. They are never fetched.
"""
import http.client
import socket
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from xml.parsers import expat

from bridge.ffprobe import (
    REDACTED_MESSAGE,
    ProbeError,
    build_opener,
    check_host_allowed,
    is_allowed_url,
)

MAX_XML_BYTES = 1_000_000
MAX_WRAPPER_DEPTH = 5
MAX_AD_BREAKS = 50
MAX_FETCHES = 20
FETCH_TIMEOUT_S = 15
ACCEPT_HEADER = "application/xml, text/xml;q=0.9, */*;q=0.1"

__all__ = ["build_opener", "run_ad_check", "parse_vast", "parse_vmap", "select_tag", "display_url"]


def display_url(url):
    """Scheme, host and path only. Query strings often carry tokens, so they are never shown."""
    try:
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname or "unknown-host"
        if ":" in host:
            host = f"[{host}]"
        if parsed.port:
            host = f"{host}:{parsed.port}"
        return urllib.parse.urlunsplit((parsed.scheme, host, parsed.path, "", ""))
    except (ValueError, TypeError, AttributeError):
        return "unknown-url"


def _safe_error(exc):
    """A message that cannot carry a URL: library errors can quote the request path and query."""
    if isinstance(exc, ProbeError):
        return str(exc)
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "The request timed out."
    return f"The request failed ({type(exc).__name__})."


_FETCH_ERRORS = (ProbeError, OSError, ValueError, http.client.HTTPException)


def select_tag(session_events, uri_hash, redacted=False):
    """Return the raw tag URL for ``uri_hash`` from the session's ADS/TagRequested events."""
    if redacted:
        raise ProbeError(REDACTED_MESSAGE)
    if not isinstance(uri_hash, str) or not uri_hash:
        raise ProbeError("uriHash is required.")
    for event in reversed(session_events or []):
        if not isinstance(event, dict):
            continue
        if event.get("category", event.get("cat")) != "ADS" or event.get("event") != "TagRequested":
            continue
        details = event.get("details")
        if not isinstance(details, dict):
            continue
        if details.get("uriHash") != uri_hash:
            continue
        raw_uri = details.get("uriRaw")
        if not raw_uri:
            raise ProbeError(REDACTED_MESSAGE)
        if not is_allowed_url(raw_uri):
            raise ProbeError("This ad tag has a URL scheme that cannot be checked.")
        return raw_uri
    raise ProbeError("No ad tag with that id is recorded in this session.")


def _local(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _refuse_dtd(*_args):
    raise ValueError("XML with a DTD or entity declaration is refused.")


def _parse_xml(data):
    # DTDs and entity declarations are refused outright, which blocks entity-expansion attacks.
    # The expat handlers see the real declarations in any encoding and at any offset; a byte scan
    # of the head would miss UTF-16 documents and a DOCTYPE placed after padding comments.
    guard = expat.ParserCreate()
    guard.StartDoctypeDeclHandler = _refuse_dtd
    guard.EntityDeclHandler = _refuse_dtd
    try:
        guard.Parse(data, True)
    except expat.ExpatError:
        pass  # malformed XML: ET.fromstring below raises the ParseError callers handle
    return ET.fromstring(data)


def _text(element):
    return (element.text or "").strip() if element is not None else ""


def _children(element, name):
    return [child for child in element.iter() if _local(child.tag) == name]


def parse_vmap(data):
    """Parse a VMAP document into its ad breaks. Raises ValueError when it is not a VMAP."""
    root = _parse_xml(data)
    if _local(root.tag) != "VMAP":
        raise ValueError("The document is not a VMAP.")
    breaks = []
    for ad_break in _children(root, "AdBreak")[:MAX_AD_BREAKS]:
        tag_url = None
        inline = False
        for source in _children(ad_break, "AdSource"):
            for tag in _children(source, "AdTagURI"):
                tag_url = _text(tag) or tag_url
            if _children(source, "VASTAdData"):
                inline = True
        breaks.append({
            "timeOffset": ad_break.get("timeOffset"),
            "breakType": ad_break.get("breakType"),
            "vastUrl": tag_url if tag_url and is_allowed_url(tag_url) else None,
            "inline": inline,
            "hasTag": bool(tag_url),
        })
    return {"breaks": breaks, "breakCount": len(breaks)}


def parse_vast(data):
    """Summarise one VAST document. Wrappers name the next hop; inline ads count their media."""
    root = _parse_xml(data)
    if _local(root.tag) != "VAST":
        raise ValueError("The document is not a VAST.")
    wrapper = next((el for el in root.iter() if _local(el.tag) == "Wrapper"), None)
    next_url = None
    if wrapper is not None:
        for tag in _children(wrapper, "VASTAdTagURI"):
            next_url = _text(tag) or next_url
    media_files = len(_children(root, "MediaFile"))
    tracking_present = any(
        _local(el.tag) in ("Impression", "Tracking", "Error") and _text(el)
        for el in root.iter()
    )
    return {
        "version": root.get("version"),
        "isWrapper": wrapper is not None,
        "nextUrl": next_url if next_url and is_allowed_url(next_url) else None,
        "hasNextTag": bool(next_url),
        "ads": len(_children(root, "Ad")),
        "mediaFiles": media_files,
        "trackingPresent": tracking_present,
    }


def _fetch(url, opener):
    """Fetch one URL with the SSRF guard. Returns (status, body). Body is None when not fetched."""
    check_host_allowed(url, allow_private=getattr(opener, "allow_private", False))
    request = urllib.request.Request(url, headers={"Accept": ACCEPT_HEADER})
    try:
        with opener.open(request, timeout=FETCH_TIMEOUT_S) as response:
            body = response.read(MAX_XML_BYTES + 1)
            status = getattr(response, "status", 200)
    except urllib.error.HTTPError as e:
        return e.code, None
    if len(body) > MAX_XML_BYTES:
        raise ProbeError("The document is larger than the check limit.")
    return status, body


def _step(url, status, error=None, info=None):
    step = {"url": display_url(url), "status": status, "error": error, "parsed": False}
    if info:
        step.update(info)
        step["parsed"] = True
    return step


def _follow_vast(url, opener, budget, first=None):
    """Follow VAST wrappers from ``url``. Returns the list of steps. Stops on a cycle or the depth limit.
    ``first`` is an already fetched (status, body) for ``url``, so it is not fetched or counted again."""
    chain = []
    seen = set()
    current = url
    for _ in range(MAX_WRAPPER_DEPTH + 1):
        if current in seen:
            chain.append(_step(current, None, error="Wrapper cycle."))
            break
        seen.add(current)
        if first is not None:
            status, body = first
            first = None
        else:
            if budget["fetches"] >= MAX_FETCHES:
                chain.append(_step(current, None, error="Fetch limit reached."))
                break
            budget["fetches"] += 1
            try:
                status, body = _fetch(current, opener)
            except _FETCH_ERRORS as e:
                chain.append(_step(current, None, error=_safe_error(e)))
                break
        if body is None:
            chain.append(_step(current, status, error=f"HTTP {status}."))
            break
        try:
            info = parse_vast(body)
        except (ET.ParseError, ValueError) as e:
            chain.append(_step(current, status, error=f"Not valid VAST: {e}"))
            break
        chain.append(_step(current, status, info=info))
        if not info["isWrapper"]:
            break
        if not info["nextUrl"]:
            chain[-1]["error"] = "Wrapper has no usable VASTAdTagURI."
            break
        current = info["nextUrl"]
    else:
        chain.append(_step(current, None, error="Wrapper depth limit reached."))
    return chain


def run_ad_check(session_events, uri_hash, *, redacted=False, opener=None):
    """Check one ad tag from the session: VMAP (or a plain VAST tag), then each break's VAST chain."""
    tag_url = select_tag(session_events, uri_hash, redacted=redacted)
    opener = opener or build_opener()
    budget = {"fetches": 0}
    budget["fetches"] += 1
    try:
        status, body = _fetch(tag_url, opener)
    except _FETCH_ERRORS as e:
        return {"tag": display_url(tag_url), "tagStatus": None, "error": _safe_error(e), "breaks": []}
    if body is None:
        return {"tag": display_url(tag_url), "tagStatus": status, "error": f"HTTP {status}.", "breaks": []}

    try:
        vmap = parse_vmap(body)
    except (ET.ParseError, ValueError):
        # Not a VMAP: treat the tag as a plain VAST document and check its wrapper chain.
        try:
            parse_vast(body)
        except (ET.ParseError, ValueError) as e:
            return {"tag": display_url(tag_url), "tagStatus": status,
                    "error": f"Neither VMAP nor VAST: {e}", "breaks": []}
        chain = _follow_vast(tag_url, opener, budget, first=(status, body))
        return {"tag": display_url(tag_url), "tagStatus": status, "error": None, "kind": "vast",
                "breaks": [{"timeOffset": None, "breakType": None, "inline": False, "chain": chain}],
                "summary": _summary([chain])}

    breaks = []
    for item in vmap["breaks"]:
        if item["vastUrl"]:
            chain = _follow_vast(item["vastUrl"], opener, budget)
        elif item["inline"]:
            chain = [{"url": None, "status": None, "error": None, "inline": True, "parsed": False}]
        else:
            chain = [{"url": None, "status": None, "error": "No VAST tag in this break.", "parsed": False}]
        # The VAST URL can carry tokens in its query, so only scheme, host and path are returned.
        shown = display_url(item["vastUrl"]) if item["vastUrl"] else None
        breaks.append({**item, "vastUrl": shown, "chain": chain})
    return {"tag": display_url(tag_url), "tagStatus": status, "error": None, "kind": "vmap",
            "breakCount": vmap["breakCount"], "breaks": breaks,
            "summary": _summary([b["chain"] for b in breaks])}


def _summary(chains):
    """A break counts as having ads when its last VAST step parsed cleanly and contains ads.
    Inline VAST inside a VMAP is not expanded here, so it is not counted as verified."""
    with_ads = 0
    for chain in chains:
        last = chain[-1] if chain else {}
        if last.get("parsed") and not last.get("error") and last.get("ads", 0) > 0:
            with_ads += 1
    return {"breaks": len(chains), "breaksWithAds": with_ads}
