#!/usr/bin/env python3
"""Indian FM Insights - daily site freshness updater.

Rewrites the daily-changing parts of the static site from ONE JSON payload, so a
scheduled job can refresh the market brief, the numbers and the sitemap dates
without touching the rest of the pages.

Design: every updatable region is delimited by HTML comment markers
(<!--IFM:NAME:START--> ... <!--IFM:NAME:END-->). The script only ever replaces
the text BETWEEN a marker pair, so a malformed payload can never corrupt a page
- if a marker pair is missing, that region is left exactly as it was and the
script reports it.

Usage:
    python site_update.py --init  <site_dir>            # one-time: add markers
    python site_update.py --payload <payload.json> <site_dir>
"""
import argparse, json, os, re, sys

M = "<!--IFM:%s:START-->", "<!--IFM:%s:END-->"


def _region(html, name):
    s, e = M[0] % name, M[1] % name
    i, j = html.find(s), html.find(e)
    if i == -1 or j == -1 or j < i:
        return None
    return i + len(s), j


def replace_region(html, name, new, report):
    r = _region(html, name)
    if r is None:
        report.append("SKIP %s (marker missing)" % name)
        return html
    a, b = r
    report.append("OK   %s" % name)
    return html[:a] + new + html[b:]


def _esc(t):
    return (t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


RICH_TAGS = (("&lt;b&gt;", "<b>"), ("&lt;/b&gt;", "</b>"),
             ("&lt;em&gt;", "<em>"), ("&lt;/em&gt;", "</em>"),
             ("&amp;middot;", "&middot;"), ("&amp;mdash;", "&mdash;"))


def _rich(t):
    """Escape a brief field, then re-permit the four inline tags the page uses.

    Found 18 Nov 2026: the 17 Nov keyfact shipped on markets.html with a literal
    '&mdash;' and a literal '<b>This page is education, not advice:</b>' visible
    to the reader, because the field was escaped once and never un-escaped. Only
    <b>/<em> are re-permitted - no attribute, no script, no href.
    """
    s = _esc(t)
    for a, b in RICH_TAGS:
        s = s.replace(a, b)
    return s


def _inr(n):
    """Indian digit grouping: 150068 -> 1,50,068."""
    neg = n < 0
    s = "%d" % round(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:]); head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    return ("-" if neg else "") + "\u20b9" + s


def _num(q, key, money=False):
    q = (q or {}).get(key) or {}
    v = q.get("value")
    if v is None:
        return "\u2014"
    if money:
        return _inr(v)
    return ("{:,.%df}" % q.get("dp", 2)).format(v)


def _pct(q, key):
    q = (q or {}).get(key) or {}
    pct = q.get("pct")
    if pct is None:
        return "\u2014", "flat"
    d = "up" if pct > 0 else ("down" if pct < 0 else "flat")
    arrow = "\u25b2 " if pct > 0 else ("\u25bc " if pct < 0 else "")
    return "%s%.2f%%" % (arrow, abs(pct)), d


def _delta(q, key, money=False):
    q = (q or {}).get(key) or {}
    ch = q.get("change")
    if ch is None:
        return "\u2014", "flat"
    d = "up" if ch > 0 else ("down" if ch < 0 else "flat")
    if money:
        return ("+" if ch >= 0 else "-") + _inr(abs(ch)), d
    return ("+" if ch >= 0 else "-") + ("{:,.%df}" % q.get("dp", 2)).format(abs(ch)), d


def render_snapshot(p):
    d = {"as_of": p.get("as_of", ""), "label": "Verified close",
         "note": p.get("note") or
                 ("Refreshed automatically each trading evening by Indian FM "
                  "Insights' own research pipeline, with every figure checked "
                  "against two independent sources.")}
    if p.get("session"):
        d["session"] = p["session"]
    if p.get("updated"):
        d["updated"] = p["updated"]
    d["quotes"] = p.get("quotes") or {}
    d["sources"] = p.get("sources", [])
    return json.dumps(d, indent=2)


