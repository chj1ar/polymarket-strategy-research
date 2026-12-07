"""Check the original paper orders against cached US transaction prints."""

from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path

import duckdb


ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT.parents[1] / "outputs"


def load(name):
    return json.loads((OUTPUT / f"intraday-temperature-{name}.json").read_text())


def totals(orders):
    return {
        "orders": len(orders),
        "dates": len({date for date, _ in orders}),
        "wins": sum(order["won"] for _, order in orders),
        "pnl": round(sum(order["pnl"] for _, order in orders), 2),
        "pnl_with_one_cent_slippage": round(
            sum(order["stressed"] for _, order in orders), 2
        ),
    }


def audit(connection, rows, receipts, days):
    results = {}
    for variant in ("weather_order", "climate_order"):
        orders = [(row, row[variant]) for row in rows if row[variant]["status"] == "paper"]
        coverage = Counter()
        covered, supported, timely, wider = [], [], [], []
        for row, order in orders:
            day = datetime.fromtimestamp(order["at"], tz=timezone.utc).date().isoformat()
            if day not in days:
                coverage["missing_date"] += 1
                continue
            seen, quantity, wide_quantity = connection.execute(
                """
                select count(*),
                    coalesce(sum(quantity) filter (where ts <= ? + 120), 0),
                    coalesce(sum(quantity), 0)
                from (
                    select ts, case
                        when ts between ? and ? + 300
                        and (case when ? = 'yes' then price else 1 - price end) <= ? + 1e-8
                        then quantity else 0 end as quantity
                    from read_parquet(?) where symbol = ?
                )
                """,
                [order["at"], order["at"], order["at"], order["side"],
                 order["limit"], str(days[day]), order["slug"]],
            ).fetchone()
            item = (row["date"], order)
            covered.append(item)
            coverage["symbol_has_daily_prints" if seen else "symbol_has_no_daily_prints"] += 1
            if wide_quantity >= 10:
                wider.append(item)
            if quantity >= 10:
                supported.append(item)
                if receipts.get((row["station"], row["date"])) == "received":
                    timely.append(item)
        results[variant] = {
            "paper": totals([(row["date"], order) for row, order in orders]),
            "tape_coverage": dict(coverage),
            "all_paper_orders_on_cached_dates": totals(covered),
            "ten_printed_at_limit_or_better_within_120s": totals(supported),
            "ten_printed_at_limit_or_better_within_300s": totals(wider),
            "ten_within_120s_and_latest_report_receipt_verified": (
                totals(timely) if receipts else None
            ),
        }
    return results


def main():
    days = {path.stem: path for path in (ROOT / "tape").glob("*.parquet")}
    receipts = {(row["station"], row["date"]): row["reason"] for row in load("receipts")}
    with duckdb.connect() as connection:
        runs = {
            name: audit(
                connection, load(name)["rows"],
                receipts if name == "fast-observations" else {}, days,
            )
            for name in ("test", "fast-observations", "noon")
        }
    output = {
        "method": "Count public US trade volume from the paper fill's later quote time, "
        "at the original limit or better, on the original contract. Trade direction, "
        "queue position and executable size at entry are unknown. P&L is the original "
        "paper P&L on qualifying orders. Source is the locally cached mirror.",
        "cached_dates": sorted(days),
        "runs": runs,
    }
    (OUTPUT / "intraday-temperature-cached-execution-audit.json").write_text(
        json.dumps(output, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
