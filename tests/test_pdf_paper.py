import urllib.error

import pytest

from app.services import pdf_paper

TITLE = "Deep Residual Learning for Image Recognition"
HEAD = f"IEEE Conference 2016\n{TITLE}\nKaiming He, Xiangyu Zhang\nhttps://doi.org/10.1109/CVPR.2016.90.\nAbstract ..."

WORK = {
    "id": "https://openalex.org/W1",
    "title": TITLE,
    "doi": "https://doi.org/10.1109/cvpr.2016.90",
    "publication_year": 2016,
    "type": "article",
    "ids": {"pmid": "https://pubmed.ncbi.nlm.nih.gov/123"},
    "authorships": [
        {
            "author": {"display_name": "Kaiming He", "orcid": "https://orcid.org/0000-0001"},
            "institutions": [{"display_name": "Microsoft Research"}],
        }
    ],
    "primary_location": {
        "source": {
            "display_name": "CVPR",
            "issn": ["1063-6919"],
            "host_organization_name": "IEEE",
            "type": "conference",
            "is_in_doaj": False,
        }
    },
}


def _fake_http(monkeypatch, routes):
    calls = []

    def fake(url, headers=None):
        calls.append(url)
        for fragment, reply in routes.items():
            if fragment in url:
                return reply
        return 404, None

    monkeypatch.setattr(pdf_paper, "_get_json", fake)
    return calls


@pytest.fixture(autouse=True)
def no_keys(monkeypatch):
    for name in ("SCOPUS_API_KEY", "OPENALEX_EMAIL", "WOS_STARTER_API_KEY", "WOS_JOURNALS_API_KEY"):
        monkeypatch.delenv(name, raising=False)


def test_doi_in_references_only_is_ignored(monkeypatch):
    calls = _fake_http(monkeypatch, {"search=": (200, {"results": [WORK]})})
    pdf = {"head": f"{TITLE}\nKaiming He et al.", "meta_title": "", "text": "References\n[1] doi:10.1000/other.paper"}

    result = pdf_paper.identify_paper(pdf)

    assert not any("doi:" in url for url in calls)
    assert result["status"] == "verified"


def test_verified_doi_maps_openalex_record(monkeypatch):
    calls = _fake_http(monkeypatch, {"works/doi:10.1109/CVPR.2016.90": (200, WORK)})

    result = pdf_paper.identify_paper({"head": HEAD, "meta_title": ""})

    assert calls[0].endswith("works/doi:10.1109/CVPR.2016.90")  # trailing "." stripped
    assert result["status"] == "verified" and result["source"] == "OpenAlex"
    assert result["doi"] == "10.1109/cvpr.2016.90"
    assert result["year"] == 2016
    assert result["authors"] == [{"name": "Kaiming He", "orcid": "https://orcid.org/0000-0001", "affiliations": ["Microsoft Research"]}]
    assert result["venue"] == {"name": "CVPR", "issn": ["1063-6919"], "publisher": "IEEE", "type": "conference"}
    assert result["indexing"] == {"Scopus": None, "Web of Science": None, "DOAJ": False, "PubMed": True, "IEEE Xplore": True}
    assert result["metrics"] == {"two_year_mean_citedness": None, "h_index": None, "citescore": None, "sjr": None, "jif": None}


def test_cover_page_puts_title_and_doi_on_page_two(monkeypatch):
    _fake_http(monkeypatch, {"works/doi:": (200, WORK)})
    head = "Downloaded from the University Repository\nTerms of use apply\n\f" + HEAD

    result = pdf_paper.identify_paper({"head": head, "meta_title": "", "text": "body only"})

    assert result["status"] == "verified"


def test_doi_with_title_mismatch_is_unverified(monkeypatch):
    _fake_http(monkeypatch, {"works/doi:": (200, {**WORK, "title": "A Completely Different Paper Title"})})

    result = pdf_paper.identify_paper({"head": HEAD, "meta_title": ""})

    assert result["status"] == "unverified"
    assert "10.1109/CVPR.2016.90" in result["reason"] and "title does not match" in result["reason"]
    assert result["title"] is None and result["authors"] == [] and result["venue"] is None and result["source"] is None