def render_index_lead(p):
    b = p.get("brief") or {}
    q = p.get("quotes") or {}
    npct, ndir = _pct(q, "nifty")
    spct, sdir = _pct(q, "sensex")
    fx = _num(q, "usdinr") if (q.get("usdinr") or {}).get("value") is not None else "not published today"
    return (
        '<span class="ifm-tag">Market brief \u00b7 %s</span>\n'
        '      <h1>%s</h1>\n'
        '      <p class="dek">%s</p>\n'
        '      <div class="ifm-lead-meta">\n'
        '        <span>Nifty 50 <b style="color:var(--text)">%s</b> <span class="ifm-%s">%s</span></span>\n'
        '        <span>Sensex <b style="color:var(--text)">%s</b> <span class="ifm-%s">%s</span></span>\n'
        '        <span>Rupee <b style="color:var(--text)">%s</b></span>\n'
        '      </div>\n'
        '      <p style="margin:18px 0 0"><a class="btn primary" href="markets.html">'
        'Read the full market brief <span class="arr">\u2192</span></a></p>'
        % (_esc(p.get("date_short")), _esc(b.get("headline")), _esc(b.get("dek")),
           _num(q, "nifty"), ndir, npct, _num(q, "sensex"), sdir, spct, fx)
    )


def _fx_cell(q):
    """A withheld quote must read as withheld.

    3 Dec 2026: the rupee failed the two-source rule (PTI's provisional close
    92.97 was not matched by an independent reading of the same session), so it
    was dropped from the payload. A bare em dash would read as a missing tick or
    a zero; the page says what happened instead.
    """
    if (q.get("usdinr") or {}).get("value") is not None:
        return _num(q, "usdinr"), _delta(q, "usdinr")
    return "not published", ("\u2014", "flat")


def render_index_glance(p):
    q = p.get("quotes") or {}
    fx_lvl, fx_ch = _fx_cell(q)
    rows = [
        ("Nifty 50", _num(q, "nifty"), _pct(q, "nifty")),
        ("Sensex", _num(q, "sensex"), _pct(q, "sensex")),
        ("USD / INR", fx_lvl, fx_ch),
        ("Gold 24K (10 g)", _num(q, "gold", money=True), _delta(q, "gold", money=True)),
        ("Silver (1 kg)", _num(q, "silver", money=True), _delta(q, "silver", money=True)),
    ]
    body = "".join(
        '          <tr><td class="nm">%s</td><td class="n">%s</td>'
        '<td class="n ifm-%s">%s</td></tr>\n' % (n, lvl, ch[1], ch[0])
        for n, lvl, ch in rows)
    return (
        '<table class="ifm-table">\n'
        '        <thead><tr><th>Market</th><th style="text-align:right">Level</th>'
        '<th style="text-align:right">Change</th></tr></thead>\n'
        '        <tbody>\n%s        </tbody>\n      </table>\n'
        '      <p style="font-size:11.5px;color:var(--faint);margin:10px 0 0">'
        'Close of %s. Live values refresh at the top of this page when your browser can '
        'reach a market data source; otherwise the last verified close is shown.</p>'
        % (body, _esc(p.get("date_short")))
    )


def render_markets_brief(p):
    b = p.get("brief") or {}
    return (
        '<span class="ifm-kicker">Daily market brief \u00b7 %s</span>\n'
        '      <h1 style="font-family:var(--display);font-size:30px;line-height:1.22;'
        'margin:10px 0 14px;color:var(--text)">%s</h1>\n'
        '      <p style="font-size:16.5px;line-height:1.75;color:var(--text-soft)">\n'
        '        %s\n      </p>\n'
        '      <p style="font-size:16.5px;line-height:1.75;color:var(--text-soft)">\n'
        '        %s\n      </p>\n\n'
        '      <div class="keyfact" style="margin:20px 0">\n'
        '        <b>Why this matters to you:</b> %s\n      </div>'
        % (_esc(p.get("date_long")), _rich(b.get("headline")), _rich(b.get("para1")),
           _rich(b.get("para2")), _rich(b.get("keyfact")))
    )


