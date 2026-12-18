"""Retrieve and discover temporal medical and clinical-research sources."""

from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import re
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from blog.intake import (
    clean_public_url,
    is_junk_newsletter_url,
    is_tracking_redirect_url,
)

PUBMED_ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
PUBMED_ESUMMARY_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
PUBMED_EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
CLINICALTRIALS_STUDIES_URL = "https://clinicaltrials.gov/api/v2/studies"
READWISE_READER_LIST_URL = "https://readwise.io/api/v3/list/"
READWISE_EXPORT_URL = "https://readwise.io/api/v2/export/"
HN_ALGOLIA_SEARCH_URL = "https://hn.algolia.com/api/v1/search_by_date"

USER_AGENT = "RohansWeblog/1.0 (+https://rohansweblog.com/)"

TRIAL_FIELDS = (
    "NCTId,BriefTitle,BriefSummary,OverallStatus,Phase,ResultsFirstPostDate,"
    "LastUpdatePostDate,StudyType,EnrollmentCount,PrimaryOutcomeMeasure,"
    "LeadSponsorName,LeadSponsorClass,Condition,InterventionName"
)

# Public dated feeds for NEJM AI, NEJM, and Eric Topol (Ground Truths)
CURATED_RSS_FEEDS = [
    {
        "channel": "nejm_ai_rss",
        "kind": "nejm",
        "label": "NEJM AI",
        "url": "https://ai.nejm.org/action/showFeed?type=etoc&feed=rss&jc=ai",
        "require_ai_filter": False,
    },
    {
        "channel": "nejm_rss",
        "kind": "nejm",
        "label": "NEJM",
        "url": "https://www.nejm.org/action/showFeed?type=etoc&feed=rss&jc=nejm",
        "require_ai_filter": True,
    },
    {
        "channel": "eric_topol_rss",
        "kind": "substack",
        "label": "Eric Topol · Ground Truths",
        "url": "https://erictopol.substack.com/feed",
        "require_ai_filter": False,
    },
]

# Multi-track PubMed queries spanning clinical research workflows, clinical care ops,
# and prospective validation/governance (broad scope, not oncology-only).
PUBMED_WORKFLOW_QUERIES = [
    (
        "clinical_research_workflow",
        '("artificial intelligence"[tiab] OR "large language model"[tiab] OR "large language models"[tiab] OR "machine learning"[tiab] OR "generative AI"[tiab]) '
        'AND ("clinical trial"[tiab] OR "clinical trials"[tiab] OR "clinical research"[tiab]) '
        'AND ("recruitment"[tiab] OR "eligibility"[tiab] OR "patient screening"[tiab] OR "trial matching"[tiab] OR "protocol"[tiab] OR "pharmacovigilance"[tiab] OR "adverse event"[tiab] OR "data management"[tiab] OR "electronic data capture"[tiab] OR "real-world evidence"[tiab] OR "synthetic control"[tiab] OR "medical writing"[tiab] OR "site feasibility"[tiab] OR "monitoring"[tiab] OR "endpoint adjudication"[tiab])',
    ),
    (
        "clinical_care_workflow",
        '("artificial intelligence"[tiab] OR "large language model"[tiab] OR "large language models"[tiab] OR "ambient"[tiab] OR "AI scribe"[tiab]) '
        'AND ("clinical workflow"[tiab] OR "documentation"[tiab] OR "patient portal"[tiab] OR "inbox"[tiab] OR "triage"[tiab] OR "handoff"[tiab] OR "prior authorization"[tiab] OR "care coordination"[tiab] OR "follow-up"[tiab] OR "health system"[tiab] OR "workload"[tiab] OR "burnout"[tiab]) '
        'AND ("trial"[tiab] OR "prospective"[tiab] OR "randomized"[tiab] OR "implementation"[tiab] OR "evaluation"[tiab] OR "quality improvement"[tiab] OR "multicenter"[tiab])',
    ),
    (
        "validation_governance",
        '("artificial intelligence"[tiab] OR "large language model"[tiab] OR "large language models"[tiab]) '
        'AND ("health system"[tiab] OR "clinical decision support"[tiab] OR "clinical trial"[tiab] OR "healthcare"[tiab]) '
        'AND ("governance"[tiab] OR "post-deployment"[tiab] OR "postmarket"[tiab] OR "automation bias"[tiab] OR "human-AI"[tiab] OR "cost-effectiveness"[tiab] OR "procurement"[tiab] OR "FDA"[tiab] OR "regulatory"[tiab] OR "pragmatic trial"[tiab])',
    ),
]

CLINICAL_TRIAL_WORKFLOW_QUERIES = [
    (
        "clinical_research_workflow",
        '("artificial intelligence" OR "large language model") AND ("clinical trial" OR "recruitment" OR "eligibility screening" OR "trial matching" OR "pharmacovigilance" OR "data capture")',
    ),
    (
        "clinical_care_workflow",
        '("artificial intelligence" OR "large language model" OR "ambient scribe") AND ("clinical workflow" OR "documentation" OR "triage" OR "patient messaging" OR "clinical decision support")',
    ),
]

HN_HEALTHCARE_QUERIES = [
    "healthcare",
    "medical AI",
    "clinical trial",
    "hospital",
    "EHR",
    "FDA",
    "biotech",
    "pharma",
    "drug discovery",
    "radiology",
]

