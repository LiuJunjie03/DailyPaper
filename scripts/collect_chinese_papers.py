"""Run the local Chinese intelligent-CFD pipeline."""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections import Counter
from pathlib import Path

import yaml

from daily_paper.chinese_pipeline import (
    discovery_now,
    finalize_daily_outputs_with_stats,
    load_existing,
    merge_and_save_returning_new,
    prepare_candidates,
)
from daily_paper.http import PartialSourceError, SourceSkipped
from daily_paper.sources.journal_sites import fetch_official_journal_papers
from daily_paper.sources.manual_chinese import SUPPORTED_IMPORT_SUFFIXES, import_paths

ROOT = Path(__file__).resolve().parents[1]


def _paths_have_import_files(paths: list[Path]) -> bool:
    for path in paths:
        if path.is_file() and path.suffix.lower() in SUPPORTED_IMPORT_SUFFIXES:
            return True
        if path.is_dir() and any(
            item.is_file() and item.suffix.lower() in SUPPORTED_IMPORT_SUFFIXES
            for item in path.iterdir()
        ):
            return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="采集中文智能 CFD 期刊论文")
    parser.add_argument("--config", default=str(ROOT / "config.yaml"))
    parser.add_argument("--import-path", action="append", default=[])
    parser.add_argument("--portals", action="store_true", help="尝试知网、万方、维普（需本地机构登录）")
    parser.add_argument("--no-official", action="store_true", help="跳过期刊官网公开目录")
    parser.add_argument("--no-html", action="store_true", help="不重新生成 GitHub Pages")
    args = parser.parse_args()

    # Bind a single business date and timestamp for the entire run so midnight crossings stay atomic.
    run_day, run_timestamp = discovery_now()

    with open(args.config, encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    out_cfg = config.get("output", {}) or {}
    raw_data_dir = str(out_cfg.get("data_dir", "data") or "data")
    data_dir = Path(raw_data_dir) if Path(raw_data_dir).is_absolute() else ROOT / raw_data_dir
    import_paths_config = config.get("chinese_pipeline", {}).get("import_paths", ["imports/chinese"])
    paths = [Path(item) if Path(item).is_absolute() else ROOT / item for item in (args.import_path or import_paths_config)]
    paths = [path for path in paths if path.exists()]
    has_import_files = _paths_have_import_files(paths)

    source_batches = {}
    online_attempted = 0
    online_succeeded = 0
    online_failed = 0
    if not args.no_official:
        online_attempted += 1
        try:
            res = fetch_official_journal_papers(config)
            source_batches["official_journal"] = list(res)
            if not isinstance(res, SourceSkipped):
                online_succeeded += 1
            else:
                online_attempted -= 1
        except PartialSourceError as exc:
            print(f"[warning] official_journal partial: {exc}", file=sys.stderr)
            source_batches["official_journal"] = list(exc.papers)
            if exc.papers:
                online_succeeded += 1
            else:
                online_failed += 1
        except Exception as exc:
            print(f"[warning] official_journal unavailable: {exc}", file=sys.stderr)
            source_batches["official_journal"] = []
            online_failed += 1

    source_batches["manual_import"] = import_paths(paths, config)
    if args.portals:
        from daily_paper.sources.cnki import fetch_cnki_papers
        from daily_paper.sources.cqvip import fetch_cqvip_papers
        from daily_paper.sources.wanfang import fetch_wanfang_papers

        for name, fetcher in (("cnki", fetch_cnki_papers), ("wanfang", fetch_wanfang_papers), ("cqvip", fetch_cqvip_papers)):
            online_attempted += 1
            try:
                res = fetcher(config)
                source_batches[name] = list(res)
                if not isinstance(res, SourceSkipped):
                    online_succeeded += 1
                else:
                    online_attempted -= 1
            except PartialSourceError as exc:
                print(f"[warning] {name} partial: {exc}", file=sys.stderr)
                source_batches[name] = list(exc.papers)
                if exc.papers:
                    online_succeeded += 1
                else:
                    online_failed += 1
            except Exception as exc:
                print(f"[warning] {name} unavailable: {exc}", file=sys.stderr)
                source_batches[name] = []
                online_failed += 1

    if online_attempted > 0 and online_succeeded == 0 and online_failed > 0 and not source_batches["manual_import"]:
        print("[error] All enabled Chinese online sources failed and no manual records were imported.", file=sys.stderr)
        return 1

    raw_candidates = [paper for batch in source_batches.values() for paper in batch]
    existing = load_existing(data_dir)
    candidates, _prepared_new_papers = prepare_candidates(
        raw_candidates, existing, config, day=run_day, timestamp=run_timestamp
    )
    _saved_all, inserted_papers = merge_and_save_returning_new(existing, candidates, data_dir, config)

    source_counts = dict(Counter({name: len(batch) for name, batch in source_batches.items()}))
    run_json_path = data_dir / "chinese_runs" / f"{run_day}.json"
    report_path = ROOT / "reports" / "chinese" / f"{run_day}.md"
    day_new_papers, actual_run_new = finalize_daily_outputs_with_stats(
        data_dir=data_dir,
        day=run_day,
        timestamp=run_timestamp,
        run_new_papers=inserted_papers,
        all_candidates=candidates,
        source_counts=source_counts,
        report_path=report_path,
        run_json_path=run_json_path,
        authoritative_run_new=True,
    )
    if not args.no_html:
        cmd = [
            sys.executable,
            str(ROOT / "scripts" / "generate_html.py"),
            "--data-dir",
            str(data_dir),
            "--config",
            str(Path(args.config).resolve()),
        ]
        raw_out_dir = out_cfg.get("docs_dir") or out_cfg.get("output_dir")
        if raw_out_dir:
            out_dir = Path(str(raw_out_dir)) if Path(str(raw_out_dir)).is_absolute() else ROOT / str(raw_out_dir)
            cmd.extend(["--output-dir", str(out_dir)])
        result = subprocess.run(cmd, cwd=ROOT)
        if result.returncode:
            return result.returncode
    print(f"中文采集完成：候选 {len(candidates)} 篇，本轮新增 {len(actual_run_new)} 篇，当日累计首次发现 {len(day_new_papers)} 篇")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