def render_markets_moved(p):
    rows = ""
    for r in p.get("moved", []):
        rows += ('          <tr><td class="nm">%s</td><td class="n">%s</td>'
                 '<td class="n ifm-%s">%s</td></tr>\n'
                 % (_esc(r.get("name")), _esc(r.get("close")), r.get("dir", "flat"),
                    _esc(r.get("change"))))
    return (
        '<table class="ifm-table">\n'
        '        <thead><tr><th>Index</th><th style="text-align:right">Close</th>'
        '<th style="text-align:right">Change</th></tr></thead>\n'
        '        <tbody>\n%s        </tbody>\n      </table>\n'
        '      <p style="font-size:11.5px;color:var(--faint);margin:8px 0 0">'
        'Closing levels for %s, sourced from the day\'s market reports.</p>'
        % (rows, _esc(p.get("date_short")))
    )


def render_markets_bullion(p):
    rows = ""
    for r in p.get("bullion", []):
        rows += ('          <tr><td class="nm">%s</td><td class="n">%s</td>'
                 '<td class="n ifm-%s">%s</td></tr>\n'
                 % (_esc(r.get("name")), _esc(r.get("level")), r.get("dir", "flat"),
                    _rich(r.get("note"))))
    return ('<table class="ifm-table">\n'
            '        <thead><tr><th>Market</th><th style="text-align:right">Level</th>'
            '<th style="text-align:right">Note</th></tr></thead>\n'
            '        <tbody>\n%s        </tbody>\n      </table>' % rows)


CARD_META = [
    ("nifty", "Nifty 50", False),
    ("sensex", "Sensex", False),
    ("usdinr", "USD / INR", False),
    ("gold", "Gold 24K /10g", True),
    ("silver", "Silver /kg", True),
]


def render_cards(p):
    """Index cards band: one card per quote, driven by the same payload."""
    q = p.get("quotes") or {}
    out = ['<div class="ifm-idxband" role="list">']
    for key, label, money in CARD_META:
        lvl = _num(q, key, money=money)
        pct, d = _pct(q, key)
        delta, _ = _delta(q, key, money=money)
        if (q.get(key) or {}).get("value") is None:
            lvl, pct, delta, d = "not published", "", "\u2014", "flat"
        out.append(
            '<div class="ifm-idx %s" data-id="%s" role="listitem">'
            '<div class="hd"><span class="nm">%s</span>'
            '<button class="pin" type="button" aria-label="Pin %s" aria-pressed="false">\u2606</button></div>'
            '<div class="val">%s</div>'
            '<div class="ft"><span class="pill">%s</span><span class="abs">%s</span></div>'
            '</div>'
            % (d, key, _esc(label), _esc(label), lvl, pct,
               "" if delta == "\u2014" else delta)
        )
    out.append("</div>")
    return "".join(out)


def render_markets_head(p):
    """The markets page's own <h2> heading.

    Found 18 Nov 2026: this heading sat outside every marker, so it kept the
    previous session's date after the numbers under it moved - the same defect
    as D1 on 12 Nov, in the one place the checker could not see it until the
    checker learned to look at body copy. It is rendered now.
    """
    return '<h2>Markets &mdash; %s close</h2>' % _esc(p.get("date_head") or p.get("date_short", ""))


def _pct_txt(q, key):
    """'-2.17%' / '+0.61%' - a signed percentage for the news table, where the
    arrow glyph the cards use would read as decoration rather than direction."""
    pct = ((q or {}).get(key) or {}).get("pct")
    if pct is None:
        return "\u2014"
    return "%+.2f%%" % pct