_HN_AI_TECH_RE = re.compile(
    r"\b(?:artificial\s+intelligence|\bai\b|large\s+language\s+model|\bllm\b|\bllms\b|"
    r"machine\s+learning|deep\s+learning|neural|generative\s+ai|foundation\s+model|"
    r"ambient\s+scribe|agent|agentic|copilot|gpt|claude|gemini|algorithm|automation|"
    r"software|open[- ]source|github|api|platform|ehr|emr|fhir|hl7|dicom|robotics|"
    r"biocomput|computational|data\s+pipeline|model|benchmark|wearable|sensor|"
    r"startup|saas|digital\s+health|healthtech|health\s+tech|workflow|database)\b",
    re.IGNORECASE,
)

_PMID_URL_RE = re.compile(
    r"pubmed\.ncbi\.nlm\.nih\.gov/([1-9][0-9]{4,8})", re.IGNORECASE
)
_PMID_TEXT_RE = re.compile(r"\bPMID[:\s#]+([1-9][0-9]{4,8})\b", re.IGNORECASE)
_NCT_RE = re.compile(r"\b(NCT[0-9]{8})\b", re.IGNORECASE)
_DOI_RE = re.compile(r"\b(10\.[0-9]{4,9}/[-._;()/:A-Za-z0-9]+)")
_HTML_TAG_RE = re.compile(r"<[^>]+>")

_HEALTHCARE_RE = re.compile(
    r"\b(?:clinical\s+trial|clinical\s+trials|clinical\s+research|healthcare|health\s+system|"
    r"hospital|ehr|emr|epic\s+systems|pubmed|nejm|jama|lancet|fda|ema|pharmacovigilance|"
    r"ambient\s+scribe|ai\s+scribe|patient\s+screening|eligibility|triage|clinician|physician|"
    r"biopharma|cro|real[- ]world\s+evidence|medical\s+ai|digital\s+medicine|eric\s+topol|"
    r"ground\s+truths|prior\s+authorization|electronic\s+data\s+capture|endpoint\s+adjudication|"
    r"medical\s+coding|drug\s+development|clinical\s+ops|clinical\s+operations|clinical\s+workflow|"
    r"patient\s+portal|in[- ]basket|radiology|pathology|diagnostics|health\s+tech|healthtech)\b",
    re.IGNORECASE,
)

_AI_TECH_RE = re.compile(
    r"\b(?:artificial\s+intelligence|\bai\b|large\s+language\s+model|\bllm\b|\bllms\b|"
    r"machine\s+learning|generative\s+ai|foundation\s+model|ambient\s+scribe|agentic|"
    r"autonomous|copilot|gpt|claude|gemini|med[- ]palm|amie|algorithm|automation|workflow)\b",
    re.IGNORECASE,
)

_TRUSTED_HEALTH_SENDERS_RE = re.compile(
    r"(?:nejm|topol|ground\s+truths|stat\s+news|endpoints|biopharma|fierce\s+(?:biotech|healthcare|pharma)|"
    r"clinical\s+trials|nature\s+medicine|jama|lancet|digital\s+medicine|health\s+tech|healthtech|"
    r"out[- ]of[- ]pocket|hospitalogy|second\s+opinion|fda|medscape|rock\s+health)",
    re.IGNORECASE,
)

_DISALLOWED_PUBLIC_HOSTS = {
    "mail.google.com",
    "readwise.io",
    "www.readwise.io",
    "localhost",
    "127.0.0.1",
}

_MONTH_MAP = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


def _get(endpoint, params, headers=None):
    req_headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }
    if headers:
        req_headers.update(headers)
    url = endpoint + ("?" + urlencode(params) if params else "")
    req = Request(url, headers=req_headers)
    with urlopen(req, timeout=20) as response:
        return json.loads(response.read(2_500_000))


def _get_text(endpoint, params, headers=None):
    req_headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    }
    if headers:
        req_headers.update(headers)
    url = endpoint + ("?" + urlencode(params) if params else "")
    req = Request(url, headers=req_headers)
    with urlopen(req, timeout=25) as response:
        return response.read(4_000_000).decode("utf-8", errors="replace")


def _clean_whitespace(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _strip_html(value):
    return _clean_whitespace(_HTML_TAG_RE.sub(" ", str(value or "")))


def _safe_public_url(raw_url):
    """Return a clean public https URL or empty string; strip trackers and private hosts."""
    u = str(raw_url or "").strip()
    if not u or is_tracking_redirect_url(u) or is_junk_newsletter_url(u):
        return ""
    cleaned = clean_public_url(u)
    parts = urlsplit(cleaned)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    if parts.username is not None or parts.hostname.lower() in _DISALLOWED_PUBLIC_HOSTS:
        return ""
    return cleaned


def _stable_id(prefix, value):
    digest = hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:16]
    return f"{prefix}:{digest}"


