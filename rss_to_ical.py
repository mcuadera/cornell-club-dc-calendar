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
            self.parts.append("\n• ")
        elif tag in self.BLOCK_TAGS:
            self.parts.append("\n")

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
            self.parts.append("\n")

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
    text = "".join(parser.parts).replace("\r", "\n")
    cleaned = []
    for line in text.splitlines():
        line = re.sub(r"[\t ]+", " ", line).strip()
        if line:
            cleaned.append(line)
        elif cleaned and cleaned[-1] != "":
            cleaned.append("")
    return re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned)).strip()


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
  <meta name="description" content="Subscribe to the Cornell Club of Washington events calendar.">
  <meta name="theme-color" content="#B31B1B">
  <title>Cornell Club of Washington | Events Calendar</title>
  <style>
    :root {
      color-scheme: light;
      --cornell-red: #B31B1B;
      --ink: #242424;
      --muted: #666;
      --paper: #faf9f6;
      --line: #e8e2dc;
      font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }
    * { box-sizing: border-box; }
    body { margin: 0; background: var(--paper); color: var(--ink); line-height: 1.6; }
    .topbar { height: 9px; background: var(--cornell-red); }
    main { width: min(760px, calc(100% - 40px)); margin: 0 auto; padding: 64px 0 42px; }
    .eyebrow { color: var(--cornell-red); font-size: .76rem; font-weight: 750; letter-spacing: .14em; text-transform: uppercase; }
    h1 { max-width: 620px; margin: 12px 0 16px; font-family: Georgia, "Times New Roman", serif; font-size: clamp(2.5rem, 7vw, 4rem); font-weight: 600; letter-spacing: -.045em; line-height: 1.04; }
    .intro { max-width: 620px; color: #505050; font-size: 1.08rem; }
    .hero { padding: 0 0 34px; border-bottom: 1px solid var(--line); }
    .actions { display: flex; flex-wrap: wrap; gap: 12px; margin: 26px 0 0; }
    a.button { display: inline-flex; align-items: center; justify-content: center; min-height: 46px; padding: 11px 18px; border: 1px solid var(--cornell-red); border-radius: 5px; color: var(--cornell-red); font-weight: 700; text-decoration: none; }
    a.button.primary { background: var(--cornell-red); color: white; }
    a.button:hover { filter: brightness(.92); }
    .feed { margin-top: 24px; padding: 16px 18px; border: 1px solid var(--line); border-radius: 6px; background: white; }
    .feed-label { margin: 0 0 5px; color: var(--muted); font-size: .78rem; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; }
    code { overflow-wrap: anywhere; font-size: .9rem; }
    h2 { margin: 34px 0 12px; font-family: Georgia, "Times New Roman", serif; font-size: 1.65rem; font-weight: 600; }
    .steps { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
    .step-card { padding: 19px 20px; border: 1px solid var(--line); border-radius: 6px; background: white; }
    .step-card h3 { margin: 0 0 9px; font-size: 1.02rem; }
    .step-card ol { margin: 0; padding-left: 19px; color: #505050; font-size: .94rem; }
    .step-card li + li { margin-top: 7px; }
    .note { margin: 18px 0 0; color: var(--muted); font-size: .9rem; }
    .club-link { color: var(--cornell-red); font-weight: 650; text-decoration-thickness: 1px; text-underline-offset: 3px; }
    footer { margin-top: 46px; padding-top: 20px; border-top: 1px solid var(--line); color: var(--muted); font-size: .86rem; }
    @media (max-width: 600px) {
      main { padding-top: 42px; }
      .steps { grid-template-columns: 1fr; }
      .actions a { width: 100%; }
    }
  </style>
</head>
<body>
  <div class="topbar" aria-hidden="true"></div>
  <main>
    <section class="hero">
      <div class="eyebrow">Cornell Club of Washington</div>
      <h1>Good things happen when Big Red gets together.</h1>
      <p class="intro">Keep up with club gatherings, programs, and events around the Washington, DC area. Add the calendar once and new events will appear automatically.</p>
      <div class="actions">
        <a class="button primary" href="webcal://mcuadera.github.io/cornell-club-dc-calendar/cornell-club-dc.ics">Subscribe to calendar</a>
        <a class="button" href="cornell-club-dc.ics">Open calendar feed</a>
      </div>
      <div class="feed">
        <p class="feed-label">Calendar subscription address</p>
        <code>https://mcuadera.github.io/cornell-club-dc-calendar/cornell-club-dc.ics</code>
      </div>
    </section>

    <section aria-labelledby="subscribe-heading">
      <h2 id="subscribe-heading">How to subscribe</h2>
      <div class="steps">
        <article class="step-card">
          <h3>Apple Calendar / iCloud</h3>
          <ol>
            <li>On a Mac, open Calendar and choose <strong>File → New Calendar Subscription</strong>.</li>
            <li>Paste the calendar address above and select <strong>Subscribe</strong>.</li>
            <li>Choose your refresh settings. To see it on your other Apple devices, make sure Calendar is enabled for iCloud.</li>
          </ol>
          <p class="note">On iPhone or iPad: go to Settings → Apps → Calendar → Calendar Accounts → Add Account → Other → Add Subscribed Calendar, then paste the address.</p>
        </article>
        <article class="step-card">
          <h3>Google Calendar</h3>
          <ol>
            <li>Open <a class="club-link" href="https://calendar.google.com/">Google Calendar</a> in a web browser.</li>
            <li>Next to <strong>Other calendars</strong>, select <strong>＋</strong>, then <strong>From URL</strong>.</li>
            <li>Paste the calendar address and choose <strong>Add calendar</strong>.</li>
          </ol>
          <p class="note">Google Calendar subscriptions are added on the web. The calendar will then sync to devices using that Google account.</p>
        </article>
      </div>
    </section>

    <p class="note">The event feed is refreshed automatically every six hours. Calendar providers control how often they check subscribed calendars, so updates may not appear immediately.</p>
    <p><a class="club-link" href="https://cornellclubdc.org/">Visit the Cornell Club of Washington website</a> for event details and club information.</p>

    <footer>Independently developed by Mervin Cuadera. Not an official Cornell University website.</footer>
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