def render_news_snapshot(p):
    """The Market News page's own snapshot block.

    Found 18 Nov 2026: news.html carried a hand-written snapshot table and note
    that nothing refreshed, so the page kept 17 November's levels and the words
    'close 17 Nov 2026' while the rest of the site moved on. It is now rendered
    from the same payload as every other figure on the site.
    """
    q = p.get("quotes") or {}
    stub = p.get("date_stub") or p.get("date_short", "")
    rows = [
        ("Sensex (BSE 30)", _num(q, "sensex"),
         _delta(q, "sensex")[0] + " pts (" + _pct_txt(q, "sensex") + ") &middot; close " + stub,
         _pct(q, "sensex")[1]),
        ("Nifty 50 (NSE)", _num(q, "nifty"),
         _delta(q, "nifty")[0] + " pts (" + _pct_txt(q, "nifty") + ") &middot; close " + stub,
         _pct(q, "nifty")[1]),
        ("Gold 24K (10g)", _num(q, "gold", money=True),
         _delta(q, "gold", money=True)[0] + " (" + _pct_txt(q, "gold") + ") &middot; IBJA " + stub + " AM benchmark",
         _pct(q, "gold")[1]),
        ("Silver (1kg)", _num(q, "silver", money=True),
         _delta(q, "silver", money=True)[0] + " (" + _pct_txt(q, "silver") + ") &middot; IBJA " + stub + " AM benchmark",
         _pct(q, "silver")[1]),
    ]
    if (q.get("usdinr") or {}).get("value") is not None:
        rows.insert(2, ("USD / INR", "&#8377;" + _num(q, "usdinr"),
                        _delta(q, "usdinr")[0] + " (" + _pct_txt(q, "usdinr") + ") &middot; " + stub
                        + " close (" + _esc(p.get("fx_src") or "PTI, Reuters") + ")",
                        "up" if (_delta(q, "usdinr")[0] or "+").startswith("-") else "down"))
    body = "".join(
        '<tr><td>%s</td><td class="num">%s</td><td class="num %s">%s</td></tr>' % (n, lvl, d, ch)
        for n, lvl, ch, d in rows)
    s_ch, n_ch = (q.get("sensex") or {}).get("change"), (q.get("nifty") or {}).get("change")
    fx_note = ("" if (q.get("usdinr") or {}).get("value") is not None else
               "The rupee is not published today: two independent readings of the session did not "
               "agree, so the figure is withheld rather than estimated. ")
    note = ("The Sensex %s %s points to %s and the Nifty 50 %s %s points to %s on %s. "
            "%s"
            "IBJA's 12:00 IST benchmark put 24K gold at %s "
            "per 10 g and 999 silver at %s per kg. Every figure is checked against two independent "
            "sources dated the same day; the page was refreshed at 16:30 IST. This page is "
            "education, not advice."
            % ("fell" if (s_ch or 0) < 0 else "rose", _num(q, "sensex", money=False).replace("\u20b9", "") and
               ("{:,.2f}".format(abs(s_ch or 0))), _num(q, "sensex"),
               "lost" if (n_ch or 0) < 0 else "gained", "{:,.2f}".format(abs(n_ch or 0)),
               _num(q, "nifty"), stub, fx_note,
               _num(q, "gold", money=True), _num(q, "silver", money=True)))
    return ('<h2 style="margin:0 0 10px">Market snapshot &mdash; %s close</h2>\n'
            '  <div class="tbl"><table class="data"><thead><tr><th scope="col">Market</th>'
            '<th scope="col" class="num">Level</th><th scope="col" class="num">Day change</th>'
            '</tr></thead> <tbody>%s</tbody></table></div>\n'
            '    <p class="tbl-note">%s</p>'
            % (_esc(stub), body, note))


def render_snapshot_card(p):
    """Sidebar 'Today at a glance' card, kept in step with the close."""
    q = p.get("quotes") or {}
    fx_lvl, fx_ch = _fx_cell(q)
    rows = [
        ("Nifty 50", _num(q, "nifty"), _pct(q, "nifty")),
        ("Sensex", _num(q, "sensex"), _pct(q, "sensex")),
        ("USD / INR", fx_lvl, fx_ch),
        ("Gold 24K /10g", _num(q, "gold", money=True), _delta(q, "gold", money=True)),
        ("Silver /kg", _num(q, "silver", money=True), _delta(q, "silver", money=True)),
    ]
    body = "".join(
        '            <tr><td class="nm">%s</td><td class="n">%s</td>'
        '<td class="n ifm-%s">%s</td></tr>\n'
        % (n, lvl, ch[1], ch[0]) for n, lvl, ch in rows)
    return (
        '<table class="ifm-table" style="margin-top:12px">\n'
        '          <tbody>\n%s          </tbody>\n        </table>\n'
        '        <p style="font-size:11.5px;color:var(--faint);margin:10px 0 0">'
        'Verified close, %s. End-of-day values, not live \u2014 refreshed every trading evening and checked against two independent sources.</p>' % (body, _esc(_stamp(p)))
    )