def parse_date_loose(value):
    """Parse ISO, RFC 2822, or PubMed date strings into a UTC `date`, or None."""
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).date() if value.tzinfo else value.date()
    if isinstance(value, date):
        return value
    raw = str(value or "").strip()
    if not raw:
        return None
    # ISO 8601 (YYYY-MM-DD...)
    m_iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})", raw)
    if m_iso:
        try:
            return date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except ValueError:
            return None
    # RFC 2822 (RSS pubDate)
    try:
        dt = parsedate_to_datetime(raw)
        if dt is not None:
            return dt.astimezone(timezone.utc).date() if dt.tzinfo else dt.date()
    except (TypeError, ValueError):
        pass
    # PubMed style: "2026 Dec 14" or "2026 Dec"
    m_pm = re.match(r"^(\d{4})\s+([A-Za-z]{3})(?:\s+(\d{1,2}))?", raw)
    if m_pm:
        year = int(m_pm.group(1))
        month = _MONTH_MAP.get(m_pm.group(2).lower())
        day = int(m_pm.group(3)) if m_pm.group(3) else 1
        if month:
            try:
                return date(year, month, day)
            except ValueError:
                return None
    return None


def extract_citations(text):
    """Extract numeric PMIDs, NCT identifiers, and DOIs from text or URLs."""
    blob = str(text or "")
    pmids = list(
        dict.fromkeys(_PMID_URL_RE.findall(blob) + _PMID_TEXT_RE.findall(blob))
    )
    ncts = list(dict.fromkeys(x.upper() for x in _NCT_RE.findall(blob)))
    dois = list(dict.fromkeys(d.rstrip(".,;)]}\"'") for d in _DOI_RE.findall(blob)))
    return {"pmids": pmids, "ncts": ncts, "dois": dois}


def _in_window(observed_date, *, ref_date, since_days):
    if observed_date is None:
        return False
    start_day = ref_date - timedelta(days=max(1, int(since_days)))
    return start_day <= observed_date <= ref_date


def pubmed(ids):
    data = _get(
        PUBMED_ESUMMARY_URL,
        {
            "db": "pubmed",
            "id": ",".join(ids),
            "retmode": "json",
            "tool": "rohansweblog",
        },
    )
    for pmid in ids:
        row = data.get("result", {}).get(pmid, {})
        if row.get("uid") != pmid or not row.get("title"):
            raise ValueError(f"PubMed did not return PMID {pmid}")
        yield {
            "kind": "pubmed",
            "identifier": pmid,
            "title": row["title"],
            "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            "evidence": {
                "journal": row.get("fulljournalname", ""),
                "date": row.get("pubdate", ""),
                "types": row.get("pubtype", []),
                "identifiers": row.get("articleids", []),
            },
        }


def fetch_pubmed_abstracts(ids):
    """Fetch structured abstracts, authors, MeSH terms, and DOIs via PubMed efetch XML."""
    clean_ids = [
        str(x).strip() for x in ids if re.fullmatch(r"[1-9][0-9]{0,8}", str(x).strip())
    ]
    if not clean_ids:
        return {}
    xml_text = _get_text(
        PUBMED_EFETCH_URL,
        {
            "db": "pubmed",
            "id": ",".join(clean_ids),
            "retmode": "xml",
            "tool": "rohansweblog",
        },
    )
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return {}

    parsed = {}
    for article in root.findall(".//PubmedArticle"):
        pmid_el = article.find(".//MedlineCitation/PMID")
        if pmid_el is None or not (pmid_el.text or "").strip():
            continue
        pmid = pmid_el.text.strip()

        abstract_parts = []
        for ab in article.findall(".//Article/Abstract/AbstractText"):
            body = _clean_whitespace("".join(ab.itertext()))
            if not body:
                continue
            label = (
                ab.attrib.get("Label") or ab.attrib.get("NlmCategory") or ""
            ).strip()
            if label and label.upper() != "UNASSIGNED":
                abstract_parts.append(f"{label}: {body}")
            else:
                abstract_parts.append(body)

        authors = []
        for auth in article.findall(".//Article/AuthorList/Author")[:6]:
            last = _clean_whitespace(auth.findtext("LastName"))
            initials = _clean_whitespace(auth.findtext("Initials"))
            collective = _clean_whitespace(auth.findtext("CollectiveName"))
            if last:
                authors.append(f"{last} {initials}".strip())
            elif collective:
                authors.append(collective)

        mesh_terms = [
            _clean_whitespace(m.text)
            for m in article.findall(".//MeshHeadingList/MeshHeading/DescriptorName")
            if (m.text or "").strip()
        ][:12]

        pub_types = [
            _clean_whitespace(pt.text)
            for pt in article.findall(".//Article/PublicationTypeList/PublicationType")
            if (pt.text or "").strip()
        ]

        doi = ""
        pmc_id = ""
        for aid in article.findall(".//PubmedData/ArticleIdList/ArticleId"):
            id_type = (aid.attrib.get("IdType") or "").lower()
            val = _clean_whitespace(aid.text)
            if id_type == "doi" and val:
                doi = val
            elif id_type == "pmc" and val:
                pmc_id = val

        parsed[pmid] = {
            "abstract": "\n".join(abstract_parts)[:5000],
            "authors": authors,
            "mesh_terms": mesh_terms,
            "publication_types": pub_types,
            "doi": doi,
            "pmc_id": pmc_id,
        }
    return parsed


