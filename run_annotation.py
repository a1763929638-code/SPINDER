#!/usr/bin/env python3
"""
情感标注系统 Web 应用启动入口。

用法：
  python run_annotation.py                   # 使用默认 config.yaml
  python run_annotation.py --config cfg.yaml # 指定配置文件
  python run_annotation.py --port 9000       # 覆盖端口
  python run_annotation.py --host 0.0.0.0   # 绑定所有网卡
"""

import argparse
import sys

import yaml
import uvicorn

from emotion_annotation.app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="情感标注系统")
    parser.add_argument("--config", default="config.yaml", help="配置文件路径（YAML）")
    parser.add_argument("--host", help="覆盖配置中的监听地址")
    parser.add_argument("--port", type=int, help="覆盖配置中的端口")
    parser.add_argument("--reload", action="store_true", help="开启热重载（开发模式）")
    args = parser.parse_args()

    try:
        with open(args.config, encoding="utf-8") as f:
            config = yaml.safe_load(f)
    except FileNotFoundError:
        print(f"[错误] 找不到配置文件：{args.config}", file=sys.stderr)
        sys.exit(1)

    ann_cfg = config.get("annotation", {})
    host = args.host or ann_cfg.get("host", "127.0.0.1")
    port = args.port or ann_cfg.get("port", 8000)

    app = create_app(args.config)

    print(f"\n🎭 情感标注系统已启动")
    print(f"   访问地址：http://{host}:{port}")
    print(f"   数据库  ：{ann_cfg.get('db_path', 'data/annotation.db')}")
    print(f"   媒体目录：{ann_cfg.get('upload_dir', 'data/media')}\n")

    uvicorn.run(
        app,
        host=host,
        port=port,
        reload=args.reload,
        log_level="info",
    )


if __name__ == "__main__":
    main()