def _stamp(p):
    """'22 Oct 2026, 15:30 IST' from the payload's date + as_of time."""
    t = p.get("as_of") or ""
    hhmm = t[11:16] if len(t) >= 16 else ""
    return _esc(p.get("date_short")) + ((", " + hhmm + " IST") if hhmm else "")


def render_keypoints(p):
    """A short, scannable summary of the day's move, above the brief body."""
    q = p.get("quotes") or {}
    rows = []
    for key, label in (("nifty", "Nifty 50"), ("sensex", "Sensex")):
        if (q.get(key) or {}).get("value") is None:
            continue
        rows.append("%s closed at <b>%s</b> (%s points, %s)"
                    % (label, _num(q, key), _delta(q, key)[0], _pct(q, key)[0]))
    if (q.get("usdinr") or {}).get("value") is not None:
        rows.append("Rupee at <b>%s</b> per US dollar (%s)"
                    % (_num(q, "usdinr"), _delta(q, "usdinr")[0]))
    bits = []
    if (q.get("gold") or {}).get("value") is not None:
        bits.append("24K gold <b>%s</b> per 10 g (%s)"
                    % (_num(q, "gold", money=True), _delta(q, "gold", money=True)[0]))
    if (q.get("silver") or {}).get("value") is not None:
        bits.append("999 silver <b>%s</b> per kg (%s)"
                    % (_num(q, "silver", money=True), _delta(q, "silver", money=True)[0]))
    if bits:
        rows.append("Bullion: " + "; ".join(bits))
    if not rows:
        return ""
    return '<ul class="ifm-kp">' + "".join("<li>%s</li>" % r for r in rows) + "</ul>"


def render_sources(p):
    """Visible sourcing + method disclosure (a Reuters/MarketWatch-style trust signal)."""
    srcs = p.get("sources") or []
    items = "".join("<li>%s</li>" % _esc(s) for s in srcs)
    return (
        '<details class="ifm-sources">'
        '<summary>Sources &amp; method</summary>'
        '<p class="ifm-src-stamp">As of <b>%s</b> \u2014 the end-of-day close, not a live '
        'quote. Every figure is checked against two independent sources dated the same day; '
        'if two sources disagree, the figure is dropped rather than estimated.</p>'
        '<ul>%s</ul>'
        '</details>' % (_stamp(p), items)
    )


def write_market_json(site, p, report):
    """Keep data/market.json in step with the close (app.js reads it as a fallback)."""
    d = os.path.join(site, "data")
    if not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "market.json"), "w", encoding="utf-8") as fh:
        fh.write(render_snapshot(p) + "\n")
    report.append("OK   data/market.json -> %s" % p.get("as_of", ""))


def update_file(path, name, new, report):
    with open(path, encoding="utf-8") as fh:
        html = fh.read()
    out = replace_region(html, name, new, report)
    if out != html:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(out)


def update_snapshots(site, p, report):
    """Refresh the baked-in snapshot on the market pages (committed each evening).
    Other pages stay current through data/market.json, written below."""
    snap = render_snapshot(p)
    # The three market pages carry the snapshot that the pipeline commits each
    # evening; every OTHER page picks up the same close at runtime from
    # data/market.json (written below), so a lesson or calculator page can never
    # show a stale ticker without needing to be recommitted every night.
    pages = []
    for root, _dirs, files in os.walk(site):
        for f in files:
            if f.endswith(".html"):
                pages.append(os.path.relpath(os.path.join(root, f), site))
    for page in sorted(pages):
        path = os.path.join(site, page)
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as fh:
            html = fh.read()
        new, n = re.subn(r'(<script type="application/json" id="ifm-snapshot">)(.*?)(</script>)',
                         lambda m: m.group(1) + "\n" + snap + "\n" + m.group(3),
                         html, count=1, flags=re.S)
        if n and new != html:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(new)
            report.append("OK   snapshot %s" % page)