def search_pubmed(query, *, since_days=14, max_results=20, ref_date=None):
    """Search PubMed by publication date window and return numeric PMIDs."""
    end_day = ref_date or datetime.now(timezone.utc).date()
    start_day = end_day - timedelta(days=max(1, int(since_days)))
    data = _get(
        PUBMED_ESEARCH_URL,
        {
            "db": "pubmed",
            "term": query,
            "retmode": "json",
            "retmax": str(max(1, min(50, int(max_results)))),
            "sort": "pub+date",
            "datetype": "pdat",
            "mindate": start_day.strftime("%Y/%m/%d"),
            "maxdate": end_day.strftime("%Y/%m/%d"),
            "tool": "rohansweblog",
        },
    )
    id_list = data.get("esearchresult", {}).get("idlist") or []
    return [
        str(x).strip()
        for x in dict.fromkeys(id_list)
        if re.fullmatch(r"[1-9][0-9]{0,8}", str(x).strip())
    ]


def resolve_doi_to_pmid(doi):
    """Resolve a DOI to a numeric PubMed PMID when indexed in PubMed."""
    clean_doi = (doi or "").strip().rstrip(".,;)]}\"'")
    if not clean_doi:
        return ""
    data = _get(
        PUBMED_ESEARCH_URL,
        {
            "db": "pubmed",
            "term": f'"{clean_doi}"[AID]',
            "retmode": "json",
            "retmax": "1",
            "tool": "rohansweblog",
        },
    )
    id_list = data.get("esearchresult", {}).get("idlist") or []
    if id_list and re.fullmatch(r"[1-9][0-9]{0,8}", str(id_list[0]).strip()):
        return str(id_list[0]).strip()
    return ""


def _trial_row_from_protocol(data, expected_nct=None):
    protocol = data.get("protocolSection", {}) if isinstance(data, dict) else {}
    identity = protocol.get("identificationModule", {})
    nct = str(identity.get("nctId") or "").strip().upper()
    title = identity.get("briefTitle")
    if (expected_nct and nct != expected_nct) or not nct or not title:
        raise ValueError(
            f"ClinicalTrials.gov did not return {expected_nct or 'a valid study'}"
        )

    status_mod = protocol.get("statusModule", {})
    design_mod = protocol.get("designModule", {})
    desc_mod = protocol.get("descriptionModule", {})
    sponsor_mod = protocol.get("sponsorCollaboratorsModule", {})
    cond_mod = protocol.get("conditionsModule", {})
    arms_mod = protocol.get("armsInterventionsModule", {})

    evidence = {
        "design": design_mod,
        "results_posted": status_mod.get("resultsFirstPostDateStruct", {}).get("date"),
        "registered_outcomes": protocol.get("outcomesModule", {}).get(
            "primaryOutcomes", []
        ),
    }

    brief_summary = _clean_whitespace(desc_mod.get("briefSummary"))
    if brief_summary:
        evidence["brief_summary"] = brief_summary[:3500]
    overall_status = status_mod.get("overallStatus")
    if overall_status:
        evidence["overall_status"] = overall_status
    last_update = status_mod.get("lastUpdatePostDateStruct", {}).get("date")
    if last_update:
        evidence["last_update_posted"] = last_update
    lead_sponsor = sponsor_mod.get("leadSponsor") or {}
    if lead_sponsor.get("name"):
        evidence["sponsor"] = lead_sponsor.get("name", "")
        evidence["sponsor_class"] = lead_sponsor.get("class", "")
    conditions = [
        _clean_whitespace(c) for c in (cond_mod.get("conditions") or []) if c
    ][:6]
    if conditions:
        evidence["conditions"] = conditions
    interventions = [
        _clean_whitespace(i.get("name"))
        for i in (arms_mod.get("interventions") or [])
        if isinstance(i, dict) and i.get("name")
    ][:6]
    if interventions:
        evidence["interventions"] = interventions

    return {
        "kind": "clinicaltrials",
        "identifier": nct,
        "title": title,
        "url": f"https://clinicaltrials.gov/study/{nct}",
        "evidence": evidence,
    }


def trial(nct):
    data = _get(
        f"{CLINICALTRIALS_STUDIES_URL}/{nct}",
        {"fields": TRIAL_FIELDS},
    )
    return _trial_row_from_protocol(data, expected_nct=nct)


def search_clinical_trials(query, *, since_days=14, max_results=15, ref_date=None):
    """Search ClinicalTrials.gov v2 for recently updated or results-posted workflow studies."""
    end_day = ref_date or datetime.now(timezone.utc).date()
    start_day = end_day - timedelta(days=max(1, int(since_days)))
    data = _get(
        CLINICALTRIALS_STUDIES_URL,
        {
            "query.term": query,
            "filter.advanced": (
                f"AREA[LastUpdatePostDate]RANGE[{start_day.isoformat()},{end_day.isoformat()}]"
            ),
            "sort": "LastUpdatePostDate:desc",
            "pageSize": str(max(1, min(30, int(max_results)))),
            "fields": TRIAL_FIELDS,
        },
    )
    rows = []
    seen = set()
    for study in data.get("studies") or []:
        try:
            row = _trial_row_from_protocol(study)
        except ValueError:
            continue
        if row["identifier"] in seen:
            continue
        seen.add(row["identifier"])
        rows.append(row)
    return rows


