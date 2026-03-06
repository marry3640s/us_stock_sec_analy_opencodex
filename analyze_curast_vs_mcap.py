from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import urllib.request
import urllib.error
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ibkr_tws_interface import IBKRTWSClient

YAHOO_QUOTE_ENDPOINT = "https://query1.finance.yahoo.com/v7/finance/quote"
STOOQ_QUOTE_ENDPOINT = "https://stooq.com/q/l/"
_FX_CACHE: dict[str, float] = {"USD": 1.0}


@dataclass
class Candidate:
    ticker: str
    company_name: str
    currency_unit: str | None
    assets_current: float
    total_liabilities: float
    shares_outstanding: float
    shares_used_for_mcap: float
    fx_to_usd: float
    price: float
    market_cap: float
    surplus: float
    surplus_pct_of_mcap: float


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _chunked(items: list[str], size: int) -> list[list[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _parse_currency_code(currency_unit: str | None) -> str:
    if not currency_unit:
        return "USD"
    upper = currency_unit.upper()
    if upper.startswith("RMB"):
        return "CNY"
    if upper.startswith("BRL"):
        return "BRL"
    if upper.startswith("HKD"):
        return "HKD"
    if upper.startswith("USD"):
        return "USD"
    return "USD"


def fetch_prices(tickers: list[str]) -> dict[str, float]:
    prices: dict[str, float] = {}
    if not tickers:
        return prices

    for batch in _chunked(sorted(set(tickers)), 50):
        query = urllib.parse.urlencode({"symbols": ",".join(batch)})
        url = f"{YAHOO_QUOTE_ENDPOINT}?{query}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:  # nosec B310
                payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
        except (urllib.error.URLError, TimeoutError, ValueError):
            continue
        results = payload.get("quoteResponse", {}).get("result", [])
        for item in results:
            ticker = item.get("symbol")
            px = _as_float(item.get("regularMarketPrice"))
            if ticker and px and px > 0:
                prices[ticker.upper()] = px

    unresolved = [t for t in sorted(set(tickers)) if t.upper() not in prices]
    for ticker in unresolved:
        # Stooq symbol style for US listings: <ticker>.us
        q = urllib.parse.urlencode({"s": f"{ticker.lower()}.us", "i": "d"})
        url = f"{STOOQ_QUOTE_ENDPOINT}?{q}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Accept": "text/plain,*/*",
            },
        )
        try:
            raw = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", errors="ignore").strip()
        except (urllib.error.URLError, TimeoutError, ValueError):
            continue
        # CSV line: SYMBOL,DATE,TIME,OPEN,HIGH,LOW,CLOSE,VOLUME,
        parts = [p.strip() for p in raw.split(",")]
        if len(parts) < 7:
            continue
        close_px = _as_float(parts[6])
        if close_px and close_px > 0:
            prices[ticker.upper()] = close_px
    return prices


def fetch_fx_to_usd(currency_codes: list[str]) -> dict[str, float]:
    """
    Return map like {"USD":1.0, "CNY": 1/USDCNY, "BRL": 1/USDBRL}.
    Values mean: 1 unit of local currency = ? USD.
    """
    need = sorted({c for c in currency_codes if c and c not in _FX_CACHE})
    for code in need:
        pair = f"usd{code.lower()}"
        url = f"{STOOQ_QUOTE_ENDPOINT}?{urllib.parse.urlencode({'s': pair, 'i': 'd'})}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Accept": "text/plain,*/*",
            },
        )
        try:
            raw = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", errors="ignore").strip()
            parts = [p.strip() for p in raw.split(",")]
            # CLOSE in col 7: USDXXX close (local currency per 1 USD)
            usd_to_local = _as_float(parts[6]) if len(parts) >= 7 else None
            if usd_to_local and usd_to_local > 0:
                _FX_CACHE[code] = 1.0 / usd_to_local
        except (urllib.error.URLError, TimeoutError, ValueError, IndexError):
            continue
    return {code: _FX_CACHE[code] for code in set(currency_codes) if code in _FX_CACHE} | {"USD": 1.0}


