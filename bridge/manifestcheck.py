"""Manifest check (F9): fetch one manifest the session requested and compare it with what the profiler captured.

Only URLs recorded in the session are fetched, chosen by index, so the bridge cannot be pointed at
an arbitrary address. The fetch goes through adcheck's SSRF guard. Only raw-capture sessions record
the full URL, so a redacted session reports why it cannot be fetched.
"""
import re
import xml.etree.ElementTree as ET

from bridge import adcheck

_ISO_DURATION = re.compile(
    r"^P(?:(\d+(?:\.\d+)?)D)?(?:T(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?)?$"
)


def _local(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def iso_duration_ms(value):
    """ISO 8601 duration such as PT2S or PT1M30.5S, in milliseconds. None when absent or not a duration."""
    if not value:
        return None
    m = _ISO_DURATION.match(value.strip())
    if not m or value.strip() in ("P", "PT"):
        return None
    days, hours, minutes, seconds = (float(x) if x else 0.0 for x in m.groups())
    return int(round(((days * 24 + hours) * 60 + minutes) * 60000 + seconds * 1000))


def manifest_requests(events):
    """Distinct manifest URLs the session requested, in order of first request.

    Each entry has ``url`` (the raw URL, or None when the session kept only a redacted one) and
    ``count``. The list order matches the dashboard's manifest list, which sorts by first request.
    """
    found = {}
    order = []
    for e in events:
        if e.get("cat") != "CHUNK":
            continue
        d = e.get("details") or {}
        if str(d.get("dataType", "")).upper() != "MANIFEST":
            continue
        key = d.get("uriRaw") or d.get("uriRedacted") or ""
        if not key:
            continue
        if key not in found:
            found[key] = {"url": d.get("uriRaw") or None, "key": key, "count": 0}
            order.append(key)
        found[key]["count"] += 1
    return [found[k] for k in order]


def captured_facts(events):
    """Facts from the latest content manifest refresh that carries a parsed manifest. None when there is none."""
    best = None
    for e in events:
        if e.get("event") != "Refresh" or str(e.get("cat", "")).upper() != "MANIFEST":
            continue
        d = e.get("details") or {}
        if d.get("manifestType") is None:
            continue
        if str(e.get("contentKind") or e.get("kind") or "").upper() != "CONTENT":
            continue
        best = {
            "manifestType": d.get("manifestType"),
            "isLive": d.get("isLive") is True,
            "minimumUpdatePeriodMs": d.get("minimumUpdatePeriodMs"),
            "timeShiftBufferDepthMs": d.get("timeShiftBufferDepthMs"),
            "periodCount": d.get("periodCount"),
        }
    return best


def parse_hls(text):
    lines = [line.strip() for line in text.splitlines()]
    playlist_type = next((l.split(":", 1)[1] for l in lines if l.startswith("#EXT-X-PLAYLIST-TYPE:")), None)
    target = next((l.split(":", 1)[1] for l in lines if l.startswith("#EXT-X-TARGETDURATION:")), None)
    ended = "#EXT-X-ENDLIST" in lines
    master = any(l.startswith("#EXT-X-STREAM-INF") for l in lines)
    segments = sum(1 for l in lines if l and not l.startswith("#"))
    return {
        "kind": "HLS",
        "isMaster": master,
        "playlistType": playlist_type,
        "targetDurationS": float(target) if target and target.replace(".", "", 1).isdigit() else None,
        "ended": ended,
        "segments": segments,
        "isLive": not master and not ended and playlist_type != "VOD",
    }


def parse_dash(text):
    try:
        root = ET.fromstring(text.encode("utf-8"))
    except ET.ParseError as e:
        return {"kind": "DASH", "error": f"Malformed MPD XML: {e}"}
    if _local(root.tag) != "MPD":
        return {"kind": "DASH", "error": "Root element is not MPD."}
    periods = sum(1 for el in root.iter() if _local(el.tag) == "Period")
    mpd_type = root.get("type", "static")

    # Segment duration from SegmentTemplate @duration (first one found)
    seg_duration_ms = None
    seg_start_number = None
    for el in root.iter():
        if _local(el.tag) == "SegmentTemplate":
            dur = el.get("duration")
            if dur:
                # duration is typically a plain number (ms timescale units), or ISO 8601
                seg_duration_ms = iso_duration_ms(dur)
                if seg_duration_ms is None and dur.isdigit():
                    seg_duration_ms = int(dur)
            seg_start_number = el.get("startNumber")
            break

    # DRM KID from ContentProtection elements
    drm_kids = []
    for el in root.iter():
        if _local(el.tag) == "ContentProtection":
            kid = el.get("value") or el.get("KID") or el.get("kid")
            if kid:
                drm_kids.append(kid)
            # Also check cenc:default_KID attribute
            for attr_name, attr_val in el.attrib.items():
                if "KID" in attr_name.upper() or "kid" in attr_name.lower():
                    if attr_val and attr_val not in drm_kids:
                        drm_kids.append(attr_val)

    # Suggested presentation delay (live)
    suggested_delay_ms = iso_duration_ms(root.get("suggestedPresentationDelay"))

    return {
        "kind": "DASH",
        "type": mpd_type,
        "isLive": mpd_type == "dynamic",
        "minimumUpdatePeriodMs": iso_duration_ms(root.get("minimumUpdatePeriod")),
        "timeShiftBufferDepthMs": iso_duration_ms(root.get("timeShiftBufferDepth")),
        "mediaPresentationDurationMs": iso_duration_ms(root.get("mediaPresentationDuration")),
        "periodCount": periods,
        "segmentDurationMs": seg_duration_ms,
        "segmentStartNumber": seg_start_number,
        "publishTime": root.get("publishTime"),
        "availabilityStartTime": root.get("availabilityStartTime"),
        "minBufferTimeMs": iso_duration_ms(root.get("minBufferTime")),
        "profiles": root.get("profiles"),
        "suggestedPresentationDelayMs": suggested_delay_ms,
        "drmKids": drm_kids,
    }


def parse_manifest(body):
    text = body.decode("utf-8", "replace").lstrip("﻿ \t\r\n")
    if text.startswith("#EXTM3U"):
        return parse_hls(text)
    if "<MPD" in text[:4000]:
        return parse_dash(text)
    return {"kind": None, "error": "Not a DASH MPD or HLS playlist."}


def _compare(name, declared, captured):
    if declared is None and captured is None:
        status = "match"  # neither side has the value, so they agree
    elif captured is None:
        status = "not captured"  # the manifest declares it but the profiler did not record it
    else:
        status = "match" if declared == captured else "mismatch"
    return {"check": name, "declared": declared, "captured": captured, "status": status}


def compare(parsed, captured):
    """Checks the manifest's declared values against the captured ones. Live/VOD is compared first."""
    if captured is None:
        return [_compare("isLive", parsed.get("isLive"), None)]
    checks = [_compare("isLive", parsed.get("isLive"), captured.get("isLive"))]
    if parsed.get("kind") == "DASH":
        checks.append(_compare("minimumUpdatePeriodMs", parsed.get("minimumUpdatePeriodMs"), captured.get("minimumUpdatePeriodMs")))
        checks.append(_compare("timeShiftBufferDepthMs", parsed.get("timeShiftBufferDepthMs"), captured.get("timeShiftBufferDepthMs")))
        checks.append(_compare("periodCount", parsed.get("periodCount"), captured.get("periodCount")))
    return checks


def run_manifest_check(events, index, *, opener):
    """Fetch manifest ``index`` of the session and validate it. Returns a report dict, or an error dict."""
    requests = manifest_requests(events)
    if not isinstance(index, int) or isinstance(index, bool) or not (0 <= index < len(requests)):
        return {"error": "No manifest with that number in this session.", "manifests": len(requests)}
    entry = requests[index]
    if not entry["url"]:
        return {
            "error": "This session kept only a redacted manifest URL. Fetch needs a raw-capture session.",
            "manifests": len(requests),
        }
    url = entry["url"]
    status, body = adcheck._fetch(url, opener)
    if body is None:
        return {"url": adcheck.display_url(url), "httpStatus": status, "error": f"HTTP {status}"}
    parsed = parse_manifest(body)
    captured = captured_facts(events)
    return {
        "url": adcheck.display_url(url),
        "httpStatus": status,
        "bytes": len(body),
        "declared": parsed,
        "captured": captured,
        "checks": compare(parsed, captured),
        "error": parsed.get("error"),
    }