def fetch_rss_feed_items(feed_cfg, *, since_days=14, ref_date=None, max_items=20):
    """
    Fetch an RSS/Atom feed (e.g., NEJM AI, NEJM, Eric Topol Ground Truths),
    enforcing strict temporal filtering within [ref_date - since_days, ref_date].
    """
    end_day = ref_date or datetime.now(timezone.utc).date()
    xml_text = _get_text(feed_cfg["url"], {})
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    def _local(tag):
        return tag.split("}", 1)[-1].lower() if "}" in tag else tag.lower()

    entries = []
    # Support RSS <item> and Atom <entry>
    for el in root.iter():
        if _local(el.tag) in ("item", "entry"):
            entries.append(el)

    rows = []
    for entry in entries:
        title = ""
        link = ""
        summary = ""
        pub_raw = ""
        for child in list(entry):
            name = _local(child.tag)
            if name == "title" and not title:
                title = _strip_html("".join(child.itertext()))
            elif name == "link" and not link:
                href = (child.attrib.get("href") or "").strip()
                text_val = (child.text or "").strip()
                link = href or text_val
            elif (
                name in ("description", "summary", "encoded", "content")
                and len(summary) < 400
            ):
                cand_text = _strip_html("".join(child.itertext()))
                if len(cand_text) > len(summary):
                    summary = cand_text
            elif name in ("pubdate", "published", "updated", "date") and not pub_raw:
                pub_raw = (child.text or "").strip()

        pub_day = parse_date_loose(pub_raw)
        if not _in_window(pub_day, ref_date=end_day, since_days=since_days):
            continue
        clean_url = _safe_public_url(link)
        if not title or not clean_url:
            continue

        haystack = f"{title} {summary}"
        if feed_cfg.get("require_ai_filter") and not _AI_TECH_RE.search(haystack):
            continue

        cites = extract_citations(f"{haystack} {clean_url}")
        rows.append(
            {
                "kind": feed_cfg["kind"],
                "identifier": _stable_id(feed_cfg["kind"], clean_url),
                "title": title[:300],
                "url": clean_url,
                "observed_date": pub_day,
                "channel": feed_cfg["channel"],
                "citations": cites,
                "evidence": {
                    "source_label": feed_cfg["label"],
                    "published_date": pub_day.isoformat(),
                    "temporal_basis": f"{feed_cfg['label']} · {pub_day.isoformat()}",
                    "excerpt": summary[:2500],
                    "extracted_citations": cites,
                },
            }
        )
        if len(rows) >= max_items:
            break
    return rows


