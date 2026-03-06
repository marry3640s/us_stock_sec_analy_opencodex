from __future__ import annotations

import argparse
import html
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

SUPPORTED_FORMS = ("10-K", "10-Q", "6-K", "20-F")
TEXT_EXTENSIONS = {".txt", ".html", ".htm", ".xml", ".xhtml"}
DATE_IN_FILENAME_PATTERN = re.compile(r"(\d{4}-\d{2}-\d{2})")

_PLAIN_TEXT_CACHE: dict[int, tuple[int, str]] = {}
_TABLE_ROWS_CACHE: dict[int, tuple[int, list[tuple[str, str]]]] = {}
_CACHE_LIMIT = 256

XBRL_TAG_PATTERNS = {
    "revenue": [
        r"<us-gaap:Revenues[^>]*>([^<]+)</us-gaap:Revenues>",
        r"<us-gaap:SalesRevenueNet[^>]*>([^<]+)</us-gaap:SalesRevenueNet>",
        r"<us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax[^>]*>([^<]+)</us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax>",
    ],
    "net_income": [r"<us-gaap:NetIncomeLoss[^>]*>([^<]+)</us-gaap:NetIncomeLoss>"],
    "operating_income": [
        r"<us-gaap:OperatingIncomeLoss[^>]*>([^<]+)</us-gaap:OperatingIncomeLoss>"
    ],
    "total_assets": [r"<us-gaap:Assets[^>]*>([^<]+)</us-gaap:Assets>"],
    "total_liabilities": [r"<us-gaap:Liabilities[^>]*>([^<]+)</us-gaap:Liabilities>"],
    "shares_outstanding": [
        r"<dei:EntityCommonStockSharesOutstanding[^>]*>([^<]+)</dei:EntityCommonStockSharesOutstanding>",
        r"<us-gaap:CommonStockSharesOutstanding[^>]*>([^<]+)</us-gaap:CommonStockSharesOutstanding>",
    ],
}

TEXT_LABEL_PATTERNS = {
    "revenue": [
        r"(?:total\s+)?revenue[s]?\s*[:\-]?\s*\$?\s*\(?([0-9][0-9,\.\s]*)\)?",
        r"net\s+sales\s*[:\-]?\s*\$?\s*\(?([0-9][0-9,\.\s]*)\)?",
    ],
    "net_income": [
        r"net\s+income(?:\s+\(loss\))?\s*[:\-]?\s*\$?\s*\(?([0-9][0-9,\.\s]*)\)?",
        r"net\s+earnings\s*[:\-]?\s*\$?\s*\(?([0-9][0-9,\.\s]*)\)?",
    ],
    "operating_income": [
        r"operating\s+income(?:\s+\(loss\))?\s*[:\-]?\s*\$?\s*\(?([0-9][0-9,\.\s]*)\)?",
    ],
    "total_assets": [r"total\s+assets\s*[:\-]?\s*\$?\s*\(?([0-9][0-9,\.\s]*)\)?"],
    "total_liabilities": [
        r"total\s+liabilities\s*[:\-]?\s*\$?\s*\(?([0-9][0-9,\.\s]*)\)?"
    ],
    "shares_outstanding": [
        r"shares\s+outstanding\s*[:\-]?\s*\(?([0-9][0-9,\.\s]*)\)?",
        r"common\s+shares\s+outstanding\s*[:\-]?\s*\(?([0-9][0-9,\.\s]*)\)?",
    ],
}

FORM_PATTERN = re.compile(r"\bFORM\s+(10-K|10-Q|6-K|20-F)\b", re.IGNORECASE)
IX_NONFRACTION_PATTERN = r"<ix:nonFraction\b([^>]*)>([^<]+)</ix:nonFraction>"
IX_NONNUMERIC_PATTERN = r"<ix:nonNumeric\b([^>]*)>(.*?)</ix:nonNumeric>"

METRIC_TAGS = {
    "revenue": [
        "us-gaap:Revenues",
        "us-gaap:SalesRevenueNet",
        "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
    ],
    "cogs": ["us-gaap:CostOfGoodsAndServicesSold", "us-gaap:CostOfRevenue"],
    "gross_profit": ["us-gaap:GrossProfit"],
    "operating_income": ["us-gaap:OperatingIncomeLoss"],
    "research_and_development": ["us-gaap:ResearchAndDevelopmentExpense"],
    "selling_and_marketing": ["us-gaap:SellingAndMarketingExpense"],
    "general_and_administrative": ["us-gaap:GeneralAndAdministrativeExpense"],
    "sga": ["us-gaap:SellingGeneralAndAdministrativeExpense"],
    "pretax_income": [
        "us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
    ],
    "tax_expense": ["us-gaap:IncomeTaxExpenseBenefit"],
    "net_income": ["us-gaap:NetIncomeLoss"],
    "eps_basic": ["us-gaap:EarningsPerShareBasic"],
    "eps_diluted": ["us-gaap:EarningsPerShareDiluted"],
    "assets": ["us-gaap:Assets"],
    "assets_current": ["us-gaap:AssetsCurrent"],
    "liabilities": ["us-gaap:Liabilities"],
    "liabilities_current": ["us-gaap:LiabilitiesCurrent"],
    "equity": ["us-gaap:StockholdersEquity"],
    "cash": ["us-gaap:CashAndCashEquivalentsAtCarryingValue", "us-gaap:Cash"],
    "short_term_investments": [
        "us-gaap:ShortTermInvestments",
        "us-gaap:MarketableSecuritiesCurrent",
        "us-gaap:DebtSecuritiesHeldToMaturityAmortizedCostAfterAllowanceForCreditLossCurrent",
    ],
    "accounts_receivable": ["us-gaap:AccountsReceivableNetCurrent"],
    "accounts_payable": ["us-gaap:AccountsPayableCurrent"],
    "deferred_revenue": ["us-gaap:ContractWithCustomerLiabilityCurrent"],
    "retained_earnings": ["us-gaap:RetainedEarningsAccumulatedDeficit"],
    "operating_cash_flow": ["us-gaap:NetCashProvidedByUsedInOperatingActivities"],
    "investing_cash_flow": ["us-gaap:NetCashProvidedByUsedInInvestingActivities"],
    "financing_cash_flow": ["us-gaap:NetCashProvidedByUsedInFinancingActivities"],
    "depreciation_and_amortization": ["us-gaap:DepreciationDepletionAndAmortization"],
    "share_based_compensation": ["us-gaap:ShareBasedCompensation"],
    "capex": ["us-gaap:PaymentsToAcquirePropertyPlantAndEquipment"],
    "shares_outstanding": [
        "dei:EntityCommonStockSharesOutstanding",
        "us-gaap:CommonStockSharesOutstanding",
    ],
    "weighted_avg_shares_basic": ["us-gaap:WeightedAverageNumberOfSharesOutstandingBasic"],
    "weighted_avg_shares_diluted": [
        "us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding"
    ],
}