def update_sitemap(site, p, report):
    path = os.path.join(site, "sitemap.xml")
    if not os.path.exists(path):
        return
    iso = (p.get("as_of") or "")[:10] or p.get("date_iso", "")
    if not iso:
        report.append("SKIP sitemap (no date)")
        return
    with open(path, encoding="utf-8") as fh:
        xml = fh.read()
    # Scope: only the three pages this run actually rewrites. A blanket
    # <lastmod> replace once restamped 42 untouched article and calculator
    # pages with today's date (defect D3, 17 Nov 2026); it must not come back.
    new = xml
    for page in ("index.html", "markets.html", "news.html"):
        pat = r"(<loc>https://indianfminsights\.site/%s</loc>\s*<lastmod>)[^<]*(</lastmod>)" % re.escape(page)
        new = re.sub(pat, lambda m: m.group(1) + iso + m.group(2), new)
    if new != xml:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(new)
        report.append("OK   sitemap lastmod -> %s" % iso)


def _feed_entry(xml, p, now):
    """Rewrite the FIRST (market-brief) entry, not just its timestamp: an entry
    whose date moves while its numbers do not is a stale summary with a fresh
    stamp. Other entries keep their own dates."""
    q = p.get("quotes") or {}
    if (q.get("nifty") or {}).get("value") is None:
        return xml
    d = p.get("date_long", "").replace(" close", "")
    if p.get("feed_summary"):
        summary = p["feed_summary"]
    else:
        summary = ("Indian market brief in plain English: on %s the Nifty 50 closed at %s (%s, %s) and the "
               "Sensex at %s (%s, %s), with the rupee at %s per dollar. IBJA's 12:00 IST benchmark put "
               "24K gold at %s per 10 g (%s) and 999 silver at %s per kg (%s). The next session is %s."
               % (d, _num(q, "nifty"), _delta(q, "nifty")[0], _pct(q, "nifty")[0],
                  _num(q, "sensex"), _delta(q, "sensex")[0], _pct(q, "sensex")[0],
                  _num(q, "usdinr"), _num(q, "gold", money=True), _delta(q, "gold", money=True)[0],
                  _num(q, "silver", money=True), _delta(q, "silver", money=True)[0],
                  _esc(p.get("next_session", ""))))
    m = re.search(r"<entry>\s*<title>Market brief.*?</entry>", xml, re.S)
    if not m:
        return xml
    entry = ("<entry>\n    <title>Market brief \u2014 %s close</title>\n"
             "    <link href=\"https://indianfminsights.site/markets.html\"/>\n"
             "    <id>https://indianfminsights.site/markets.html</id>\n"
             "    <updated>%s</updated>\n    <summary>%s</summary>\n  </entry>"
             % (_esc(p.get("date_short", "")), now, summary))
    return xml[:m.start()] + entry + xml[m.end():]


def update_feed(site, p, report):
    path = os.path.join(site, "feed.xml")
    if not os.path.exists(path):
        return
    iso = (p.get("as_of") or "")[:10]
    if not iso:
        return
    now = iso + "T16:30:00+05:30"
    with open(path, encoding="utf-8") as fh:
        xml = fh.read()
    # Scope: the feed-level <updated> only (the first one), and then the first
    # entry's title, timestamp and summary. A blanket replace gave every entry
    # the same fresh stamp while its summary stayed stale (defect D3).
    new = re.sub(r"<updated>[^<]*</updated>", "<updated>%s</updated>" % now, xml, count=1)
    new = _feed_entry(new, p, now)
    if new != xml:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(new)
        report.append("OK   feed updated -> %s" % now)


