"""Preserved dated research/report recipe."""
from __future__ import annotations


from market_analysis.reports.recipe_replay import replay_job


@replay_job('alpha-2026-11-07', 'output/runs/investment-research/alpha_2026-11-07')
def main(work):
    from market_analysis.paths import PROJECT_DIR, REPOSITORY_DIR
    import re, json, hashlib, subprocess, concurrent.futures

    ROOT = REPOSITORY_DIR
    OUT = work
    roots = [
        "tech_investment_tweets",
        "tech_investment_2_tweets",
        "macro_investment_tweets",
        "general_substack",
        "Citrini_substack",
        "Gaetano_substack",
        "feedly",
        "lok_patreon",
        "SemiAnalysis_substack",
        "reddit",
    ]
    from market_analysis.utils import external_program

    PD = external_program("pdftotext")
    files = [p for d in roots for p in (ROOT / d).rglob("*") if p.suffix in [".md", ".pdf"]]
    files += list((ROOT / "other").glob("*.md"))[:0]
    files += [
        ROOT / "other" / n
        for n in [
            "AhJu trading course.md",
            "Trade Like a Stock Market Wizard.md",
            "Wyckoff-accumulation-phases.md",
        ]
    ]
    files += [ROOT / "宇十一pdf/sent to kindle/10倍股爆发扫描与计算系统.pdf"]
    files += [PROJECT_DIR / "output/runs/market-report/market_report_20261106_211428/market_report.pdf"]

    def extract(p):
        try:
            raw = p.read_bytes()
            sha = hashlib.sha256(raw).hexdigest()
            if p.suffix == ".md":
                s = raw.decode("utf-8", errors="replace")
                s = re.sub(r"data:image/[^\s)>]+", "[embedded image]", s)
            else:
                r = subprocess.run([PD, "-layout", str(p), "-"], capture_output=True, timeout=80)
                s = r.stdout.decode("utf-8", errors="replace")
            name = str(p.relative_to(ROOT)) if p.is_relative_to(ROOT) else str(p)
            op = OUT / "text" / ((name.replace("/", "__")) + ".txt")
            op.parent.mkdir(exist_ok=True)
            op.write_text(s)
            return dict(
                path=name,
                extracted=str(op),
                chars=len(s),
                sha256=sha,
                pages=s.count("\f") if p.suffix == ".pdf" else None,
            )
        except Exception as e:
            return dict(path=str(p), error=str(e))

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        rows = list(ex.map(extract, files))
    (OUT / "inventory.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2))
    for d in roots:
        rs = [r for r in rows if r["path"].startswith(d + "/")]
        print(
            d,
            len(rs),
            "chars",
            sum(r.get("chars", 0) for r in rs),
            "empty",
            sum(r.get("chars", 0) < 200 for r in rs),
        )
    print("errors", sum("error" in r for r in rows))
    print("TOTAL", len(rows))


if __name__ == "__main__":
    raise SystemExit(main())
