"""Identify an uploaded paper PDF from authoritative registries (OpenAlex, Crossref, Elsevier, Clarivate).

Precision first: a record is only reported as "verified" when its registered
title is printed on the PDF's first pages. Everything else is unverified/unknown (None).
"""
import json
import os
import re
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

DOI_RE = re.compile(r'10\.\d{4,9}/[^\s"<>]+', re.I)
OPENALEX = "https://api.openalex.org/"
CROSSREF = "https://api.crossref.org/"
WOS_STARTER = "https://api.clarivate.com/apis/wos-starter/v1/"
WOS_JOURNALS = "https://api.clarivate.com/apis/wos-journals/v1/"


def _get_json(url, headers=None):
    """GET url -> (http status, parsed JSON or None). Status None means the request failed."""
    request = urllib.request.Request(url, headers={"User-Agent": "paper-verifier", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (OSError, ValueError):
        return None, None


def _api(base, path, **params):
    """OpenAlex / Crossref GET; both accept the same polite-pool `mailto`."""
    if os.getenv("OPENALEX_EMAIL"):
        params["mailto"] = os.getenv("OPENALEX_EMAIL")
    return _get_json(base + path + ("?" + urllib.parse.urlencode(params) if params else ""))


def _dig(data, *keys):
    """data[k1][k2]... or None when any step is missing or the wrong type."""
    for key in keys:
        try:
            data = data[key]
        except (KeyError, IndexError, TypeError):
            return None
    return data


def _num(value, kind=float):
    try:
        return kind(value)
    except (TypeError, ValueError):
        return None


def _metric(value, year):
    value, year = _num(value), _num(year, int)
    return {"value": value, "year": year} if value is not None and year else None


def _find_dois(text):
    dois = []
    for match in DOI_RE.findall(text or ""):
        doi = match.rstrip(".,;:")
        # Drop a closing bracket only when unbalanced: 10.1016/S0140-6736(20)30183-5 keeps its parens.
        while doi[-1] in ")]" and doi.count(")") + doi.count("]") > doi.count("(") + doi.count("["):
            doi = doi[:-1].rstrip(".,;:")
        if doi.lower() not in [d.lower() for d in dois]:
            dois.append(doi)
    return dois


def _norm(text):
    text = re.sub("[´¨`ˆ˜ˇ˘]", "", re.sub(r"<[^>]+>", " ", text or ""))  # PDFs print "Go´mez"
    text = unicodedata.normalize("NFKD", text).lower()
    text = "".join(c for c in text if not unicodedata.combining(c))  # Kühl -> kuhl
    # Letters and digits split apart: affiliation superscripts glue onto names in PDF text ("Carpenter7").
    return " ".join(re.findall(r"[a-z]+|[0-9]+", text))


def _title_on_page(title, page):
    """Exact title match on the first pages; the space-free comparison tolerates line-break hyphenation."""
    title, page = _norm(title), _norm(page)
    return len(title) >= 10 and (title in page or title.replace(" ", "") in page.replace(" ", ""))


def _strong_match(work, page):
    """Title search only: a 4+ word title on the first pages AND an author's surname there (generic short titles appear in body text)."""
    surnames = [_norm((a.get("author") or {}).get("display_name")).split()[-1:] for a in work.get("authorships") or []]
    return (
        len(_norm(work.get("title")).split()) >= 4
        and _title_on_page(work.get("title"), page)
        and any(s and f" {s[0]} " in f" {_norm(page)} " for s in surnames)
    )


def _venue_in_head(work, head):
    """Venue name (parentheses dropped: "arXiv (Cornell University)" -> "arxiv") or an ISSN printed on the first pages."""
    source = _dig(work, "primary_location", "source") or {}
    name = _norm(re.sub(r"\(.*?\)", "", source.get("display_name") or ""))
    return (len(name) >= 4 and f" {name} " in f" {_norm(head)} ") or any(i and i in head for i in source.get("issn") or [])


def _title_queries(pdf):
    meta_title = pdf.get("meta_title") or ""
    queries = [meta_title] if len(meta_title.split()) >= 4 else []
    for line in (pdf.get("head") or "").splitlines():
        line = line.strip()
        if len(line.split()) >= 4 and not re.search(r"@|https?:|doi|©|copyright", line, re.I):
            queries.append(line)
    return queries[:3]


def _from_crossref(item):
    """Crossref work -> the OpenAlex shape _result reads. No `ids` key, no DOAJ flag: both stay unknown."""
    issns, venue = item.get("ISSN") or [], _dig(item, "container-title", 0)
    return {
        "id": "crossref:" + str(item.get("DOI")),
        "_registry": "Crossref",
        "title": _dig(item, "title", 0),
        "doi": item.get("DOI"),
        "publication_year": _num(_dig(item, "issued", "date-parts", 0, 0), int),
        "type": item.get("type"),
        "authorships": [
            {
                "author": {"display_name": " ".join(filter(None, [a.get("given"), a.get("family")])) or a.get("name"), "orcid": a.get("ORCID")},
                "institutions": [{"display_name": f.get("name")} for f in a.get("affiliation") or []],
            }
            for a in item.get("author") or []
        ],
        "primary_location": {"source": {"display_name": venue, "issn": issns, "host_organization_name": item.get("publisher")}} if venue or issns else None,
    }


def _candidates(registry, query):
    if registry == "OpenAlex":
        status, data = _api(OPENALEX, "works", search=query, **{"per-page": 5})
        return status, _dig(data, "results") or []
    status, data = _api(CROSSREF, "works", **{"query.bibliographic": query, "rows": 5})
    return status, [_from_crossref(i) for i in _dig(data, "message", "items") or []]


def _venue_stats(issns):
    """OpenAlex 2-year mean citedness (the impact-factor formula on OpenAlex citations) and h-index."""
    for issn in issns:
        status, data = _api(OPENALEX, "sources/issn:" + urllib.parse.quote(issn))
        if status == 200 and data:
            return _num(_dig(data, "summary_stats", "2yr_mean_citedness")), _num(_dig(data, "summary_stats", "h_index"), int)
    return None, None


def _scopus(issns, year):
    """One Scopus Serial Title lookup -> (indexed, citescore, sjr). Field names as in pybliometrics' SerialTitle."""
    key = os.getenv("SCOPUS_API_KEY")
    statuses = []
    for issn in issns if key else []:
        status, data = _get_json(
            f"https://api.elsevier.com/content/serial/title/issn/{urllib.parse.quote(issn)}?view=ENHANCED",
            {"Accept": "application/json", "X-ELS-APIKey": key},
        )
        statuses.append(status)
        if status != 200:
            continue
        entry = _dig(data, "serial-metadata-response", "entry", 0) or {}
        citescore = _metric(_dig(entry, "citeScoreYearInfoList", "citeScoreCurrentMetric"), _dig(entry, "citeScoreYearInfoList", "citeScoreCurrentMetricYear"))
        sjr_items = _dig(entry, "SJRList", "SJR") or []
        sjr_items = [sjr_items] if isinstance(sjr_items, dict) else sjr_items  # one-item lists arrive as a bare object
        sjrs = [m for m in (_metric(_dig(r, "$"), _dig(r, "@year")) for r in sjr_items) if m]
        start, end = _num(entry.get("coverageStartYear"), int), _num(entry.get("coverageEndYear"), int)
        outside = bool(year) and ((start and year < start) or (end and year > end))
        return not outside, citescore, max(sjrs, key=lambda m: m["year"], default=None)
    return (False if statuses and all(s == 404 for s in statuses) else None), None, None


def _wos(doi):
    """Web of Science Core Collection via the WoS Starter API: total hits for the DOI."""
    key = os.getenv("WOS_STARTER_API_KEY")
    if not key or not doi:
        return None
    query = urllib.parse.urlencode({"q": f'DO="{doi}"', "db": "WOS", "limit": 1})
    status, data = _get_json(WOS_STARTER + "documents?" + query, {"X-ApiKey": key})
    # ponytail: only a 200 with metadata.total counts; a 404 may mean "no record" or a bad URL, so it stays unknown.
    total = _num(_dig(data, "metadata", "total"), int) if status == 200 else None
    return None if total is None else total > 0


def _jif(issns):
    """Latest official Journal Impact Factor via the WoS Journals API (models: clarivate/wosjournals-python-client)."""
    key = os.getenv("WOS_JOURNALS_API_KEY")
    for issn in issns if key else []:
        headers = {"X-ApiKey": key}
        _, found = _get_json(WOS_JOURNALS + "journals?" + urllib.parse.urlencode({"q": issn, "limit": 1}), headers)
        journal_id = _dig(found, "hits", 0, "id")  # ponytail: top hit only; a miss on it is "unknown", not a deeper search
        if not journal_id:
            continue
        path = WOS_JOURNALS + "journals/" + urllib.parse.quote(str(journal_id))
        _, record = _get_json(path, headers)
        # `q` is free text: keep the hit only if the journal record carries this very ISSN.
        if issn.upper() not in [str(_dig(record, k)).upper() for k in ("issn", "eIssn")]:
            continue
        years = [y for y in (_num(_dig(r, "year"), int) for r in _dig(record, "journalCitationReports") or []) if y]
        if not years:
            return None
        _, report = _get_json(f"{path}/reports/year/{max(years)}", headers)
        return _metric(_dig(report, "metrics", "impactMetrics", "jif"), max(years))
    return None


def _result(status, reason, work=None, title=None):
    work = work or {}
    source = _dig(work, "primary_location", "source")
    doi = (work.get("doi") or "").replace("https://doi.org/", "") or None
    venue = None
    if source:
        venue = {
            "name": source.get("display_name"),
            "issn": source.get("issn") or [],
            "publisher": source.get("host_organization_name"),
            "type": source.get("type"),
        }
    ieee = None
    if (doi or "").startswith("10.1109/") or "IEEE" in ((venue or {}).get("publisher") or ""):
        ieee = True
    elif venue:
        ieee = False
    issns, year = (venue or {}).get("issn") or [], work.get("publication_year")
    scopus, citescore, sjr = _scopus(issns, year)
    # Journal metrics mean nothing for a preprint repository (arXiv's "impact" is just volume), so none are shown.
    two_year, h_index = _venue_stats(issns) if (venue or {}).get("type") != "repository" else (None, None)
    return {
        "status": status,
        "reason": reason,
        "source": work.get("_registry", "OpenAlex") if work else None,
        "title": work.get("title") or title,
        "doi": doi,
        "year": year,
        "type": work.get("type"),
        "authors": [
            {
                "name": (a.get("author") or {}).get("display_name"),
                "orcid": (a.get("author") or {}).get("orcid"),
                "affiliations": [i.get("display_name") for i in a.get("institutions") or [] if i.get("display_name")],
            }
            for a in work.get("authorships") or []
        ],
        "venue": venue,
        "indexing": {
            "Scopus": scopus,
            "Web of Science": _wos(doi),
            "DOAJ": source.get("is_in_doaj") if source else None,
            "PubMed": bool(work["ids"].get("pmid")) if isinstance(work.get("ids"), dict) else None,
            "IEEE Xplore": ieee,
        },
        "metrics": {
            "two_year_mean_citedness": two_year,
            "h_index": h_index,
            "citescore": citescore,
            "sjr": sjr,
            "jif": _jif(issns),
        },
        "checked_at": date.today().isoformat(),
    }


def identify_paper(pdf: dict) -> dict:
    head = pdf.get("head") or ""
    offline = False

    # 1. DOI in the PDF metadata or on the first pages (never the reference list).
    mismatched = []
    for doi in _find_dois("\n".join([pdf.get("meta_text") or "", pdf.get("meta_title") or "", head]))[:3]:
        path = urllib.parse.quote(doi, safe="/:()")
        status, work = _api(OPENALEX, "works/doi:" + path)
        offline |= status is None
        if not work:  # ponytail: Crossref only when OpenAlex has no record (new papers, regional journals), never to second-guess one
            status, data = _api(CROSSREF, "works/" + path)
            offline |= status is None
            work = _from_crossref(data["message"]) if _dig(data, "message") else None
        if work and _title_on_page(work.get("title"), head):
            registry = work.get("_registry", "OpenAlex")
            return _result("verified", f"DOI resolves to the {registry} record whose title appears on the first pages.", work)
        if work:
            mismatched.append(doi)

    # 2. Title search (OpenAlex, then Crossref); only records whose exact title and an author are printed on the first pages count.
    matches, queries = {}, _title_queries(pdf)
    for registry in ("OpenAlex", "Crossref"):
        for query in queries:
            status, works = _candidates(registry, query)
            offline |= status is None
            matches = {w.get("id"): w for w in works if _strong_match(w, head)}
            if matches:
                break
        if matches:
            break
    if len(matches) == 1:
        return _result("verified", f"Title and an author on the first pages match exactly one {registry} record.", next(iter(matches.values())))
    if matches:
        # Preprint + published version: the venue printed on the first pages (e.g. an "arXiv:" stamp) can single one out.
        picked = [w for w in matches.values() if _venue_in_head(w, head)]
        if len(picked) == 1:
            return _result("verified", f"Several {registry} records share this title; exactly one has its venue printed on the first pages.", picked[0])
        title = next(iter(matches.values())).get("title")
        return _result("unverified", f"Several {registry} records share this title (e.g. preprint and published versions) and no DOI or venue on the first pages tells them apart.", title=title)
    if mismatched:
        return _result("unverified", f"DOI {mismatched[0]} found, but its registered title does not match the PDF's first pages, and no title search matched.")
    if offline:
        return _result("unverified", "Could not reach OpenAlex or Crossref to verify the paper.")
    return _result("unverified", "No OpenAlex or Crossref record matched the title or DOI printed on the first pages.")