@dataclass
class FilingSummary:
    file_path: str
    ticker: str | None
    company_name: str | None
    form_type: str
    filing_date: str | None = None
    period_end_date: str | None = None
    currency_unit: str | None = None
    revenue: float | None = None
    cogs: float | None = None
    gross_profit: float | None = None
    research_and_development: float | None = None
    selling_and_marketing: float | None = None
    general_and_administrative: float | None = None
    sga: float | None = None
    pretax_income: float | None = None
    tax_expense: float | None = None
    net_income: float | None = None
    operating_income: float | None = None
    ebitda: float | None = None
    eps_basic: float | None = None
    eps_diluted: float | None = None
    total_assets: float | None = None
    assets_current: float | None = None
    total_liabilities: float | None = None
    liabilities_current: float | None = None
    equity: float | None = None
    cash: float | None = None
    short_term_investments: float | None = None
    accounts_receivable: float | None = None
    accounts_payable: float | None = None
    deferred_revenue: float | None = None
    retained_earnings: float | None = None
    operating_cash_flow: float | None = None
    investing_cash_flow: float | None = None
    financing_cash_flow: float | None = None
    free_cash_flow: float | None = None
    depreciation_and_amortization: float | None = None
    share_based_compensation: float | None = None
    capex: float | None = None
    shares_outstanding: float | None = None
    ordinary_shares_per_ads: float | None = None
    shares_outstanding_ads_equivalent: float | None = None
    weighted_avg_shares_basic: float | None = None
    weighted_avg_shares_diluted: float | None = None


def _normalize_number(raw: str) -> float | None:
    value = raw.strip().replace(",", "").replace(" ", "")
    if not value:
        return None
    negative = value.startswith("(") and value.endswith(")")
    value = value.strip("()$")
    try:
        number = float(value)
    except ValueError:
        return None
    return -number if negative else number


def detect_form_type(path: Path, content: str) -> str | None:
    upper_name = path.name.upper()
    for form in SUPPORTED_FORMS:
        if form in upper_name:
            return form
    match = FORM_PATTERN.search(content)
    return match.group(1).upper() if match else None


def _extract_first_match(content: str, patterns: Iterable[str]) -> float | None:
    for pattern in patterns:
        match = re.search(pattern, content, flags=re.IGNORECASE | re.DOTALL)
        if match:
            number = _normalize_number(match.group(1))
            if number is not None:
                return number
    return None


def _extract_ix_metric(content: str, xbrl_name: str) -> float | None:
    for attrs, raw_value in re.findall(
        IX_NONFRACTION_PATTERN, content, flags=re.IGNORECASE | re.DOTALL
    ):
        name_match = re.search(r'\bname="([^"]+)"', attrs, flags=re.IGNORECASE)
        if not name_match or name_match.group(1).lower() != xbrl_name.lower():
            continue
        number = _normalize_number(raw_value)
        if number is None:
            continue
        scale_match = re.search(r'\bscale="(-?\d+)"', attrs, flags=re.IGNORECASE)
        sign_match = re.search(r'\bsign="-"', attrs, flags=re.IGNORECASE)
        if scale_match:
            number *= 10 ** int(scale_match.group(1))
        if sign_match:
            number *= -1
        return number
    return None


def _parse_context_date(value: str | None) -> int:
    if not value:
        return -1
    try:
        return datetime.strptime(value, "%Y-%m-%d").toordinal()
    except ValueError:
        return -1