def init_markers(site):
    """One-time: wrap the known regions with marker comments (idempotent)."""
    specs = {
        "index.html": [
            ("CARDS", r'(<div class="ifm-sec-head"[^>]*><h2>Markets today</h2></div>\s*)(<div class="ifm-idxband".*?</div>)'),
            ("LEAD", r'(<article class="ifm-lead">)(.*?)(</article>)'),
            ("GLANCE", r'(<div class="ifm-sec-head" style="margin-top:0"><h2>At a glance</h2>'
                       r'<a class="more" href="markets.html">Full data \u2192</a></div>\s*)'
                       r'(<table class="ifm-table">.*?</table>\s*<p style="font-size:11.5px;'
                       r'color:var\(--faint\);margin:10px 0 0">.*?</p>)'),
        ],
        "markets.html": [
            ("BRIEF", r'(<span class="ifm-kicker">Daily market brief \u00b7 .*?</span>.*?)'
                      r'(?=<div class="ifm-sec-head"><h2>What moved today</h2></div>)'),
            ("MOVED", r'(<div class="ifm-sec-head"><h2>What moved today</h2></div>\s*)'
                      r'(<table class="ifm-table">.*?</table>)'),
            ("BULLION", r'(<div class="ifm-sec-head" style="margin-top:30px"><h2>'
                        r'Currency &amp; bullion</h2></div>\s*)(<table class="ifm-table">.*?</table>)'),
            ("CARDS", r'(<div class="ifm-sec-head"[^>]*><h2>Markets today</h2></div>\s*)(<div class="ifm-idxband".*?</div>)'),
            ("SNAPSHOT", r'(<table class="ifm-table" style="margin-top:12px">.*?</table>\s*<p style="font-size:11.5px;[^"]*">.*?</p>)'),
        ],
    }
    for page, regions in specs.items():
        path = os.path.join(site, page)
        if not os.path.exists(path):
            print("init: missing", page); continue
        with open(path, encoding="utf-8") as fh:
            html = fh.read()
        for name, pat in regions:
            if (M[0] % name) in html:
                print("init: %s/%s already marked" % (page, name)); continue
            def wrap(m, name=name):
                return (M[0] % name) + "\n" + m.group(0) + "\n" + (M[1] % name)
            html, n = re.subn(pat, wrap, html, count=1, flags=re.S)
            print("init: %s/%s %s" % (page, name, "marked" if n else "NOT FOUND"))
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(html)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--init", action="store_true")
    ap.add_argument("--payload")
    ap.add_argument("site_dir")
    a = ap.parse_args()
    if a.init:
        init_markers(a.site_dir); return 0
    if not a.payload:
        print("need --payload or --init"); return 2
    with open(a.payload, encoding="utf-8") as fh:
        p = json.load(fh)
    rep = []
    update_snapshots(a.site_dir, p, rep)
    update_file(os.path.join(a.site_dir, "index.html"), "LEAD", render_index_lead(p), rep)
    update_file(os.path.join(a.site_dir, "index.html"), "GLANCE", render_index_glance(p), rep)
    update_file(os.path.join(a.site_dir, "markets.html"), "HEAD", render_markets_head(p), rep)
    update_file(os.path.join(a.site_dir, "markets.html"), "BRIEF", render_markets_brief(p), rep)
    update_file(os.path.join(a.site_dir, "markets.html"), "MOVED", render_markets_moved(p), rep)
    update_file(os.path.join(a.site_dir, "markets.html"), "BULLION", render_markets_bullion(p), rep)
    update_file(os.path.join(a.site_dir, "index.html"), "CARDS", render_cards(p), rep)
    update_file(os.path.join(a.site_dir, "markets.html"), "CARDS", render_cards(p), rep)
    update_file(os.path.join(a.site_dir, "markets.html"), "SNAPSHOT", render_snapshot_card(p), rep)
    update_file(os.path.join(a.site_dir, "markets.html"), "KEYPOINTS", render_keypoints(p), rep)
    update_file(os.path.join(a.site_dir, "markets.html"), "SOURCES", render_sources(p), rep)
    update_file(os.path.join(a.site_dir, "news.html"), "NEWSNAP", render_news_snapshot(p), rep)
    write_market_json(a.site_dir, p, rep)
    update_sitemap(a.site_dir, p, rep)
    update_feed(a.site_dir, p, rep)
    print("\n".join(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