def test_doi_mismatch_falls_through_to_title_search(monkeypatch):
    _fake_http(monkeypatch, {"works/doi:": (200, {**WORK, "title": "A Completely Different Paper Title"}), "search=": (200, {"results": [WORK]})})

    result = pdf_paper.identify_paper({"head": HEAD, "meta_title": ""})

    assert result["status"] == "verified" and result["title"] == TITLE


def test_doi_in_metadata_only(monkeypatch):
    calls = _fake_http(monkeypatch, {"works/doi:10.1109/CVPR.2016.90": (200, WORK)})
    pdf = {"head": f"{TITLE}\nKaiming He", "meta_title": "", "meta_text": "<prism:doi>10.1109/CVPR.2016.90</prism:doi>"}

    result = pdf_paper.identify_paper(pdf)

    assert "works/doi:10.1109/CVPR.2016.90" in calls[0]
    assert result["status"] == "verified"


def test_crossref_fallback_when_openalex_lacks_the_doi(monkeypatch):
    item = {
        "DOI": "10.5555/rjv.2023.7",
        "title": [TITLE],
        "issued": {"date-parts": [[2023, 5]]},
        "type": "journal-article",
        "author": [{"given": "Kaiming", "family": "He", "ORCID": "https://orcid.org/0000-0001", "affiliation": [{"name": "Microsoft Research"}]}],
        "container-title": ["Regional Journal of Vision"],
        "ISSN": ["1234-5678"],
        "publisher": "Small Press",
    }
    _fake_http(monkeypatch, {"api.crossref.org/works/10.5555": (200, {"message": item})})

    result = pdf_paper.identify_paper({"head": f"{TITLE}\nKaiming He\ndoi:10.5555/rjv.2023.7", "meta_title": ""})

    assert result["status"] == "verified" and result["source"] == "Crossref"
    assert result["year"] == 2023 and result["doi"] == "10.5555/rjv.2023.7"
    assert result["authors"] == [{"name": "Kaiming He", "orcid": "https://orcid.org/0000-0001", "affiliations": ["Microsoft Research"]}]
    assert result["venue"] == {"name": "Regional Journal of Vision", "issn": ["1234-5678"], "publisher": "Small Press", "type": None}
    assert result["indexing"]["DOAJ"] is None and result["indexing"]["PubMed"] is None


def test_same_title_records_disambiguated_by_venue_in_head(monkeypatch):
    preprint = {**WORK, "id": "W-arxiv", "doi": None, "primary_location": {"source": {"display_name": "arXiv (Cornell University)", "issn": []}}}
    _fake_http(monkeypatch, {"search=": (200, {"results": [WORK, preprint]})})
    head = f"{TITLE}\nKaiming He"

    stamped = pdf_paper.identify_paper({"head": f"arXiv:1512.03385v1 [cs.CV] 10 Dec 2015\n{head}", "meta_title": ""})
    unstamped = pdf_paper.identify_paper({"head": head, "meta_title": ""})

    assert stamped["status"] == "verified" and stamped["venue"]["name"] == "arXiv (Cornell University)"
    assert unstamped["status"] == "unverified"


@pytest.mark.parametrize("start, indexed", [("2010", True), ("2018", False)])
def test_metrics_from_openalex_and_scopus(monkeypatch, start, indexed):
    monkeypatch.setenv("SCOPUS_API_KEY", "k")
    entry = {
        "citeScoreYearInfoList": {"citeScoreCurrentMetric": "12.3", "citeScoreCurrentMetricYear": "2023"},
        "SJRList": {"SJR": [{"@year": "2022", "$": "1.1"}, {"@year": "2023", "$": "1.5"}]},
        "coverageStartYear": start,
        "coverageEndYear": "2024",
    }
    _fake_http(monkeypatch, {
        "works/doi:": (200, WORK),
        "sources/issn:1063-6919": (200, {"summary_stats": {"2yr_mean_citedness": 3.25, "h_index": 150}}),
        "api.elsevier.com": (200, {"serial-metadata-response": {"entry": [entry]}}),
    })

    result = pdf_paper.identify_paper({"head": HEAD, "meta_title": ""})

    assert result["metrics"]["two_year_mean_citedness"] == 3.25 and result["metrics"]["h_index"] == 150
    assert result["metrics"]["citescore"] == {"value": 12.3, "year": 2023}
    assert result["metrics"]["sjr"] == {"value": 1.5, "year": 2023}
    assert result["indexing"]["Scopus"] is indexed  # paper year 2016