def fetch_readwise_temporal_signals(
    *, token, since_days=14, max_docs=100, ref_date=None
):
    """
    Read-only temporal fetch across BOTH:
      - Readwise v2 Export API (captures bookmarked tweets + article highlights)
      - Readwise Reader v3 List API (captures saved healthcare/research docs & tweets)
    Strictly enforces [ref_date - since_days, ref_date] on observed save/update dates.
    Never returns tokens, private readwise.io/review URLs, or inbox credentials.
    """
    clean_token = (token or "").strip()
    if not clean_token:
        return {
            "items": [],
            "citations": {"pmids": [], "ncts": [], "dois": []},
            "scanned": 0,
        }

    end_day = ref_date or datetime.now(timezone.utc).date()
    start_day = end_day - timedelta(days=max(1, int(since_days)))
    cutoff_iso = f"{start_day.isoformat()}T00:00:00Z"
    headers = {"Authorization": f"Token {clean_token}"}

    items = []
    seen_urls = set()
    all_pmids, all_ncts, all_dois = [], [], []
    scanned = 0

    def _merge_cites(cites):
        for p in cites["pmids"]:
            if p not in all_pmids:
                all_pmids.append(p)
        for n in cites["ncts"]:
            if n not in all_ncts:
                all_ncts.append(n)
        for d in cites["dois"]:
            if d not in all_dois:
                all_dois.append(d)

    # 1. Readwise v2 Export API (bookmarked tweets + highlights)
    cursor = None
    for _ in range(3):
        params = {"updatedAfter": cutoff_iso}
        if cursor:
            params["pageCursor"] = cursor
        payload = _get(READWISE_EXPORT_URL, params, headers=headers)
        for book in payload.get("results") or []:
            if not isinstance(book, dict):
                continue
            scanned += 1
            category = str(book.get("category") or "").lower()
            title = _clean_whitespace(book.get("title") or "")
            author = _clean_whitespace(book.get("author") or "")
            source_url = _safe_public_url(book.get("source_url") or "")
            book_tags = " ".join(
                str(t.get("name") or "")
                for t in (book.get("book_tags") or [])
                if isinstance(t, dict)
            )
            highlights = book.get("highlights") or []

            in_window_highlights = []
            latest_day = None
            for hl in highlights:
                if not isinstance(hl, dict):
                    continue
                hl_day = parse_date_loose(
                    hl.get("updated")
                    or hl.get("highlighted_at")
                    or hl.get("created_at")
                )
                if hl_day and _in_window(
                    hl_day, ref_date=end_day, since_days=since_days
                ):
                    if latest_day is None or hl_day > latest_day:
                        latest_day = hl_day
                    hl_text = _clean_whitespace(hl.get("text") or "")
                    hl_note = _clean_whitespace(hl.get("note") or "")
                    hl_url = _safe_public_url(hl.get("url") or "")
                    hl_tags = " ".join(
                        str(t.get("name") or "")
                        for t in (hl.get("tags") or [])
                        if isinstance(t, dict)
                    )
                    in_window_highlights.append(
                        {
                            "text": hl_text,
                            "note": hl_note,
                            "url": hl_url,
                            "tags": hl_tags,
                            "date": hl_day,
                        }
                    )

            if not in_window_highlights:
                book_day = parse_date_loose(
                    book.get("last_highlight_at") or book.get("updated")
                )
                if not _in_window(book_day, ref_date=end_day, since_days=since_days):
                    continue
                latest_day = book_day

            hl_blob = " ".join(
                f"{h['text']} {h['note']} {h['tags']} {h['url']}"
                for h in in_window_highlights[:5]
            )
            haystack = f"{title} {author} {book_tags} {source_url} {hl_blob}"
            if not _HEALTHCARE_RE.search(haystack):
                continue

            cites = extract_citations(haystack)
            _merge_cites(cites)

            best_url = source_url or next(
                (h["url"] for h in in_window_highlights if h["url"]), ""
            )
            if not best_url or best_url in seen_urls:
                continue
            seen_urls.add(best_url)

            is_tweet = (
                category == "tweets"
                or "x.com/" in best_url.lower()
                or "twitter.com/" in best_url.lower()
            )
            kind = "readwise_tweet" if is_tweet else "readwise_article"
            channel = "readwise_tweet" if is_tweet else "readwise_highlight"
            label = (
                f"Bookmarked tweet ({author})"
                if is_tweet and author
                else (
                    "Bookmarked tweet"
                    if is_tweet
                    else f"Readwise highlight ({author or 'saved'})"
                )
            )
            excerpt = _clean_whitespace(
                " ".join(h["text"] for h in in_window_highlights[:4])
            )[:2400]
            display_title = title
            if is_tweet and (
                not display_title or display_title.lower().startswith("tweets from")
            ):
                display_title = (
                    (excerpt[:130] + "…") if len(excerpt) > 130 else (excerpt or title)
                )

            items.append(
                {
                    "kind": kind,
                    "identifier": _stable_id(kind, best_url),
                    "title": display_title[:300],
                    "url": best_url,
                    "observed_date": latest_day,
                    "channel": channel,
                    "citations": cites,
                    "evidence": {
                        "source_label": label,
                        "author": author,
                        "category": category,
                        "saved_date": latest_day.isoformat(),
                        "temporal_basis": f"{label} · {latest_day.isoformat()}",
                        "excerpt": excerpt,
                        "extracted_citations": cites,
                    },
                }
            )
            if scanned >= max_docs:
                break
        cursor = payload.get("nextPageCursor")
        if not cursor or scanned >= max_docs:
            break

    # 2. Readwise Reader v3 List API (saved articles, PDFs, tweets)
    cursor = None
    for _ in range(5):
        params = {"updatedAfter": cutoff_iso}
        if cursor:
            params["pageCursor"] = cursor
        payload = _get(READWISE_READER_LIST_URL, params, headers=headers)
        for doc in payload.get("results") or []:
            if not isinstance(doc, dict):
                continue
            scanned += 1
            obs_day = parse_date_loose(
                doc.get("saved_at")
                or doc.get("last_moved_at")
                or doc.get("created_at")
                or doc.get("updated_at")
                or doc.get("published_date")
            )
            if not _in_window(obs_day, ref_date=end_day, since_days=since_days):
                continue

            title = _clean_whitespace(doc.get("title") or "")
            author = _clean_whitespace(doc.get("author") or "")
            site_name = _clean_whitespace(doc.get("site_name") or "")
            summary = _clean_whitespace(doc.get("summary") or "")
            notes = _clean_whitespace(doc.get("notes") or "")
            raw_tags = doc.get("tags") or {}
            doc_tags = (
                " ".join(str(k) for k in raw_tags.keys())
                if isinstance(raw_tags, dict)
                else " ".join(str(t) for t in raw_tags if t)
            )
            category = str(doc.get("category") or "").lower()
            source_url = _safe_public_url(doc.get("source_url") or "")
            haystack = f"{title} {author} {site_name} {doc_tags} {summary} {notes} {source_url}"
            if not _HEALTHCARE_RE.search(haystack):
                continue

            cites = extract_citations(haystack)
            _merge_cites(cites)

            if not source_url or source_url in seen_urls:
                continue
            seen_urls.add(source_url)

            is_tweet = (
                category == "tweet"
                or "x.com/" in source_url.lower()
                or "twitter.com/" in source_url.lower()
            )
            kind = "readwise_tweet" if is_tweet else "readwise_article"
            channel = "readwise_tweet" if is_tweet else "readwise_reader"
            label = "Readwise Reader tweet" if is_tweet else "Readwise Reader"

            items.append(
                {
                    "kind": kind,
                    "identifier": _stable_id(kind, source_url),
                    "title": (title or summary[:120] or source_url)[:300],
                    "url": source_url,
                    "observed_date": obs_day,
                    "channel": channel,
                    "citations": cites,
                    "evidence": {
                        "source_label": label,
                        "author": author,
                        "category": category,
                        "saved_date": obs_day.isoformat(),
                        "temporal_basis": f"{label} · {obs_day.isoformat()}",
                        "excerpt": _clean_whitespace(f"{summary} {notes}")[:2400],
                        "extracted_citations": cites,
                    },
                }
            )
            if scanned >= max_docs * 2:
                break
        cursor = payload.get("nextPageCursor")
        if not cursor or scanned >= max_docs * 2:
            break

    return {
        "items": items[:30],
        "citations": {
            "pmids": all_pmids[:25],
            "ncts": all_ncts[:15],
            "dois": all_dois[:15],
        },
        "scanned": scanned,
    }


