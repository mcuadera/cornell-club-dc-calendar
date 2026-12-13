#!/usr/bin/env python3
"""Convert the Cornell Club of Washington Wild Apricot RSS feed to iCalendar."""
from __future__ import annotations

import hashlib
import html
import html.entities
from html.parser import HTMLParser
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, time, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

FEED_URL = os.getenv(
    "RSS_URL",
    "https://cornellclubdc.org/page-1862685/EventModule/3886318/RSS",
)
OUTPUT = Path(os.getenv("OUTPUT_ICS", "public/cornell-club-dc.ics"))
LOCAL_TZ = ZoneInfo("America/New_York")


class _DescriptionParser(HTMLParser):
    """Extract readable event text while preserving structure and useful links."""

    BLOCK_TAGS = {"p", "div", "ul", "ol", "li", "br", "tr"}
    SKIP_TAGS = {"script", "style"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip_depth = 0
        self.anchors: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP_TAGS:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag == "a":
            href = dict(attrs).get("href") or ""
            self.anchors.append({"href": href, "text": ""})
        if tag == "li":
            self.parts.append("\\n• ")
        elif tag in self.BLOCK_TAGS:
            self.parts.append("\\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP_TAGS:
            if self.skip_depth:
                self.skip_depth -= 1
            return
        if self.skip_depth:
            return
        if tag == "a" and self.anchors:
            anchor = self.anchors.pop()
            label = anchor["text"].strip()
            href = anchor["href"].strip()
            if label:
                self.parts.append(label)
            if href and href != label:
                self.parts.append(f" ({href})")
        elif tag in self.BLOCK_TAGS:
            self.parts.append("\\n")

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return
        if self.anchors:
            self.anchors[-1]["text"] += data
        else:
            self.parts.append(data)


def plain_text(value: str) -> str:
    # Wild Apricot sometimes entity-encodes the HTML tags themselves. Decode
    # before parsing so encoded <p>, <br>, and <a> elements are handled as markup.
    parser = _DescriptionParser()
    parser.feed(html.unescape(value or ""))
    parser.close()
    text = "".join(parser.parts).replace("\\r", "\\n")
    cleaned = []
    for line in text.splitlines():
        line = re.sub(r"[\\t ]+", " ", line).strip()
        if line:
            cleaned.append(line)
        elif cleaned and cleaned[-1] != "":
            cleaned.append("")
    return re.sub(r"\\n{3,}", "\\n\\n", "\\n".join(cleaned)).strip()


def event_date(title: str, description: str) -> date | None:
    # Wild Apricot titles commonly end with (MM/DD/YYYY). Prefer this over pubDate:
    # several feed entries publish at UTC midnight on the day after the local event.
    for source in (title, plain_text(description)):
        match = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", source)
        if match:
            try:
                return date(int(match.group(3)), int(match.group(1)), int(match.group(2)))
            except ValueError:
                pass
    return None


def event_start_time(description: str) -> time | None:
    text = plain_text(description)
    # Only accept an explicit clock time in the event description. Do not interpret
    # RSS pubDate as the event start: it is often a publication/update timestamp.
    patterns = [
        r"\b(?:Time|Start(?:s| time)?|Doors open)\s*:?\s*(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)\b",
        r"\b(\d{1,2}):(\d{2})\s*(a\.?m\.?|p\.?m\.?)\b",
        r"\b(\d{1,2})\s*(a\.?m\.?|p\.?m\.?)\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if not match:
            continue
        groups = match.groups()
        hour = int(groups[0])
        minute = int(groups[1] or 0) if len(groups) == 3 else 0
        ampm = (groups[2] if len(groups) == 3 else groups[1]).lower().replace(".", "")
        if hour < 1 or hour > 12 or minute > 59:
            continue
        if ampm == "pm" and hour != 12:
            hour += 12
        if ampm == "am" and hour == 12:
            hour = 0
        return time(hour, minute)
    return None


def event_location(description: str) -> str | None:
    text = plain_text(description)
    match = re.search(r"\bLocation\s*:\s*(.+?)(?=\n|\b(?:Agenda|Questions?|Cost|Tickets?)\s*:|$)", text, re.IGNORECASE)
    if match:
        value = match.group(1).strip(" .;\t")
        value = re.split(r"(?<=[.!?])\s+(?=[A-Z])", value, maxsplit=1)[0].strip()
        if value and len(value) < 240:
            return value
    return None


def ics_escape(value: str) -> str:
    return (value.replace("\\", "\\\\").replace(";", r"\;")
            .replace(",", r"\,").replace("\r\n", r"\n")
            .replace("\n", r"\n").replace("\r", r"\n"))


def fold_line(line: str) -> str:
    # RFC 5545: fold at 75 octets, not characters.
    out, current, size = [], "", 0
    for char in line:
        n = len(char.encode("utf-8"))
        if size + n > 75:
            out.append(current)
            current, size = " " + char, 1 + n
        else:
            current += char
            size += n
    out.append(current)
    return "\r\n".join(out)


def fetch_feed() -> bytes:
    request = urllib.request.Request(FEED_URL, headers={"User-Agent": "CCW-iCalendar/1.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()


def write_index() -> None:
    """Create the Pages landing page alongside the generated calendar feed."""
    page = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="description" content="Subscribe to the Cornell Club of Washington DC events calendar.">
  <title>Cornell Club of Washington — Events Calendar</title>
  <style>
    :root { color-scheme: light dark; font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
    body { max-width: 680px; margin: 12vh auto; padding: 0 24px; line-height: 1.6; }
    h1 { line-height: 1.15; }
    .actions { display: flex; flex-wrap: wrap; gap: 12px; margin: 28px 0; }
    a.button { display: inline-block; padding: 11px 16px; border: 1px solid currentColor; border-radius: 8px; text-decoration: none; font-weight: 600; }
    code { overflow-wrap: anywhere; }
    .muted { opacity: .75; }
  </style>
</head>
<body>
  <main>
    <p class="muted">CORNELL CLUB OF WASHINGTON</p>
    <h1>Events Calendar</h1>
    <p>Subscribe to Cornell Club of Washington events in Apple Calendar, Google Calendar, Outlook, or another calendar app that supports iCalendar subscriptions.</p>
    <div class="actions">
      <a class="button" href="webcal://mcuadera.github.io/cornell-club-dc-calendar/cornell-club-dc.ics">Subscribe to calendar</a>
      <a class="button" href="cornell-club-dc.ics">View calendar feed</a>
    </div>
    <h2>Calendar feed URL</h2>
    <p><code>https://mcuadera.github.io/cornell-club-dc-calendar/cornell-club-dc.ics</code></p>
    <p class="muted">The feed is refreshed automatically every six hours. Calendar apps may take additional time to check for updates.</p>
    <p><a href="https://cornellclubdc.org/">Visit the Cornell Club of Washington website</a></p>
  </main>
</body>
</html>
"""
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    (OUTPUT.parent / "index.html").write_text(page, encoding="utf-8")


def convert(xml_bytes: bytes) -> tuple[str, int, int]:
    # Wild Apricot places HTML markup directly inside RSS description elements.
    # Protect that markup as CDATA before parsing so HTML entities and attributes
    # do not get mistaken for malformed XML.
    raw = xml_bytes.decode("utf-8-sig")
    raw = re.sub(
        r"(<description>\s*)(.*?)(\s*</description>)",
        lambda m: m.group(1) + "<![CDATA[" + m.group(2).replace("]]> ", "]] >") + "]] >".replace("]] >", "]]>") + m.group(3),
        raw, flags=re.IGNORECASE | re.DOTALL,
    )
    root = ET.fromstring(raw)
    channel = root.find("channel")
    if channel is None:
        raise ValueError("RSS channel element not found")

    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//CCW RSS to iCalendar//EN",
        "CALSCALE:GREGORIAN", "METHOD:PUBLISH", "X-WR-CALNAME:Cornell Club of Washington DC",
        "X-WR-TIMEZONE:America/New_York",
    ]
    added = skipped = 0
    for item in channel.findall("item"):
        title = (item.findtext("title") or "").strip()
        desc = item.findtext("description") or ""
        link = (item.findtext("link") or "").strip()
        guid = (item.findtext("guid") or link or title).strip()
        day = event_date(title, desc)
        if not title or not day:
            skipped += 1
            continue

        start = event_start_time(desc)
        location = event_location(desc)
        uid = hashlib.sha256(guid.encode("utf-8")).hexdigest() + "@cornellclubdc.org"
        lines.extend(["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{now}",
                      f"SUMMARY:{ics_escape(title)}"])
        if start:
            local_start = datetime.combine(day, start, LOCAL_TZ)
            lines.append("DTSTART;TZID=America/New_York:" + local_start.strftime("%Y%m%dT%H%M%S"))
        else:
            lines.append("DTSTART;VALUE=DATE:" + day.strftime("%Y%m%d"))
            lines.append("X-MICROSOFT-CDO-ALLDAYEVENT:TRUE")
        if location:
            lines.append("LOCATION:" + ics_escape(location))
        description_text = plain_text(desc)
        if link:
            description_text = (description_text + "\n\nEvent details: " + link).strip()
            lines.append("URL:" + link)
        if description_text:
            lines.append("DESCRIPTION:" + ics_escape(description_text[:7000]))
        lines.extend(["END:VEVENT"])
        added += 1

    lines.append("END:VCALENDAR")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text("\r\n".join(fold_line(line) for line in lines) + "\r\n", encoding="utf-8")
    write_index()
    return str(OUTPUT), added, skipped


if __name__ == "__main__":
    try:
        data = fetch_feed()
        path, added, skipped = convert(data)
        print(f"Wrote {path}: {added} events included; {skipped} skipped (no usable title/date).")
    except Exception as exc:
        print(f"Calendar generation failed: {exc}", file=sys.stderr)
        raise