def _extract_ix_context_info(content: str) -> dict[str, dict[str, int | bool]]:
    context_map: dict[str, dict[str, int | bool]] = {}
    for ctx_id, body in re.findall(
        r'<xbrli:context\s+id="([^"]+)"[^>]*>(.*?)</xbrli:context>',
        content,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        has_segment = bool(re.search(r"<xbrli:segment\b", body, flags=re.IGNORECASE))
        instant_match = re.search(r"<xbrli:instant>([^<]+)</xbrli:instant>", body, flags=re.IGNORECASE)
        end_match = re.search(r"<xbrli:endDate>([^<]+)</xbrli:endDate>", body, flags=re.IGNORECASE)
        start_match = re.search(r"<xbrli:startDate>([^<]+)</xbrli:startDate>", body, flags=re.IGNORECASE)
        context_map[ctx_id] = {
            "has_segment": has_segment,
            "has_instant": instant_match is not None,
            "has_duration": end_match is not None and start_match is not None,
            "duration_days": (
                _parse_context_date(end_match.group(1)) - _parse_context_date(start_match.group(1))
                if end_match is not None and start_match is not None
                else -1
            ),
            "date_rank": max(
                _parse_context_date(instant_match.group(1) if instant_match else None),
                _parse_context_date(end_match.group(1) if end_match else None),
            ),
        }
    return context_map


def _extract_ix_metric_best(
    content: str,
    xbrl_name: str,
    preferred_period: str | None = None,
    duration_expectation: str | None = None,
) -> float | None:
    context_map = _extract_ix_context_info(content)
    candidates: list[tuple[tuple[int, int, int, int], float]] = []
    for attrs, raw_value in re.findall(
        IX_NONFRACTION_PATTERN, content, flags=re.IGNORECASE | re.DOTALL
    ):
        name_match = re.search(r'\bname="([^"]+)"', attrs, flags=re.IGNORECASE)
        if not name_match or name_match.group(1).lower() != xbrl_name.lower():
            continue
        number = _normalize_number(raw_value)
        if number is None:
            continue
        scale_match = re.search(r'\bscale="(-?\d+)"', attrs, flags=re.IGNORECASE)
        sign_match = re.search(r'\bsign="-"', attrs, flags=re.IGNORECASE)
        if scale_match:
            number *= 10 ** int(scale_match.group(1))
        if sign_match:
            number *= -1

        context_ref_match = re.search(r'\bcontextRef="([^"]+)"', attrs, flags=re.IGNORECASE)
        context_info = context_map.get(context_ref_match.group(1), {}) if context_ref_match else {}
        has_segment = bool(context_info.get("has_segment", False))
        has_duration = bool(context_info.get("has_duration", False))
        has_instant = bool(context_info.get("has_instant", False))
        duration_days = int(context_info.get("duration_days", -1))
        date_rank = int(context_info.get("date_rank", -1))
        period_score = 0
        if preferred_period == "duration":
            period_score = 1 if has_duration else 0
        elif preferred_period == "instant":
            period_score = 1 if has_instant else 0

        duration_score = 0
        if preferred_period == "duration" and has_duration:
            if duration_expectation == "annual":
                if duration_days < 300:
                    continue
                if duration_days >= 300:
                    duration_score = 2
                elif duration_days >= 150:
                    duration_score = 1
            elif duration_expectation == "quarterly":
                if 70 <= duration_days <= 120:
                    duration_score = 2
                elif 50 <= duration_days <= 150:
                    duration_score = 1

        score = (1 if not has_segment else 0, period_score, duration_score, date_rank)
        candidates.append((score, number))

    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


def _extract_ix_non_numeric(content: str, xbrl_name: str) -> str | None:
    for attrs, raw_value in re.findall(
        IX_NONNUMERIC_PATTERN, content, flags=re.IGNORECASE | re.DOTALL
    ):
        name_match = re.search(r'\bname="([^"]+)"', attrs, flags=re.IGNORECASE)
        if not name_match or name_match.group(1).lower() != xbrl_name.lower():
            continue
        text = re.sub(r"<[^>]+>", "", raw_value)
        text = html.unescape(text).replace("\xa0", " ").strip()
        if text:
            return text
    return None


def _extract_ix_metrics(content: str, form_type: str | None = None) -> dict[str, float | None]:
    instant_keys = {
        "assets",
        "assets_current",
        "liabilities",
        "liabilities_current",
        "equity",
        "cash",
        "short_term_investments",
        "accounts_receivable",
        "accounts_payable",
        "deferred_revenue",
        "retained_earnings",
        "shares_outstanding",
    }
    metrics: dict[str, float | None] = {}
    duration_expectation = None
    if form_type in {"10-K", "20-F"}:
        duration_expectation = "annual"
    elif form_type in {"10-Q", "6-K"}:
        duration_expectation = "quarterly"
    for key, names in METRIC_TAGS.items():
        value = None
        preferred_period = "instant" if key in instant_keys else "duration"
        for name in names:
            value = _extract_ix_metric_best(
                content,
                name,
                preferred_period=preferred_period,
                duration_expectation=duration_expectation,
            )
            if value is not None:
                break
        metrics[key] = value
    return metrics


def extract_metrics(content: str, form_type: str | None = None) -> dict[str, float | None]:
    metrics: dict[str, float | None] = {}
    if form_type not in {"10-K", "20-F"}:
        for key, patterns in XBRL_TAG_PATTERNS.items():
            metrics[key] = _extract_first_match(content, patterns)
    ix_metrics = _extract_ix_metrics(content, form_type=form_type)
    for key, value in ix_metrics.items():
        if value is not None:
            metrics[key] = value
    if form_type not in {"10-K", "20-F"}:
        for key, patterns in TEXT_LABEL_PATTERNS.items():
            if metrics.get(key) is None:
                metrics[key] = _extract_first_match(content, patterns)
    return metrics


def _format_date_string(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = value.strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            parsed = datetime.strptime(cleaned, fmt)
            return parsed.strftime("%B %d, %Y")
        except ValueError:
            continue
    return cleaned


def _to_plain_text(content: str) -> str:
    key = id(content)
    cached = _PLAIN_TEXT_CACHE.get(key)
    if cached and cached[0] == len(content):
        return cached[1]
    text = re.sub(r"<[^>]+>", " ", content)
    text = html.unescape(text).replace("\xa0", " ")
    plain = re.sub(r"\s+", " ", text).strip()
    if len(_PLAIN_TEXT_CACHE) >= _CACHE_LIMIT:
        _PLAIN_TEXT_CACHE.clear()
    _PLAIN_TEXT_CACHE[key] = (len(content), plain)
    return plain


def _get_table_rows(content: str) -> list[tuple[str, str]]:
    key = id(content)
    cached = _TABLE_ROWS_CACHE.get(key)
    if cached and cached[0] == len(content):
        return cached[1]
    rows: list[tuple[str, str]] = []
    for row in re.findall(r"<tr[^>]*>(?:(?!</tr>).)*?</tr>", content, flags=re.IGNORECASE | re.DOTALL):
        row_plain = re.sub(r"<[^>]+>", " ", row)
        row_plain = html.unescape(row_plain).replace("\xa0", " ")
        row_plain = re.sub(r"\s+", " ", row_plain).strip()
        rows.append((row, row_plain))
    if len(_TABLE_ROWS_CACHE) >= _CACHE_LIMIT:
        _TABLE_ROWS_CACHE.clear()
    _TABLE_ROWS_CACHE[key] = (len(content), rows)
    return rows


def _extract_company_name_fallback(content: str) -> str | None:
    header_match = re.search(r"COMPANY CONFORMED NAME:\s*([^\n\r<]+)", content, re.IGNORECASE)
    if not header_match:
        return None
    return header_match.group(1).strip()


def _extract_currency_unit(content: str) -> str | None:
    plain = _to_plain_text(content)
    currency = None
    if re.search(r"\brenminbi\b|\bRMB\b", plain, flags=re.IGNORECASE):
        currency = "RMB"
    elif re.search(r"\bBrazilian reais\b|\bBrazilian real\b|\bR\$", plain, flags=re.IGNORECASE):
        currency = "BRL"
    elif re.search(r"\bU\.?S\.?\s*dollars?\b|\bUS\$\b|\bUSD\b", plain, flags=re.IGNORECASE):
        currency = "USD"

    scale = None
    if re.search(r"\bin thousands\b", plain, flags=re.IGNORECASE):
        scale = "thousands"
    elif re.search(r"\bin millions\b", plain, flags=re.IGNORECASE):
        scale = "millions"

    if currency and scale:
        return f"{currency}, {scale}"
    if currency:
        return currency
    return None


def _extract_period_end_fallback(content: str) -> str | None:
    normalized = html.unescape(content).replace("\xa0", " ")
    match = re.search(r"ended\s+([A-Za-z]+\s+\d{1,2},\s+\d{4})", normalized, re.IGNORECASE)
    if not match:
        return None
    return _format_date_string(match.group(1))


def _extract_usd_million_from_narrative(content: str, lead_pattern: str) -> float | None:
    normalized = html.unescape(content).replace("\xa0", " ")
    pattern = rf"{lead_pattern}.*?\(US\$\s*([0-9]+(?:\.[0-9]+)?)\s*million\)"
    match = re.search(pattern, normalized, flags=re.IGNORECASE | re.DOTALL)
    if not match:
        return None
    return float(match.group(1)) * 1_000_000


def _extract_dollar_million_from_narrative(content: str, lead_pattern: str) -> float | None:
    normalized = html.unescape(content).replace("\xa0", " ")
    pattern = rf"{lead_pattern}.*?\$\s*([0-9]+(?:\.[0-9]+)?)\s*million"
    match = re.search(pattern, normalized, flags=re.IGNORECASE | re.DOTALL)
    if not match:
        return None
    return float(match.group(1)) * 1_000_000


def _extract_rmb_million_from_narrative(content: str, lead_pattern: str) -> float | None:
    plain = _to_plain_text(content)
    pattern = rf"{lead_pattern}.*?RMB\s*([0-9][0-9,\s]*(?:\.[0-9]+)?)\s*million"
    match = re.search(pattern, plain, flags=re.IGNORECASE)
    if not match:
        return None
    raw = re.sub(r"[,\s]", "", match.group(1))
    try:
        return float(raw) * 1_000_000
    except ValueError:
        return None


def _extract_rmb_million_with_verb(content: str, lead_pattern: str) -> float | None:
    plain = _to_plain_text(content)
    pattern = rf"{lead_pattern}\s+(?:was|were)\s+RMB\s*([0-9][0-9,\s]*(?:\.[0-9]+)?)\s*million"
    match = re.search(pattern, plain, flags=re.IGNORECASE)
    if not match:
        return None
    raw = re.sub(r"[,\s]", "", match.group(1))
    try:
        return float(raw) * 1_000_000
    except ValueError:
        return None


def _extract_weighted_avg_shares_from_plain(content: str) -> tuple[float | None, float | None]:
    plain = _to_plain_text(content)
    pattern = (
        r"Weighted-average number of ordinary shares outstanding \(in thousands\)\s*:"
        r"\s*-?\s*Basic\s*([0-9,]+).*?-?\s*Diluted\s*([0-9,]+)"
    )
    match = re.search(pattern, plain, flags=re.IGNORECASE)
    if not match:
        return None, None
    try:
        basic = float(match.group(1).replace(",", "")) * 1_000.0
        diluted = float(match.group(2).replace(",", "")) * 1_000.0
        return basic, diluted
    except ValueError:
        return None, None


def _extract_weighted_avg_ordinary_from_plain(content: str) -> tuple[float | None, float | None]:
    plain = _to_plain_text(content)
    pattern = (
        r"Weighted average shares used in calculating net income per ordinary share"
        r"\s+Basic\s+([0-9,]+)\s+([0-9,]+)"
        r".*?\s+Diluted\s+([0-9,]+)\s+([0-9,]+)"
    )
    match = re.search(pattern, plain, flags=re.IGNORECASE)
    if not match:
        return None, None
    try:
        # Prefer the current-period (2025) value, which is typically the second number.
        basic = float(match.group(2).replace(",", ""))
        diluted = float(match.group(4).replace(",", ""))
        return basic, diluted
    except ValueError:
        return None, None


def _extract_table_label_value(content: str, label: str, value_scale: float = 1.0) -> float | None:
    label_pattern = re.escape(label).replace(r"\ ", r"\s+")
    label_re = re.compile(label_pattern, flags=re.IGNORECASE)
    for row, row_plain_for_filter in _get_table_rows(content):
        if not label_re.search(row_plain_for_filter):
            continue

        # In "amounts in thousands" filings, avoid narrative lines such as "RMB xxx million".
        if value_scale >= 1_000 and re.search(r"\bmillion\b", row_plain_for_filter, flags=re.IGNORECASE):
            continue

        aligned_cells = re.findall(
            r"<(?:td|p|div)[^>]*text-align:\s*right[^>]*>(.*?)</(?:td|p|div)>",
            row,
            flags=re.IGNORECASE | re.DOTALL,
        )

        numeric_tokens: list[str] = []
        for cell in aligned_cells:
            plain = re.sub(r"<[^>]+>", " ", cell)
            plain = html.unescape(plain).replace("\xa0", " ")
            plain = re.sub(r"\s+", " ", plain).strip()
            numeric_tokens.extend(re.findall(r"\(?-?\d[\d,]*(?:\.\d+)?\s*\)?", plain))

        # Fallback for filings whose right alignment is on nested tags or absent from td.
        if not numeric_tokens:
            numeric_tokens = re.findall(r"\(?-?\d[\d,]*(?:\.\d+)?\s*\)?", row_plain_for_filter)

        if not numeric_tokens:
            continue

        if len(numeric_tokens) >= 3:
            has_large = any(len(re.sub(r"[^0-9]", "", token)) >= 4 for token in numeric_tokens)
            if has_large:
                numeric_tokens = [
                    token
                    for token in numeric_tokens
                    if len(re.sub(r"[^0-9]", "", token)) >= 4
                ]
                if not numeric_tokens:
                    continue

        if len(numeric_tokens) >= 2:
            first_digits = re.sub(r"[^0-9]", "", numeric_tokens[0])
            has_real_number_after = any(
                ("," in token or "." in token or len(re.sub(r"[^0-9]", "", token)) >= 4)
                for token in numeric_tokens[1:]
            )
            if first_digits and len(first_digits) <= 2 and has_real_number_after:
                numeric_tokens = numeric_tokens[1:]
                if not numeric_tokens:
                    continue

        selected = numeric_tokens[0].strip()
        selected_compact = re.sub(r"\s+", "", selected)
        selected_commas = re.sub(r"[^0-9,\.]", "", selected_compact)
        negative = (selected_compact.startswith("(") and selected_compact.endswith(")")) or bool(
            selected_commas
            and re.search(rf"\(\s*{re.escape(selected_commas)}\s*\)", row_plain_for_filter)
        )
        raw = re.sub(r"[^0-9.]", "", selected)
        if not raw:
            continue
        try:
            value = float(raw) * value_scale
            return -value if negative else value
        except ValueError:
            continue
    return None


def _extract_first_table_value(
    content: str, labels: Iterable[str], value_scale: float = 1.0
) -> float | None:
    for label in labels:
        value = _extract_table_label_value(content, label, value_scale=value_scale)
        if value is not None:
            return value
    return None


def _extract_share_based_compensation_breakdown(content: str, value_scale: float = 1.0) -> float | None:
    section_match = re.search(
        r"Total share-based compensation expenses included in:.*?</TABLE>",
        content,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not section_match:
        return None
    section = section_match.group(0)
    parts = [
        _extract_table_label_value(section, "Cost of revenues", value_scale=value_scale),
        _extract_table_label_value(section, "Research and development expenses", value_scale=value_scale),
        _extract_table_label_value(section, "Sales and marketing expenses", value_scale=value_scale),
        _extract_table_label_value(section, "General and administrative expenses", value_scale=value_scale),
    ]
    valid_parts = [x for x in parts if x is not None]
    if not valid_parts:
        return None
    return sum(valid_parts)


def _extract_non_xbrl_metrics(content: str) -> dict[str, float | None]:
    is_thousands = bool(re.search(r"\bin thousands\b", content, flags=re.IGNORECASE))
    is_millions = bool(re.search(r"\bin millions\b", content, flags=re.IGNORECASE))
    if is_thousands:
        scale = 1_000.0
    elif is_millions:
        scale = 1_000_000.0
    else:
        scale = 1.0
    eps_basic = None
    eps_diluted = None
    normalized = html.unescape(content).replace("\xa0", " ")
    plain_text = _to_plain_text(content)
    eps_match = re.search(
        r"Basic\s+and\s+diluted\s+net\s+income\s+per\s+ADS\s+were\s+RMB[0-9\.\s]+\(\s*US\$\s*([0-9]+(?:\.[0-9]+)?)\s*\)\s+and\s+RMB[0-9\.\s]+\(\s*US\$\s*([0-9]+(?:\.[0-9]+)?)\s*\)",
        normalized,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if eps_match:
        eps_basic = float(eps_match.group(1))
        eps_diluted = float(eps_match.group(2))
    eps_ads_match = re.search(
        r"Basic earnings per ADS\s+was\s+RMB\s*([0-9]+(?:\.[0-9]+)?)\s*\(US\$\s*[0-9]+(?:\.[0-9]+)?\)\s*and\s+diluted earnings per ADS\s+was\s+RMB\s*([0-9]+(?:\.[0-9]+)?)",
        plain_text,
        flags=re.IGNORECASE,
    )
    if eps_ads_match:
        eps_basic = float(eps_ads_match.group(1))
        eps_diluted = float(eps_ads_match.group(2))
    eps_fully_diluted_ads_match = re.search(
        r"net income per fully diluted (?:American depositary share|ADS).*?\swas\s+RMB\s*([0-9]+(?:\.[0-9]+)?)",
        plain_text,
        flags=re.IGNORECASE,
    )
    if eps_fully_diluted_ads_match and eps_diluted is None:
        eps_diluted = float(eps_fully_diluted_ads_match.group(1))

    metrics = {
        "revenue": _extract_rmb_million_with_verb(content, r"Total net revenue")
        or _extract_rmb_million_with_verb(content, r"Total revenues")
        or _extract_rmb_million_from_narrative(content, r"Total revenues")
        or _extract_rmb_million_from_narrative(content, r"Total net revenue")
        or _extract_rmb_million_from_narrative(content, r"Revenues were")
        or _extract_usd_million_from_narrative(content, r"Revenues were RMB")
        or _extract_usd_million_from_narrative(content, r"Revenue in [0-9]{4} was")
        or _extract_dollar_million_from_narrative(content, r"Revenue in [0-9]{4} was")
        or _extract_first_table_value(
            content,
            [
                "Total revenues",
                "Total revenue and income",
                "Revenue from transaction activities and other services",
                "Total Revenue",
            ],
            value_scale=scale,
        ),
        "cogs": _extract_rmb_million_from_narrative(content, r"Total costs of revenues")
        or _extract_rmb_million_with_verb(content, r"Total operating costs and expenses")
        or _extract_rmb_million_with_verb(content, r"Total costs and expenses")
        or _extract_usd_million_from_narrative(content, r"Cost of revenues was RMB")
        or _extract_first_table_value(
            content,
            [
                "Cost of revenue",
                "Cost of revenues",
                "Costs of revenues",
                "Cost of Revenue",
                "Cost of services",
                "Transactions costs",
                "Total costs and expenses",
            ],
            value_scale=scale,
        ),
        "gross_profit": _extract_usd_million_from_narrative(content, r"Gross profit was RMB")
        or _extract_first_table_value(content, ["Gross profit", "Gross Profit"], value_scale=scale),
        "operating_income": _extract_rmb_million_with_verb(content, r"Income from operations")
        or _extract_rmb_million_from_narrative(content, r"Operating profit")
        or _extract_usd_million_from_narrative(content, r"Operating income was RMB")
        or _extract_first_table_value(
            content, ["Operating income", "Income from operations", "Operating profit"], value_scale=scale
        ),
        "pretax_income": _extract_rmb_million_with_verb(content, r"Income before income tax expense")
        or _extract_first_table_value(
            content,
            [
                "Income before income taxes",
                "Income (loss) before taxes on income",
                "Profit before income taxes",
                "Profit before income tax and share of results of equity investees",
                "Income before income tax expense",
            ],
            value_scale=scale,
        ),
        "tax_expense": _extract_rmb_million_with_verb(content, r"(?<!before\s)Income tax expense")
        or _extract_first_table_value(
            content,
            [
                "Income tax expenses",
                "Income tax and social contribution expense",
                "Income tax and social contribution expenses",
                "Tax benefit (taxes on income)",
                "Taxes on income (tax benefit)",
                "Income taxes expense",
                "Total tax expense",
            ],
            value_scale=scale,
        ),
        "net_income": _extract_rmb_million_from_narrative(content, r"Net income attributable to ordinary shareholders")
        or _extract_rmb_million_from_narrative(content, r"Net income")
        or _extract_usd_million_from_narrative(content, r"Net income was RMB")
        or _extract_first_table_value(
            content,
            ["Net income attributable to ordinary shareholders", "Net income", "Net income for the period"],
            value_scale=scale,
        ),
        "eps_basic": eps_basic,
        "eps_diluted": eps_diluted,
        "research_and_development": _extract_rmb_million_from_narrative(content, r"Research and development expenses")
        or _extract_usd_million_from_narrative(
            content, r"Research and development expenses were RMB"
        )
        or _extract_first_table_value(content, ["Research and development"], value_scale=scale),
        "selling_and_marketing": _extract_rmb_million_from_narrative(content, r"Sales and marketing expenses")
        or _extract_usd_million_from_narrative(
            content, r"Sales and marketing expenses were RMB"
        )
        or _extract_first_table_value(content, ["Sales and marketing", "Selling expenses"], value_scale=scale),
        "general_and_administrative": _extract_rmb_million_from_narrative(content, r"General and administrative expenses")
        or _extract_usd_million_from_narrative(
            content, r"General and administrative expenses were RMB"
        )
        or _extract_first_table_value(content, ["General and administrative", "Administrative expenses"], value_scale=scale),
        "deferred_revenue": _extract_usd_million_from_narrative(
            content, r"Deferred revenue and customer advances were RMB"
        )
        or _extract_first_table_value(
            content, ["Deferred revenue", "Customer advances and deferred revenues"], value_scale=scale
        ),
        "cash": _extract_first_table_value(
            content, ["Cash and cash equivalents", "Cash and cash equivalents at the end of period"], value_scale=scale
        ),
        "short_term_investments": _extract_first_table_value(
            content,
            ["Short-term investments", "Short-term investment", "Short term investments", "Financial investments"],
            value_scale=scale,
        ),
        "assets_current": _extract_first_table_value(
            content, ["Total current assets"], value_scale=scale
        ),
        "liabilities_current": _extract_table_label_value(
            content, "Total current liabilities", value_scale=scale
        ),
        "accounts_receivable": _extract_first_table_value(
            content, ["Total accounts receivable"], value_scale=scale
        )
        or _extract_table_label_value(content, "Accounts receivable, net", value_scale=scale)
        or _extract_first_table_value(
            content,
            ["Accounts receivable", "Accounts receivables", "Receivables from online payment platforms"],
            value_scale=scale,
        )
        or _extract_first_table_value(content, ["Other receivables"], value_scale=scale),
        "accounts_payable": _extract_first_table_value(
            content,
            [
                "Accounts payable",
                "Trade payables",
                "Payable to merchants",
                "Payable to investors of the consolidated trusts-current",
            ],
            value_scale=scale,
        ),
        "total_assets": _extract_first_table_value(content, ["Total assets"], value_scale=scale),
        "total_liabilities": _extract_first_table_value(content, ["Total liabilities"], value_scale=scale),
        "equity": _extract_first_table_value(
            content, ["Total shareholders", "Total shareholders' equity", "Total equity"], value_scale=scale
        ),
        "retained_earnings": _extract_table_label_value(
            content, "Retained earnings (accumulated deficit)", value_scale=scale
        )
        or _extract_table_label_value(content, "Retained earnings", value_scale=scale),
        "share_based_compensation": _extract_table_label_value(
            content, "Share-based compensation expenses", value_scale=scale
        )
        or _extract_table_label_value(
            content, "Total share-based compensation expenses included in:", value_scale=scale
        )
        or _extract_first_table_value(
            content, ["Share based long term incentive plan (LTIP)", "Share-based long-term incentive plan (LTIP)"], value_scale=scale
        )
        or _extract_share_based_compensation_breakdown(content, value_scale=scale)
        or _extract_first_table_value(content, ["Share-based compensation"], value_scale=scale),
        "operating_cash_flow": _extract_first_table_value(
            content,
            [
                "Net cash provided by operating activities",
                "Net cash provided by (used in) operating activities",
                "Net cash used in operating activities",
                "Net cash generated from operating activities",
            ],
            value_scale=scale,
        ),
        "investing_cash_flow": _extract_first_table_value(
            content,
            ["Net cash provided by (used in) investing activities", "Net cash used in investing activities"],
            value_scale=scale,
        ),
        "financing_cash_flow": _extract_first_table_value(
            content,
            [
                "Net cash (used in) financing activities",
                "Net cash provided by financing activities",
                "Net cash provided by (used in) financing activities",
                "Net cash generated from financing activities",
                "Net cash (used in) provided by financing activities",
            ],
            value_scale=scale,
        ),
        "depreciation_and_amortization": _extract_first_table_value(
            content, ["Depreciation and amortization"], value_scale=scale
        ),
        "capex": _extract_first_table_value(
            content, ["Purchase of property and equipment", "Purchases of property and equipment"], value_scale=scale
        ),
        "weighted_avg_shares_basic": _extract_first_table_value(
            content,
            [
                "Basic weighted average ordinary shares",
                "Weighted average number of ordinary shares - basic",
                "Weighted average number of outstanding common shares (thousands)",
                "Weighted average number of outstanding shares",
                "Denominator of basic EPS from continuing and discontinued operations",
            ],
            value_scale=1.0,
        ),
        "weighted_avg_shares_diluted": _extract_first_table_value(
            content,
            [
                "Diluted weighted average ordinary shares",
                "Weighted average number of ordinary shares - diluted",
                "Weighted average number of common shares for diluted earnings per share (thousands)",
                "Denominator of diluted EPS from continuing and discontinued operations",
            ],
            value_scale=1.0,
        ),
    }
    if metrics["eps_basic"] is None:
        metrics["eps_basic"] = _extract_first_table_value(
            content,
            [
                "Basic net income per share attributable to ordinary shareholders",
                "Non-GAAP basic net income per share attributable to ordinary shareholders",
                "Basic earnings per common share - R$",
                "Basic earnings per share - R$",
                "Basic earnings per ADS",
                "Basic earnings per share for the year attributable to controlling shareholders",
                "Basic earnings per share from continuing operations - R$",
            ],
            value_scale=1.0,
        )
    if metrics["eps_diluted"] is None:
        metrics["eps_diluted"] = _extract_first_table_value(
            content,
            [
                "Diluted net income per share attributable to ordinary shareholders",
                "Non-GAAP diluted net income per share attributable to ordinary shareholders",
                "Diluted earnings per common share - R$",
                "Diluted earnings per share - R$",
                "Diluted earnings per ADS",
                "Net income per ADS attributable to ordinary shareholders of Qfin Holdings, Inc. - diluted",
                "Diluted earnings per share for the year attributable to controlling shareholders",
                "Diluted earnings per share from continuing operations - R$",
            ],
            value_scale=1.0,
        )
    if metrics["weighted_avg_shares_basic"] is None or metrics["weighted_avg_shares_diluted"] is None:
        basic_plain, diluted_plain = _extract_weighted_avg_shares_from_plain(content)
        if metrics["weighted_avg_shares_basic"] is None:
            metrics["weighted_avg_shares_basic"] = basic_plain
        if metrics["weighted_avg_shares_diluted"] is None:
            metrics["weighted_avg_shares_diluted"] = diluted_plain
    if metrics["weighted_avg_shares_basic"] is None or metrics["weighted_avg_shares_diluted"] is None:
        basic_ord, diluted_ord = _extract_weighted_avg_ordinary_from_plain(content)
        if metrics["weighted_avg_shares_basic"] is None:
            metrics["weighted_avg_shares_basic"] = basic_ord
        if metrics["weighted_avg_shares_diluted"] is None:
            metrics["weighted_avg_shares_diluted"] = diluted_ord
    return metrics


def _extract_shares_outstanding_fallback(
    content: str, period_end_date: str | None = None
) -> float | None:
    normalized = html.unescape(content).replace("\xa0", " ")
    plain = _to_plain_text(content)
    a_matches = re.findall(
        r"Class\s*A\s*shares\s*issued\s*and\s*([0-9,]+)\s*outstanding\s*as\s*of\s*([A-Za-z]+\s+\d{1,2},\s*\d{4})",
        normalized,
        flags=re.IGNORECASE,
    )
    b_matches = re.findall(
        r"Class\s*B[^;]*?\s*issued\s*and\s*outstanding\s*as\s*of\s*([A-Za-z]+\s+\d{1,2},\s*\d{4})",
        normalized,
        flags=re.IGNORECASE,
    )
    b_count_match = re.search(
        r"([0-9,]+)\s*Class\s*B\s*ordinary\s*shares\s*issued\s*and\s*outstanding",
        normalized,
        flags=re.IGNORECASE,
    )
    generic_date_matches = re.findall(
        r"([A-Za-z]+\s+\d{1,2},\s*\d{4})\s+shares\s+outstanding\s+([0-9,]+)",
        normalized,
        flags=re.IGNORECASE,
    )
    if not generic_date_matches:
        generic_date_matches = re.findall(
            r"Ordinary\s+shares\s+outstanding\s+as\s+of\s+([A-Za-z]+\s+\d{1,2},\s*\d{4})\s+was\s+([0-9,]+)",
            normalized,
            flags=re.IGNORECASE,
        )
    if not generic_date_matches:
        generic_date_matches = re.findall(
            r"([A-Za-z]+\s+\d{1,2},\s*\d{4})\s+shares\s+outstanding\s+([0-9,]+)",
            plain,
            flags=re.IGNORECASE,
        )
    if not generic_date_matches:
        generic_date_matches = re.findall(
            r"Ordinary\s+shares\s+outstanding\s+as\s+of\s+([A-Za-z]+\s+\d{1,2},\s*\d{4})\s+was\s+([0-9,]+)",
            plain,
            flags=re.IGNORECASE,
        )
    generic_matches = re.findall(
        r"([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{6,})\s+shares\s+outstanding",
        normalized,
        flags=re.IGNORECASE,
    )
    if not generic_matches:
        generic_matches = re.findall(
            r"([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{6,})\s+shares\s+outstanding",
            plain,
            flags=re.IGNORECASE,
        )

    b_count = None
    if b_count_match:
        try:
            b_count = float(b_count_match.group(1).replace(",", ""))
        except ValueError:
            b_count = None

    target_date = period_end_date.strip() if period_end_date else None

    if target_date:
        for generic_date, generic_count_raw in generic_date_matches:
            if _format_date_string(generic_date.strip()) != target_date:
                continue
            try:
                return float(generic_count_raw.replace(",", ""))
            except ValueError:
                continue

    if not a_matches:
        if generic_matches:
            try:
                return float(generic_matches[-1].replace(",", ""))
            except ValueError:
                return None
        return None

    for a_count_raw, a_date in a_matches:
        a_date_fmt = _format_date_string(a_date.strip())
        if target_date and a_date_fmt != target_date:
            continue
        try:
            a_count = float(a_count_raw.replace(",", ""))
        except ValueError:
            continue
        if b_count is not None:
            return a_count + b_count
        return a_count

    if target_date:
        return None
    try:
        latest_a = float(a_matches[-1][0].replace(",", ""))
    except ValueError:
        return None
    return latest_a + b_count if b_count is not None else latest_a


def _parse_number_token(token: str) -> float | None:
    cleaned = token.strip().lower().replace(",", "")
    try:
        return float(cleaned)
    except ValueError:
        pass
    word_map = {
        "one": 1.0,
        "two": 2.0,
        "three": 3.0,
        "four": 4.0,
        "five": 5.0,
        "six": 6.0,
        "seven": 7.0,
        "eight": 8.0,
        "nine": 9.0,
        "ten": 10.0,
        "eleven": 11.0,
        "twelve": 12.0,
    }
    return word_map.get(cleaned)


def _extract_ads_ratio_fallback(content: str) -> float | None:
    plain = _to_plain_text(content)
    patterns = [
        r"(?:each|one|1)\s+ADS\s+represents\s+([a-z0-9\.,-]+)\s+(?:class\s+[a-z]\s+)?ordinary\s+shares?",
        r"(?:each|one|1)\s+American\s+depositary\s+share\s+represents\s+([a-z0-9\.,-]+)\s+(?:class\s+[a-z]\s+)?ordinary\s+shares?",
        r"([a-z0-9\.,-]+)\s+ordinary\s+shares?\s+equals?\s+(?:one|1)\s+ADS",
    ]
    for pattern in patterns:
        match = re.search(pattern, plain, flags=re.IGNORECASE)
        if not match:
            continue
        ratio = _parse_number_token(match.group(1))
        if ratio and ratio > 0:
            return ratio

    # Infer ADS ratio from per-share disclosures when explicit text is absent.
    pair_match = re.search(
        r"Net income per ordinary share.*?Basic\s+([0-9]+(?:\.[0-9]+)?)\s+([0-9]+(?:\.[0-9]+)?)"
        r".*?Net income per ADS.*?Basic\s+([0-9]+(?:\.[0-9]+)?)\s+([0-9]+(?:\.[0-9]+)?)",
        plain,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if pair_match:
        try:
            ordinary_basic = float(pair_match.group(2))
            ads_basic = float(pair_match.group(4))
            if ordinary_basic > 0:
                inferred = ads_basic / ordinary_basic
                rounded = round(inferred)
                if rounded > 0 and abs(inferred - rounded) <= 0.1:
                    return float(rounded)
        except ValueError:
            pass
    return None


def _extract_date_from_filename(path: Path) -> str | None:
    match = DATE_IN_FILENAME_PATTERN.search(path.name)
    if not match:
        return None
    return _format_date_string(match.group(1))


def parse_filing(path: Path) -> FilingSummary | None:
    if path.suffix.lower() not in TEXT_EXTENSIONS:
        return None
    try:
        content = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    form_type = detect_form_type(path, content)
    if not form_type:
        return None
    metrics = extract_metrics(content, form_type=form_type)
    fallback_metrics = _extract_non_xbrl_metrics(content)
    annual_fallback_keys = {
        "total_assets",
        "assets_current",
        "total_liabilities",
        "liabilities_current",
        "equity",
        "cash",
        "short_term_investments",
        "accounts_receivable",
        "accounts_payable",
        "deferred_revenue",
        "retained_earnings",
        "shares_outstanding",
    }
    for key, value in fallback_metrics.items():
        if form_type in {"10-K", "20-F"} and key not in annual_fallback_keys:
            continue
        if metrics.get(key) is None:
            metrics[key] = value
    assets_value = metrics.pop("assets", None)
    liabilities_value = metrics.pop("liabilities", None)
    if assets_value is not None:
        metrics["total_assets"] = assets_value
    if liabilities_value is not None:
        metrics["total_liabilities"] = liabilities_value
    # Some filings expose a noisy equity tag; use accounting identity when materially inconsistent.
    if (
        metrics.get("total_assets") is not None
        and metrics.get("total_liabilities") is not None
    ):
        derived_equity = metrics["total_assets"] - metrics["total_liabilities"]
        reported_equity = metrics.get("equity")
        if reported_equity is None:
            metrics["equity"] = derived_equity
        else:
            denom = max(abs(derived_equity), 1.0)
            if abs(derived_equity - reported_equity) / denom > 0.5:
                metrics["equity"] = derived_equity
    if metrics.get("ebitda") is None:
        op = metrics.get("operating_income")
        da = metrics.get("depreciation_and_amortization")
        if op is not None and da is not None:
            metrics["ebitda"] = op + da
    for expense_key in ("cogs", "selling_and_marketing", "general_and_administrative"):
        val = metrics.get(expense_key)
        if val is not None and val < 0:
            metrics[expense_key] = abs(val)
    if metrics.get("gross_profit") is None:
        revenue = metrics.get("revenue")
        cogs = metrics.get("cogs")
        if revenue is not None and cogs is not None:
            metrics["gross_profit"] = revenue - cogs
    if metrics.get("sga") is None:
        sm = metrics.get("selling_and_marketing")
        ga = metrics.get("general_and_administrative")
        if sm is not None and ga is not None:
            metrics["sga"] = sm + ga
    if metrics.get("eps_basic") is None and metrics.get("eps_diluted") is not None:
        metrics["eps_basic"] = metrics["eps_diluted"]
    if (
        metrics.get("weighted_avg_shares_basic") is None
        and metrics.get("weighted_avg_shares_diluted") is not None
    ):
        metrics["weighted_avg_shares_basic"] = metrics["weighted_avg_shares_diluted"]
    if metrics.get("free_cash_flow") is None:
        op_cf = metrics.get("operating_cash_flow")
        capex = metrics.get("capex")
        if op_cf is not None and capex is not None:
            metrics["free_cash_flow"] = op_cf - abs(capex)

    ticker = _extract_ix_non_numeric(content, "dei:TradingSymbol") or path.parent.name.upper()
    company_name = _extract_ix_non_numeric(content, "dei:EntityRegistrantName")
    if not company_name:
        company_name = _extract_company_name_fallback(content)
    period_end = _format_date_string(_extract_ix_non_numeric(content, "dei:DocumentPeriodEndDate"))
    if not period_end:
        period_end = _extract_period_end_fallback(content)
    if metrics.get("shares_outstanding") is None:
        metrics["shares_outstanding"] = _extract_shares_outstanding_fallback(
            content, period_end_date=period_end
        )
    if metrics.get("shares_outstanding") is None:
        weighted_basic = metrics.get("weighted_avg_shares_basic")
        if weighted_basic is not None:
            metrics["shares_outstanding"] = weighted_basic
    ads_ratio = _extract_ads_ratio_fallback(content)
    shares_ads_eq = None
    if ads_ratio and metrics.get("shares_outstanding") is not None:
        shares_ads_eq = metrics["shares_outstanding"] / ads_ratio
    filing_date = _extract_date_from_filename(path)
    currency_unit = _extract_currency_unit(content)

    return FilingSummary(
        file_path=str(path),
        ticker=ticker,
        company_name=company_name,
        form_type=form_type,
        filing_date=filing_date,
        period_end_date=period_end,
        currency_unit=currency_unit,
        ordinary_shares_per_ads=ads_ratio,
        shares_outstanding_ads_equivalent=shares_ads_eq,
        **metrics,
    )


def _iter_filings(directory: Path) -> Iterable[FilingSummary]:
    for path in directory.rglob("*"):
        if path.is_file():
            summary = parse_filing(path)
            if summary:
                yield summary


def scan_directory(directory: Path) -> list[FilingSummary]:
    return list(_iter_filings(directory))
    return summaries


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read SEC 10-K/10-Q/6-K/20-F filings and extract financial/share metrics."
    )
    parser.add_argument(
        "--dir",
        default=".",
        help="Directory to scan recursively (default: current directory).",
    )
    parser.add_argument(
        "--output",
        default="sec_filing_summary.json",
        help="Output JSON file path (default: sec_filing_summary.json).",
    )
    parser.add_argument(
        "--format",
        choices=("json", "text", "both"),
        default="both",
        help="Output mode: json, text, or both (default: both).",
    )
    return parser


def _format_money(value: float | None) -> str:
    if value is None:
        return "---"
    sign = "-" if value < 0 else ""
    abs_value = abs(value)
    if abs_value >= 1_000_000_000:
        return f"{sign}${abs_value / 1_000_000_000:.1f}B"
    if abs_value >= 1_000_000:
        return f"{sign}${abs_value / 1_000_000:.1f}M"
    if abs_value >= 1_000:
        return f"{sign}${abs_value / 1_000:.1f}K"
    return f"{sign}${abs_value:.2f}"


def _format_number(value: float | None) -> str:
    if value is None:
        return "---"
    sign = "-" if value < 0 else ""
    abs_value = abs(value)
    if abs_value >= 1_000_000_000:
        return f"{sign}{abs_value / 1_000_000_000:.2f}B"
    if abs_value >= 1_000_000:
        return f"{sign}{abs_value / 1_000_000:.2f}M"
    if abs_value >= 1_000:
        return f"{sign}{abs_value / 1_000:.2f}K"
    return f"{sign}{abs_value:.2f}"


def _format_pct(numerator: float | None, denominator: float | None) -> str:
    if numerator is None or denominator in (None, 0):
        return "---"
    return f"{(numerator / denominator) * 100:.1f}%"


def _format_ratio(a: float | None, b: float | None) -> str:
    if a is None or b in (None, 0):
        return "---"
    return f"{a / b:.2f}"


def _format_eps(value: float | None) -> str:
    if value is None:
        return "---"
    return f"{value:.2f}"


def _quad_line(
    label_1: str,
    value_1: str,
    label_2: str,
    value_2: str,
    label_3: str,
    value_3: str,
    label_4: str,
    value_4: str,
) -> str:
    return (
        f"|  {label_1:<10}{value_1:>11}  {label_2:<10}{value_2:>11}  "
        f"{label_3:<10}{value_3:>11}  {label_4:<10}{value_4:>11}"
    )


def format_filing_report(item: FilingSummary) -> str:
    date_text = item.filing_date or "---"
    period_text = item.period_end_date or "---"
    header = f"+-- {item.ticker or '---'} -- {item.form_type} -- {item.company_name or '---'}"
    shares_value = _format_number(item.shares_outstanding_ads_equivalent or item.shares_outstanding)
    gross_pct = _format_pct(item.gross_profit, item.revenue)
    op_pct = _format_pct(item.operating_income, item.revenue)
    net_pct = _format_pct(item.net_income, item.revenue)
    ebitda_pct = _format_pct(item.ebitda, item.revenue)
    ato = _format_ratio(item.revenue, item.total_assets)

    lines = [
        header,
        f"|  Date: {date_text}  |  Period: {period_text}  |  {(item.currency_unit or '---')}(dom)",
        _quad_line(
            "Revenue:",
            _format_money(item.revenue),
            "COGS:",
            _format_money(item.cogs),
            "Gross:",
            _format_money(item.gross_profit),
            "OpInc:",
            _format_money(item.operating_income),
        ),
        _quad_line(
            "R&D:",
            _format_money(item.research_and_development),
            "S&M:",
            _format_money(item.selling_and_marketing),
            "G&A:",
            _format_money(item.general_and_administrative),
            "SGA:",
            _format_money(item.sga),
        ),
        _quad_line(
            "PreTax:",
            _format_money(item.pretax_income),
            "Tax:",
            _format_money(item.tax_expense),
            "Net:",
            _format_money(item.net_income),
            "EBITDA:",
            _format_money(item.ebitda),
        ),
        f"|  EPS: {_format_eps(item.eps_basic)} / {_format_eps(item.eps_diluted)}  IntInc: ---",
        _quad_line("Assets:", _format_money(item.total_assets), "CurAst:", _format_money(item.assets_current), "Liab:", _format_money(item.total_liabilities), "CurLiab:", _format_money(item.liabilities_current)),
        _quad_line(
            "Equity:",
            _format_money(item.equity),
            "Cash:",
            _format_money(item.cash),
            "STInv:",
            _format_money(item.short_term_investments),
            "Goodwill:",
            "---",
        ),
        _quad_line(
            "AR:",
            _format_money(item.accounts_receivable),
            "AP:",
            _format_money(item.accounts_payable),
            "DefRev:",
            _format_money(item.deferred_revenue),
            "RetEarn:",
            _format_money(item.retained_earnings),
        ),
        _quad_line(
            "OpCF:",
            _format_money(item.operating_cash_flow),
            "InvCF:",
            _format_money(item.investing_cash_flow),
            "FinCF:",
            _format_money(item.financing_cash_flow),
            "FCF:",
            _format_money(item.free_cash_flow),
        ),
        _quad_line(
            "D&A:",
            _format_money(item.depreciation_and_amortization),
            "SBC:",
            _format_money(item.share_based_compensation),
            "CapEx:",
            _format_money(item.capex),
            "Acq:",
            "---",
        ),
        _quad_line("Shares:", shares_value, "WtdAvg:", _format_number(item.weighted_avg_shares_basic), "Diluted:", _format_number(item.weighted_avg_shares_diluted), "", ""),
        f"|  Gross: {gross_pct:>7}  Op: {op_pct:>7}  Net: {net_pct:>7}  EBITDA: {ebitda_pct:>7}",
        _quad_line(
            "ROE:",
            _format_pct(item.net_income, item.equity),
            "ROA:",
            _format_pct(item.net_income, item.total_assets),
            "Cur:",
            _format_ratio(item.assets_current, item.liabilities_current),
            "D/E:",
            _format_ratio(item.total_liabilities, item.equity),
        ),
        f"|  ATO: {ato}",
        "+---------------------------------------------------------------------------------------------",
    ]
    return "\n".join(lines)


def main() -> None:
    args = build_parser().parse_args()
    target_dir = Path(args.dir).resolve()
    summaries: list[FilingSummary] = []
    stream_text = args.format in {"text", "both"}
    need_json = args.format in {"json", "both"}

    for item in _iter_filings(target_dir):
        summaries.append(item)
        if stream_text:
            print(format_filing_report(item), flush=True)

    if need_json:
        output_path = Path(args.output).resolve()
        output_path.write_text(
            json.dumps([asdict(item) for item in summaries], indent=2), encoding="utf-8"
        )
        print(f"Parsed {len(summaries)} filing(s). Output: {output_path}")
    else:
        print(f"Parsed {len(summaries)} filing(s).")


if __name__ == "__main__":
    main()
