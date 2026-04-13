import sqlite3, json

conn = sqlite3.connect("data/oatd.db")
conn.row_factory = sqlite3.Row

# 随机样本
print("=== 随机样本（2条） ===")
cur = conn.execute("SELECT * FROM papers ORDER BY RANDOM() LIMIT 2")
for row in cur:
    print(json.dumps(dict(row), ensure_ascii=False, indent=2))
    print("---")

# 字段完整性统计
total = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
print(f"\n=== 字段完整性（共 {total:,} 条） ===")
fields = ["title","author","institution","year","abstract","keywords","degree_type","language","pdf_url"]
for f in fields:
    cnt = conn.execute(
        f"SELECT COUNT(*) FROM papers WHERE [{f}] IS NOT NULL AND [{f}] != ''"
    ).fetchone()[0]
    bar = "█" * int(20 * cnt / total)
    print(f"  {f:15}: {cnt:5,} ({100*cnt/total:5.1f}%) {bar}")

conn.close()