def build_candidates(
    records: list[dict[str, Any]], prices: dict[str, float], fx_to_usd: dict[str, float]
) -> tuple[list[Candidate], dict[str, Any]]:
    out: list[Candidate] = []
    stats = {
        "condition_matched": 0,
        "missing_shares": 0,
        "missing_price": 0,
        "missing_fx": 0,
        "missing_price_tickers": set(),
    }
    for r in records:
        ticker = (r.get("ticker") or "").upper().strip()
        if not ticker:
            continue
        cur_ast = _as_float(r.get("assets_current"))
        liab = _as_float(r.get("total_liabilities"))
        shares = _as_float(r.get("shares_outstanding"))
        shares_ads_eq = _as_float(r.get("shares_outstanding_ads_equivalent"))
        ordinary_per_ads = _as_float(r.get("ordinary_shares_per_ads"))
        if cur_ast is None or liab is None:
            continue
        if cur_ast <= liab:
            continue
        stats["condition_matched"] += 1
        shares_used = shares_ads_eq
        if shares_used is None and shares is not None and ordinary_per_ads and ordinary_per_ads > 0:
            shares_used = shares / ordinary_per_ads
        if shares_used is None:
            shares_used = shares
        if shares_used is None:
            stats["missing_shares"] += 1
            continue

        ccy = _parse_currency_code(r.get("currency_unit"))
        local_to_usd = fx_to_usd.get(ccy)
        if local_to_usd is None:
            stats["missing_fx"] += 1
            continue

        cur_ast_usd = cur_ast * local_to_usd
        liab_usd = liab * local_to_usd
        surplus_usd = cur_ast_usd - liab_usd

        price = prices.get(ticker)
        if price is None:
            stats["missing_price"] += 1
            stats["missing_price_tickers"].add(ticker)
            continue

        market_cap = shares_used * price
        if market_cap <= 0:
            continue
        pct = surplus_usd / market_cap * 100.0

        out.append(
            Candidate(
                ticker=ticker,
                company_name=(r.get("company_name") or "").strip(),
                currency_unit=r.get("currency_unit"),
                assets_current=cur_ast_usd,
                total_liabilities=liab_usd,
                shares_outstanding=shares,
                shares_used_for_mcap=shares_used,
                fx_to_usd=local_to_usd,
                price=price,
                market_cap=market_cap,
                surplus=surplus_usd,
                surplus_pct_of_mcap=pct,
            )
        )
    out.sort(key=lambda x: x.surplus_pct_of_mcap, reverse=True)
    return out, stats


def fmt_money(value: float) -> str:
    sign = "-" if value < 0 else ""
    v = abs(value)
    if v >= 1_000_000_000:
        return f"{sign}${v / 1_000_000_000:.2f}B"
    if v >= 1_000_000:
        return f"{sign}${v / 1_000_000:.2f}M"
    if v >= 1_000:
        return f"{sign}${v / 1_000:.2f}K"
    return f"{sign}${v:.2f}"


def fmt_number(value: float) -> str:
    if value >= 1_000_000_000:
        return f"{value / 1_000_000_000:.2f}B"
    if value >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if value >= 1_000:
        return f"{value / 1_000:.2f}K"
    return f"{value:.2f}"