def fetch_newsletter_medical_signals(
    *, since_days=14, ref_date=None, sync_gmail=True, limit=80
):
    """
    Scan temporal cached Gmail newsletters (`NewsletterEmail`) in [ref_date - since_days, ref_date]
    for healthcare / clinical-research signals (including NEJM, Eric Topol, STAT, Endpoints, etc.).
    Never returns private Gmail URLs, subscriber tracking links, or email addresses.
    """
    from blog.models import NewsletterEmail

    end_day = ref_date or datetime.now(timezone.utc).date()
    start_day = end_day - timedelta(days=max(1, int(since_days)))

    sync_stats = {"checked": False}
    if sync_gmail:
        try:
            from blog.morning_digest import sync_newsletter_cache

            sync_stats = sync_newsletter_cache(
                since_days=min(since_days, 14), limit=limit
            )
        except Exception:
            sync_stats = {"checked": False}

    emails = list(
        NewsletterEmail.objects.filter(
            received_date__gte=start_day,
            received_date__lte=end_day,
        ).order_by("-received_date", "-fetched_at")[:limit]
    )

    items = []
    all_pmids, all_ncts, all_dois = [], [], []
    seen_urls = set()

    for em in emails:
        sender = _clean_whitespace(em.sender or "")
        subject = _clean_whitespace(em.subject or "")
        body = _clean_whitespace(em.body or "")
        links = em.links if isinstance(em.links, list) else []
        haystack = (
            f"{sender} {subject} {body[:4000]} {' '.join(str(u) for u in links[:25])}"
        )

        trusted_sender = bool(
            _TRUSTED_HEALTH_SENDERS_RE.search(f"{sender} {em.sender_email}")
        )
        health_hit = bool(_HEALTHCARE_RE.search(haystack))
        if not (trusted_sender or health_hit):
            continue
        if not trusted_sender and not _AI_TECH_RE.search(haystack):
            continue

        cites = extract_citations(haystack)
        for p in cites["pmids"]:
            if p not in all_pmids:
                all_pmids.append(p)
        for n in cites["ncts"]:
            if n not in all_ncts:
                all_ncts.append(n)
        for d in cites["dois"]:
            if d not in all_dois:
                all_dois.append(d)

        # Find cleanest public article URL (post_url -> canonical_url -> unwrapped tracker -> public link)
        candidate_urls = [em.canonical_url, em.post_url, *links[:15]]
        public_url = ""
        for raw_u in candidate_urls:
            cleaned = _safe_public_url(raw_u)
            if cleaned:
                public_url = cleaned
                break
        if not public_url:
            try:
                from blog.morning_digest import unwrap_tracking_url

                for raw_u in [em.post_url, *links[:5]]:
                    if raw_u and is_tracking_redirect_url(raw_u):
                        unwrapped = _safe_public_url(unwrap_tracking_url(raw_u))
                        if unwrapped:
                            public_url = unwrapped
                            break
            except Exception:
                pass

        if not public_url or public_url in seen_urls:
            continue
        seen_urls.add(public_url)

        sender_label = sender or "Newsletter"
        items.append(
            {
                "kind": "newsletter_article",
                "identifier": _stable_id("newsletter", public_url),
                "title": subject[:300]
                or f"{sender_label} ({em.received_date.isoformat()})",
                "url": public_url,
                "observed_date": em.received_date,
                "channel": "email_newsletter",
                "citations": cites,
                "evidence": {
                    "source_label": f"Newsletter · {sender_label}",
                    "sender": sender_label,
                    "received_date": em.received_date.isoformat(),
                    "temporal_basis": f"Newsletter ({sender_label}) · {em.received_date.isoformat()}",
                    "excerpt": body[:2600],
                    "extracted_citations": cites,
                },
            }
        )

    return {
        "items": items[:25],
        "citations": {
            "pmids": all_pmids[:25],
            "ncts": all_ncts[:15],
            "dois": all_dois[:15],
        },
        "scanned": len(emails),
        "sync": sync_stats,
    }


