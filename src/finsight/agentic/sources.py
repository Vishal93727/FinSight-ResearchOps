"""Source hierarchy and internet-research policy (Part 28)."""
from __future__ import annotations

import urllib.parse
from dataclasses import dataclass

# Lower number = more authoritative.
TIERS = {1: "primary official filing or statistic", 2: "government/central-bank/regulator", 3: "licensed market-data or fundamentals provider",
         4: "established news organisation", 5: "aggregator, blog, forum or social media", 9: "unclassified"}

_RULES: tuple[tuple[str, int], ...] = (
    ("sec.gov", 1), ("data.sec.gov", 1), ("fred.stlouisfed.org", 2), ("stlouisfed.org", 2), ("federalreserve.gov", 2), ("treasury.gov", 2),
    ("bls.gov", 2), ("bea.gov", 2), ("census.gov", 2), ("ecb.europa.eu", 2), ("alphavantage.co", 3), ("polygon.io", 3),
    ("reuters.com", 4), ("apnews.com", 4), ("bloomberg.com", 4), ("wsj.com", 4), ("ft.com", 4), ("cnbc.com", 4),
    ("reddit.com", 5), ("twitter.com", 5), ("x.com", 5), ("stocktwits.com", 5), ("medium.com", 5), ("substack.com", 5),
)
PROVIDER_TIERS = {"sec_edgar": 1, "sec_xbrl": 1, "fred": 2, "alpha_vantage": 3, "polygon": 3, "alpha_vantage_news": 4, "gdelt": 5}


@dataclass(frozen=True)
class SourceAssessment:
    tier: int
    description: str
    may_support_factual_claim: bool
    reason: str


def classify_source(url_or_provider: str) -> SourceAssessment:
    key = url_or_provider.strip().lower()
    tier = PROVIDER_TIERS.get(key)
    if tier is None:
        host = urllib.parse.urlsplit(key if "//" in key else f"//{key}").netloc or key
        tier = next((t for dom, t in _RULES if host == dom or host.endswith("." + dom)), 9)
    ok = tier <= 4
    reason = "authoritative enough to support a factual claim" if ok else "tier 5/unclassified: may be cited as commentary or sentiment only, never as sole support for a fact"
    return SourceAssessment(tier, TIERS[tier], ok, reason)


def prefer_higher_tier(a: str, b: str) -> str:
    """When two sources disagree on a fact, the more authoritative one is preferred; equal tiers stay in conflict."""
    ta, tb = classify_source(a).tier, classify_source(b).tier
    return a if ta < tb else b if tb < ta else "CONFLICT"


POLICY = (
    "Use only public pages and licensed APIs.", "Respect robots.txt and rate limits; stop on refusal.",
    "Never bypass paywalls, logins, CAPTCHAs or provider licensing terms.", "Store metadata, short excerpts and hashes; not whole copyrighted articles.",
    "Social media and forums are sentiment context only.", "Higher-tier sources win conflicts; equal-tier disagreements are reported as conflicts.",
)
