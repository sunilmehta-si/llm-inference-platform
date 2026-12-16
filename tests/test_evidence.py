"""The measured numbers in the documents are the ones in the raw reports."""

from pathlib import Path

from scripts.report import recorded, table

ROOT = Path(__file__).resolve().parents[1]


def test_the_published_table_is_generated_from_the_raw_reports():
    assert table(recorded()) in (ROOT / "benchmarks/README.md").read_text()


def test_the_readme_quotes_the_raw_reports():
    readme = " ".join((ROOT / "README.md").read_text().split())
    one, four = (report["summary"] for report in recorded())
    done = one["successful_requests"] + four["successful_requests"]
    assert f"**{done}/24 measured requests**" in readme
    for summary, level in ((one, 1), (four, 4)):
        rate = summary["aggregate_output_tokens_per_second"]
        assert f"**{rate:.2f} tokens/s at concurrency {level}**" in readme


def test_each_summary_follows_from_its_requests():
    for report in recorded():
        counts = [r["completion_tokens"] for r in report["requests"]]
        rate = sum(counts) / report["summary"]["wall_seconds"]
        assert abs(rate - report["summary"]["aggregate_output_tokens_per_second"]) < 1e-9
