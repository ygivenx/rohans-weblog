"""Retrieve citation metadata by public identifier. No search or editorial ranking."""

import json
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def _get(endpoint, params):
    req = Request(
        endpoint + "?" + urlencode(params),
        headers={
            "User-Agent": "RohansWeblog/1.0 (+https://rohansweblog.com/)",
            "Accept": "application/json",
        },
    )
    with urlopen(req, timeout=20) as response:
        return json.loads(response.read(2_000_000))


def pubmed(ids):
    data = _get(
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi",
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


def trial(nct):
    data = _get(
        "https://clinicaltrials.gov/api/v2/studies/" + nct,
        {
            "fields": "NCTId,BriefTitle,ResultsFirstPostDate,StudyType,EnrollmentCount,PrimaryOutcomeMeasure",
        },
    )
    protocol = data.get("protocolSection", {})
    identity = protocol.get("identificationModule", {})
    if identity.get("nctId") != nct or not identity.get("briefTitle"):
        raise ValueError(f"ClinicalTrials.gov did not return {nct}")
    return {
        "kind": "clinicaltrials",
        "identifier": nct,
        "title": identity["briefTitle"],
        "url": f"https://clinicaltrials.gov/study/{nct}",
        "evidence": {
            "design": protocol.get("designModule", {}),
            "results_posted": protocol.get("statusModule", {})
            .get("resultsFirstPostDateStruct", {})
            .get("date"),
            "registered_outcomes": protocol.get("outcomesModule", {}).get(
                "primaryOutcomes", []
            ),
        },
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