def fetch_hackernews_medical_signals(
    *, since_days=14, ref_date=None, include_live_algolia=True, min_points=15
):
    """
    Collect temporal Hacker News healthcare & clinical-research stories from:
      1) Local HackerStack DB (`hackerstack.models.Evidence(source='hn')`)
      2) Live HN Algolia `search_by_date` bounded strictly to [window_start, window_end]
    """
    end_day = ref_date or datetime.now(timezone.utc).date()
    start_day = end_day - timedelta(days=max(1, int(since_days)))
    start_dt = datetime(
        start_day.year, start_day.month, start_day.day, tzinfo=timezone.utc
    )
    end_dt = datetime(
        end_day.year, end_day.month, end_day.day, 23, 59, 59, tzinfo=timezone.utc
    )

    items = []
    seen_urls = set()
    all_pmids, all_ncts, all_dois = [], [], []

    def _register_hn(
        *,
        title,
        url,
        discussion_url,
        points,
        comments,
        obs_day,
        excerpt="",
        channel="hackernews",
    ):
        clean_url = _safe_public_url(url) or _safe_public_url(discussion_url)
        if not clean_url or clean_url in seen_urls:
            return
        haystack = f"{title} {excerpt} {clean_url}"
        if not (_HEALTHCARE_RE.search(haystack) and _HN_AI_TECH_RE.search(haystack)):
            return
        seen_urls.add(clean_url)
        cites = extract_citations(haystack)
        for p in cites["pmids"]:
            if p not in all_pmids:
                all_pmids.append(p)
        for n in cites["ncts"]:
            if n not in all_ncts:
                all_ncts.append(n)
        for d in cites["dois"]:
            if d not in all_dois:
                all_dois.append(d)
        pts = int(points or 0)
        cmts = int(comments or 0)
        items.append(
            {
                "kind": "hackernews",
                "identifier": _stable_id("hn", clean_url),
                "title": _clean_whitespace(title)[:300],
                "url": clean_url,
                "observed_date": obs_day,
                "channel": channel,
                "citations": cites,
                "evidence": {
                    "source_label": f"Hacker News ({pts} pts, {cmts} comments)",
                    "hn_url": _safe_public_url(discussion_url),
                    "points": pts,
                    "comments": cmts,
                    "published_date": obs_day.isoformat(),
                    "temporal_basis": f"Hacker News ({pts} pts) · {obs_day.isoformat()}",
                    "excerpt": _clean_whitespace(excerpt)[:2000],
                    "extracted_citations": cites,
                },
            }
        )

    # 1. Local HackerStack scraped HN evidence
    try:
        from hackerstack.models import Evidence

        ev_qs = (
            Evidence.objects.filter(
                source="hn",
                published_at__gte=start_dt,
                published_at__lte=end_dt,
            )
            .select_related("resource")
            .order_by("-points", "-published_at")[:200]
        )
        for ev in ev_qs:
            res = ev.resource
            obs_day = parse_date_loose(ev.published_at)
            if not _in_window(obs_day, ref_date=end_day, since_days=since_days):
                continue
            _register_hn(
                title=ev.title or res.title,
                url=res.url,
                discussion_url=ev.discussion_url,
                points=ev.points,
                comments=ev.comments,
                obs_day=obs_day,
                excerpt=f"{res.description} {res.page_description}",
                channel="hackerstack_hn",
            )
    except Exception:
        pass

    # 2. Live HN Algolia temporal search
    if include_live_algolia:
        start_ts = int(start_dt.timestamp())
        end_ts = int(end_dt.timestamp())
        for query in HN_HEALTHCARE_QUERIES:
            try:
                data = _get(
                    HN_ALGOLIA_SEARCH_URL,
                    {
                        "query": query,
                        "tags": "story",
                        "numericFilters": f"created_at_i>={start_ts},created_at_i<={end_ts}",
                        "hitsPerPage": "12",
                    },
                )
            except Exception:
                continue
            for hit in data.get("hits") or []:
                if not isinstance(hit, dict):
                    continue
                pts = int(hit.get("points") or 0)
                cmts = int(hit.get("num_comments") or 0)
                if pts < min_points and cmts < 5:
                    continue
                obs_day = parse_date_loose(hit.get("created_at"))
                if not _in_window(obs_day, ref_date=end_day, since_days=since_days):
                    continue
                obj_id = str(hit.get("objectID") or "").strip()
                hn_url = (
                    f"https://news.ycombinator.com/item?id={obj_id}" if obj_id else ""
                )
                _register_hn(
                    title=hit.get("title") or "",
                    url=hit.get("url") or hn_url,
                    discussion_url=hn_url,
                    points=pts,
                    comments=cmts,
                    obs_day=obs_day,
                    excerpt=_strip_html(hit.get("story_text") or ""),
                    channel="hackernews_algolia",
                )

    return {
        "items": items[:25],
        "citations": {
            "pmids": all_pmids[:25],
            "ncts": all_ncts[:15],
            "dois": all_dois[:15],
        },
        "scanned": len(items),
    }


def fetch_readwise_medical_leads(*, token, since_days=21, max_docs=100, ref_date=None):
    """Compatibility wrapper returning extracted PMIDs/NCTs/DOIs from Readwise."""
    result = fetch_readwise_temporal_signals(
        token=token, since_days=since_days, max_docs=max_docs, ref_date=ref_date
    )
    cites = result["citations"]
    return {
        "identifiers": (cites["pmids"] + cites["ncts"])[:25],
        "dois": cites["dois"][:15],
        "scanned": result["scanned"],
    }


def collect(identifiers):
    ids = list(dict.fromkeys(x.strip().upper() for x in identifiers))
    if not 1 <= len(ids) <= 25:
        raise ValueError("Provide 1–25 PMIDs or NCT identifiers")
    pmids, trials = [], []
    for code in ids:
        if re.fullmatch(r"[1-9][0-9]{0,8}", code):
            pmids.append(code)
        elif re.fullmatch(r"NCT[0-9]{8}", code):
            trials.append(code)
        else:
            raise ValueError("Use numeric PubMed IDs or NCT followed by eight digits")
    rows = list(pubmed(pmids)) if pmids else []
    rows.extend(trial(code) for code in trials)
    return rows