def write_report(
    candidates: list[Candidate],
    output_path: Path,
    source_path: Path,
    stats: dict[str, Any],
    resolved_prices: int,
) -> None:
    lines: list[str] = []

    if not candidates:
        lines.append("No records matched the condition with available shares and market price.")
        missing = sorted(stats.get("missing_price_tickers", []))
        if missing:
            lines.append(f"Tickers missing price ({len(missing)}): {', '.join(missing)}")
    else:
        lines.append(
            "Ticker | Price | SharesUsed | FX(local->USD) | MktCap | CurAst(USD) | Liab(USD) | CurAst-Liab | (CurAst-Liab)/MktCap"
        )
        lines.append("-" * 152)
        for c in candidates:
            lines.append(
                f"{c.ticker:<6} | "
                f"${c.price:>8.2f} | "
                f"{fmt_number(c.shares_used_for_mcap):>9} | "
                f"{c.fx_to_usd:>13.6f} | "
                f"{fmt_money(c.market_cap):>9} | "
                f"{fmt_money(c.assets_current):>9} | "
                f"{fmt_money(c.total_liabilities):>9} | "
                f"{fmt_money(c.surplus):>11} | "
                f"{c.surplus_pct_of_mcap:>8.2f}%"
            )

    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=(
            "Analyze sec_filing_summary.json with condition assets_current > total_liabilities "
            "and compute surplus as a percentage of market cap."
        )
    )
    p.add_argument(
        "--input",
        default="sec_filing_summary.json",
        help="Path to sec_filing_summary.json (default: sec_filing_summary.json)",
    )
    p.add_argument(
        "--output",
        default="curast_liab_vs_mcap_report.txt",
        help="Path to output txt report (default: curast_liab_vs_mcap_report.txt)",
    )
    p.add_argument(
        "--price-provider",
        choices=("ibkr-tws", "auto"),
        default="ibkr-tws",
        help="Price source: ibkr-tws (TWS Socket API, default) or auto (Yahoo+Stooq).",
    )
    p.add_argument(
        "--ibkr-host",
        default="127.0.0.1",
        help="IBKR TWS/Gateway host (used when --price-provider ibkr-tws).",
    )
    p.add_argument(
        "--ibkr-port",
        type=int,
        default=4001,
        help="IBKR TWS/Gateway socket port (used when --price-provider ibkr-tws).",
    )
    p.add_argument(
        "--ibkr-client-id",
        type=int,
        default=121,
        help="IBKR TWS/Gateway API client id (used when --price-provider ibkr-tws).",
    )
    p.add_argument(
        "--ibkr-timeout",
        type=float,
        default=8.0,
        help="IBKR TWS/Gateway price snapshot wait timeout in seconds.",
    )
    p.add_argument(
        "--ibkr-workers",
        type=int,
        default=4,
        help="IBKR TWS parallel worker count for price fetching.",
    )
    p.add_argument(
        "--ibkr-batch-size",
        type=int,
        default=80,
        help="Tickers per IBKR worker batch.",
    )
    return p.parse_args()


def main() -> int:
    args = parse_args()
    input_path = Path(args.input)
    output_path = Path(args.output)

    if not input_path.exists():
        print(f"Input file not found: {input_path}", file=sys.stderr)
        return 1

    records = json.loads(input_path.read_text(encoding="utf-8"))
    tickers = [(r.get("ticker") or "").upper().strip() for r in records if r.get("ticker")]
    currency_codes = [_parse_currency_code(r.get("currency_unit")) for r in records]
    price_source_used = "auto"
    if args.price_provider == "ibkr-tws":
        print(
            f"Price provider requested: ibkr-tws ({args.ibkr_host}:{args.ibkr_port}, "
            f"client_id={args.ibkr_client_id}, workers={args.ibkr_workers}, batch={args.ibkr_batch_size})"
        )
        prices = IBKRTWSClient(
            host=args.ibkr_host,
            port=args.ibkr_port,
            client_id=args.ibkr_client_id,
            timeout=args.ibkr_timeout,
            workers=args.ibkr_workers,
            batch_size=args.ibkr_batch_size,
        ).fetch_prices(tickers)
        if not prices:
            print(
                "Warning: IBKR TWS price fetch returned no data; falling back to Yahoo+Stooq.",
                file=sys.stderr,
            )
            prices = fetch_prices(tickers)
            price_source_used = "auto-fallback"
        else:
            price_source_used = "ibkr-tws"
    else:
        print("Price provider requested: auto (Yahoo+Stooq)")
        prices = fetch_prices(tickers)
        price_source_used = "auto"
    fx_to_usd = fetch_fx_to_usd(currency_codes)
    candidates, stats = build_candidates(records, prices, fx_to_usd)
    write_report(candidates, output_path, input_path, stats, len(prices))

    print(f"Analyzed {len(records)} record(s).")
    print(f"Price source used: {price_source_used}")
    print(f"Resolved {len(prices)} market price(s).")
    print(f"Resolved FX rate(s): {len(fx_to_usd)}")
    print(f"Matched {len(candidates)} record(s).")
    print(f"Output: {output_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