@pytest.mark.parametrize("status, expected", [(200, True), (404, False), (500, None)])
def test_scopus_lookup_uses_api_key(monkeypatch, status, expected):
    monkeypatch.setenv("SCOPUS_API_KEY", "k")
    _fake_http(monkeypatch, {"works/doi:": (200, WORK), "api.elsevier.com": (status, None)})

    result = pdf_paper.identify_paper({"head": HEAD, "meta_title": ""})

    assert result["indexing"]["Scopus"] is expected


@pytest.mark.parametrize("reply, expected", [((200, {"metadata": {"total": 1}}), True), ((200, {"metadata": {"total": 0}}), False), ((500, None), None)])
def test_web_of_science_via_starter_api(monkeypatch, reply, expected):
    monkeypatch.setenv("WOS_STARTER_API_KEY", "k")
    calls = _fake_http(monkeypatch, {"works/doi:": (200, WORK), "wos-starter/v1/documents": reply})

    result = pdf_paper.identify_paper({"head": HEAD, "meta_title": ""})

    assert result["indexing"]["Web of Science"] is expected
    assert any("DO%3D%2210.1109%2Fcvpr.2016.90%22" in url and "db=WOS" in url for url in calls)


def test_jif_from_wos_journals_api(monkeypatch):
    monkeypatch.setenv("WOS_JOURNALS_API_KEY", "k")
    _fake_http(monkeypatch, {
        "works/doi:": (200, WORK),
        "reports/year/2024": (200, {"metrics": {"impactMetrics": {"jif": "41.5"}}}),
        "journals/CVPR": (200, {"issn": "1063-6919", "journalCitationReports": [{"year": 2023}, {"year": 2024}]}),
        "wos-journals/v1/journals?": (200, {"hits": [{"id": "CVPR"}]}),
    })

    result = pdf_paper.identify_paper({"head": HEAD, "meta_title": ""})

    assert result["metrics"]["jif"] == {"value": 41.5, "year": 2024}


def test_network_failure_is_unverified_not_exception(monkeypatch):
    def offline(*args, **kwargs):
        raise urllib.error.URLError("no network")

    monkeypatch.setattr(pdf_paper.urllib.request, "urlopen", offline)

    result = pdf_paper.identify_paper({"head": HEAD, "meta_title": ""})

    assert result["status"] == "unverified"
    assert "Could not reach OpenAlex" in result["reason"]


def test_title_search_rejects_generic_title_or_missing_author(monkeypatch):
    generic = {**WORK, "id": "W2", "title": "Image Recognition"}  # short title that also occurs in body text
    stranger = {**WORK, "id": "W3", "authorships": [{"author": {"display_name": "Someone Else"}}]}
    _fake_http(monkeypatch, {"search=": (200, {"results": [generic, stranger]})})

    result = pdf_paper.identify_paper({"head": f"{TITLE}\nKaiming He et al.", "meta_title": ""})

    assert result["status"] == "unverified" and result["authors"] == []


def test_title_search_matches_author_with_superscript_and_accent(monkeypatch):
    work = {**WORK, "authorships": [{"author": {"display_name": "Niklas Kühl"}}]}
    _fake_http(monkeypatch, {"search=": (200, {"results": [work]})})

    result = pdf_paper.identify_paper({"head": f"{TITLE}\nDOMINIK KREUZBERGER1, NIKLAS KÜHL2", "meta_title": ""})

    assert result["status"] == "verified"


def test_repository_venue_gets_no_journal_metrics(monkeypatch):
    repo = {**WORK, "primary_location": {"source": {"display_name": "arXiv", "issn": ["2331-8422"], "type": "repository"}}}
    calls = _fake_http(monkeypatch, {"works/doi:": (200, repo), "sources/issn:": (200, {"summary_stats": {"2yr_mean_citedness": 5.8, "h_index": 977}})})

    result = pdf_paper.identify_paper({"head": HEAD, "meta_title": ""})

    assert result["metrics"]["two_year_mean_citedness"] is None and not any("sources/" in url for url in calls)
