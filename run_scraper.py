#!/usr/bin/env python3
"""
OATD 论文批量采集入口。

采集策略（自动选择）：
  --mode oai    [默认] OAI-PMH 协议直接从源仓库采集，无需绕过 Cloudflare
  --mode html   Playwright 驱动 Chromium 抓取 oatd.org HTML（需先安装 Chromium）

用法：
  python run_scraper.py                      # OAI-PMH 模式（推荐）
  python run_scraper.py --mode html          # HTML 爬取模式
  python run_scraper.py --max-records 6000   # 覆盖目标数量
  python run_scraper.py --export-only        # 仅导出已有数据
  python run_scraper.py --stats              # 查看数据库统计
"""

import argparse
import asyncio
import sys
from pathlib import Path

import yaml

from oatd_scraper.utils import setup_logging
from oatd_scraper.storage import Database


def load_config(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        print(f"[错误] 找不到配置文件：{path}", file=sys.stderr)
        sys.exit(1)
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f)


def print_stats(cfg: dict) -> None:
    db = Database(cfg["scraper"]["db_path"])
    db.connect()
    total = db.count_records()
    with_pdf = db.count_with_pdf()
    print(f"数据库路径：{cfg['scraper']['db_path']}")
    print(f"  总记录数     : {total:,}")
    if total:
        print(f"  含 PDF URL : {with_pdf:,}  ({100*with_pdf/total:.1f}%)")
    else:
        print("  （空数据库）")
    db.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="OATD 论文批量采集器",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--config", default="config.yaml", help="配置文件路径")
    parser.add_argument(
        "--mode", choices=["oai", "html"], default="oai",
        help="采集模式：oai=OAI-PMH协议（推荐）| html=Playwright抓取",
    )
    parser.add_argument("--max-records", type=int, help="覆盖目标记录数")
    parser.add_argument("--export-only", action="store_true", help="仅导出已有数据")
    parser.add_argument("--stats", action="store_true", help="查看数据库统计后退出")
    args = parser.parse_args()

    config = load_config(args.config)
    scraper_cfg: dict = config.get("scraper", {})

    if args.max_records:
        scraper_cfg["max_records"] = args.max_records

    log = setup_logging(
        scraper_cfg.get("log_dir", "logs"),
        scraper_cfg.get("log_level", "INFO"),
    )

    if args.stats:
        print_stats(config)
        return

    if args.export_only:
        log.info("仅导出模式")
        db = Database(scraper_cfg["db_path"])
        db.connect()
        exported = db.export_all(
            scraper_cfg["output_dir"],
            scraper_cfg.get("export_formats", ["json", "csv"]),
        )
        for fmt, path in exported.items():
            log.info("已导出 %s → %s", fmt.upper(), path)
        db.close()
        return

    if args.mode == "oai":
        log.info("=== OAI-PMH 采集模式启动 ===")
        log.info("目标：%d 条记录 | 请求间隔：%.1fs",
                 scraper_cfg.get("max_records", 5500),
                 scraper_cfg.get("request_delay", 0.5))
        from oatd_scraper.oai_harvester import OAIHarvester
        harvester = OAIHarvester(scraper_cfg)
        try:
            asyncio.run(harvester.run())
        except KeyboardInterrupt:
            log.info("用户中断，进度已保存，下次运行将续爬。")
        except Exception as exc:
            log.exception("致命错误：%s", exc)
            sys.exit(1)

    else:
        log.info("=== HTML 爬取模式启动（Playwright） ===")
        log.info("目标：%d 条记录 | 并发：%d 个 Page",
                 scraper_cfg.get("max_records", 5500),
                 scraper_cfg.get("concurrency", 5))
        from oatd_scraper.scraper import OATDScraper
        scraper = OATDScraper(scraper_cfg)
        try:
            asyncio.run(scraper.run())
        except KeyboardInterrupt:
            log.info("用户中断，进度已保存，下次运行将续爬。")
        except Exception as exc:
            log.exception("致命错误：%s", exc)
            sys.exit(1)


if __name__ == "__main__":
    main()
