"""SEC EDGAR adapter (keyless; requires a descriptive User-Agent and <=10 requests/second)."""
from __future__ import annotations

import re
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict

from finsight.agentic.pit import Observation
from finsight.agentic.providers.http import HttpTransport, ProviderError, RateLimiter, checked_get
from finsight.agentic.providers.news import strip_html


class Filing(BaseModel):
    model_config = ConfigDict(frozen=True)
    cik: str
    accession: str
    form: str
    filing_date: datetime           # first public availability
    report_date: datetime | None = None
    primary_document: str
    url: str


FUNDAMENTAL_CONCEPTS = {
    "revenue": ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"),
    "gross_profit": ("GrossProfit",),
    "operating_income": ("OperatingIncomeLoss",),
    "net_income": ("NetIncomeLoss",),
    "eps_diluted": ("EarningsPerShareDiluted",),
    "total_assets": ("Assets",),
    "total_liabilities": ("Liabilities",),
    "equity": ("StockholdersEquity",),
    "operating_cash_flow": ("NetCashProvidedByUsedInOperatingActivities",),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment",),
    "cash": ("CashAndCashEquivalentsAtCarryingValue",),
    "long_term_debt": ("LongTermDebt", "LongTermDebtNoncurrent"),
    "shares_outstanding": ("EntityCommonStockSharesOutstanding", "WeightedAverageNumberOfDilutedSharesOutstanding"),
}


def _dt(day: str | None) -> datetime | None:
    return datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC) if day else None


class SecEdgarClient:
    name = "sec_edgar"

    def __init__(self, user_agent: str, transport: HttpTransport, *, limiter: RateLimiter | None = None) -> None:
        if "@" not in user_agent and "http" not in user_agent:
            raise ProviderError("NOT_CONFIGURED", "SEC requires a User-Agent with contact details (SEC_EDGAR_USER_AGENT)", provider=self.name)
        self.ua, self.transport = user_agent, transport
        self.limiter = limiter or RateLimiter(8)

    def _get(self, url: str):
        return checked_get(self.transport, url, provider=self.name, headers={"User-Agent": self.ua, "Accept-Encoding": "identity"}, limiter=self.limiter)

    def resolve_cik(self, ticker: str) -> tuple[str, str]:
        data = self._get("https://www.sec.gov/files/company_tickers.json").json()
        for row in (data or {}).values() if isinstance(data, dict) else []:
            if str(row.get("ticker", "")).upper() == ticker.upper():
                return str(row["cik_str"]).zfill(10), str(row.get("title", ""))
        raise ProviderError("BAD_RESPONSE", f"ticker {ticker!r} not found in the SEC company list", provider=self.name)

    def submissions(self, cik: str, *, forms: tuple[str, ...] | None = None, limit: int = 20) -> list[Filing]:
        cik = cik.zfill(10)
        data = self._get(f"https://data.sec.gov/submissions/CIK{cik}.json").json()
        recent = ((data or {}).get("filings") or {}).get("recent") or {}
        out = []
        for i, acc in enumerate(recent.get("accessionNumber", [])):
            form = recent["form"][i]
            if forms and form not in forms:
                continue
            doc = recent["primaryDocument"][i]
            out.append(Filing(cik=cik, accession=acc, form=form, filing_date=_dt(recent["filingDate"][i]),
                              report_date=_dt(recent.get("reportDate", [None] * (i + 1))[i] or None), primary_document=doc,
                              url=f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{doc}"))
            if len(out) >= limit:
                break
        return out

    def download(self, filing: Filing, *, max_chars: int = 400_000) -> str:
        return strip_html(self._get(filing.url).body)[:max_chars]

    def company_facts(self, cik: str) -> dict:
        data = self._get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik.zfill(10)}.json").json()
        if not isinstance(data, dict):
            raise ProviderError("BAD_RESPONSE", "unexpected company-facts payload", provider=self.name)
        return data

    def fundamentals(self, cik: str, *, symbol: str | None = None) -> list[Observation]:
        """Point-in-time fundamentals: first_available_at is the SEC *filed* date, not the period end."""
        facts = (self.company_facts(cik).get("facts") or {})
        subject = symbol or cik
        out: list[Observation] = []
        for label, concepts in FUNDAMENTAL_CONCEPTS.items():
            for concept in concepts:
                node = (facts.get("us-gaap") or {}).get(concept) or (facts.get("dei") or {}).get(concept)
                if not node:
                    continue
                for unit, rows in node.get("units", {}).items():
                    for r in rows:
                        if not r.get("filed") or not r.get("end"):
                            continue
                        out.append(Observation(subject=subject, field=label, value=float(r["val"]), event_time=_dt(r["end"]), source_published_at=_dt(r["filed"]),
                                               first_available_at=_dt(r["filed"]), source="sec_xbrl", currency=unit if unit != "shares" else None,
                                               source_url=f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik.zfill(10)}.json", vintage=r.get("accn")))
                break
        return out


_ITEMS = re.compile(r"(?i)\bitem\s+(1a|1b|1|2|3|7a|7|8)\.?\s")


def parse_filing_sections(text: str) -> dict[str, str]:
    """Split a 10-K/10-Q text into Item sections. Heuristic, so callers must treat an empty result as 'unparsed'."""
    marks = [(m.start(), m.group(1).upper()) for m in _ITEMS.finditer(text)]
    sections: dict[str, str] = {}
    for i, (pos, name) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        body = text[pos:end].strip()
        if len(body) > len(sections.get(name, "")):   # table-of-contents stubs are short; keep the longest
            sections[name] = body
    return {f"ITEM_{k}": v for k, v in sections.items()}
