# SEC Filing Reader

读取目录内的 SEC `10-K / 10-Q / 6-K / 20-F` 文件，提取常见财务指标和股本（shares outstanding）。

## 快速开始

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .[dev]
python -m src.main --dir ./data --output ./sec_filing_summary.json
python -m src.main --dir ./data --format text
pytest
```

## 输出字段

- `file_path`
- `form_type`
- `revenue`
- `net_income`
- `operating_income`
- `total_assets`
- `total_liabilities`
- `shares_outstanding`
