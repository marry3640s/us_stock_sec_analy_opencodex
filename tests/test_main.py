from pathlib import Path

from src.main import detect_form_type, extract_metrics, parse_filing, scan_directory


def test_detect_form_type_from_content() -> None:
    content = "Some header\nFORM 10-Q\nrest"
    assert detect_form_type(Path("random.txt"), content) == "10-Q"


def test_extract_metrics_from_xbrl() -> None:
    content = """
    <us-gaap:Revenues contextRef="c1">123456</us-gaap:Revenues>
    <us-gaap:NetIncomeLoss contextRef="c1">3456</us-gaap:NetIncomeLoss>
    <dei:EntityCommonStockSharesOutstanding contextRef="c2">998877</dei:EntityCommonStockSharesOutstanding>
    """
    metrics = extract_metrics(content)
    assert metrics["revenue"] == 123456.0
    assert metrics["net_income"] == 3456.0
    assert metrics["shares_outstanding"] == 998877.0


def test_extract_metrics_from_inline_xbrl_ix_nonfraction() -> None:
    content = """
    <ix:nonFraction name="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax" scale="6">113,743</ix:nonFraction>
    <ix:nonFraction name="us-gaap:NetIncomeLoss" scale="6">42,097</ix:nonFraction>
    <ix:nonFraction name="us-gaap:OperatingIncomeLoss" scale="6">50,852</ix:nonFraction>
    <ix:nonFraction name="us-gaap:Assets" scale="6">379,297</ix:nonFraction>
    <ix:nonFraction name="us-gaap:Liabilities" scale="6">291,107</ix:nonFraction>
    <ix:nonFraction name="dei:EntityCommonStockSharesOutstanding" scale="0">14,681,140,000</ix:nonFraction>
    """
    metrics = extract_metrics(content)
    assert metrics["revenue"] == 113743000000.0
    assert metrics["net_income"] == 42097000000.0
    assert metrics["operating_income"] == 50852000000.0
    assert metrics["total_assets"] == 379297000000.0
    assert metrics["total_liabilities"] == 291107000000.0
    assert metrics["shares_outstanding"] == 14681140000.0


def test_parse_and_scan_directory(tmp_path: Path) -> None:
    filing_file = tmp_path / "sample_10k.txt"
    filing_file.write_text(
        "FORM 10-K\nTotal Revenue: 1,500,000\nNet Income: 100,000\nShares Outstanding: 4,200,000",
        encoding="utf-8",
    )
    non_filing = tmp_path / "notes.txt"
    non_filing.write_text("hello", encoding="utf-8")

    parsed = parse_filing(filing_file)
    assert parsed is not None
    assert parsed.form_type == "10-K"
    assert parsed.revenue == 1500000.0
    assert parsed.shares_outstanding == 4200000.0

    all_results = scan_directory(tmp_path)
    assert len(all_results) == 1
    assert all_results[0].file_path == str(filing_file)


def test_parse_ads_ratio_and_ads_equivalent_shares(tmp_path: Path) -> None:
    filing_file = tmp_path / "ih_6k.txt"
    filing_file.write_text(
        "\n".join(
            [
                "FORM 6-K",
                "COMPANY CONFORMED NAME: iHuman Inc.",
                "third quarter ended September 30, 2025",
                "125,122,382 Class A shares issued and 111,480,772 outstanding as of September 30, 2025;",
                "144,000,000 Class B ordinary shares issued and outstanding as of September 30, 2025;",
                "Each ADS represents five Class A ordinary shares.",
            ]
        ),
        encoding="utf-8",
    )
    parsed = parse_filing(filing_file)
    assert parsed is not None
    assert parsed.shares_outstanding == 255480772.0
    assert parsed.ordinary_shares_per_ads == 5.0
    assert parsed.shares_outstanding_ads_equivalent == 51096154.4
