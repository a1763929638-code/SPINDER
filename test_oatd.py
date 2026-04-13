"""
测试 undetected-chromedriver + 持久化 profile 绕过 Cloudflare
首次运行时 Cloudflare 验证需要 30-60 秒，后续运行因有 cf_clearance Cookie 会很快通过
"""
import json
import os
import time
import sys

import undetected_chromedriver as uc

from oatd_scraper.parser import OATDSearchParser

CF_MARKERS = ("Just a moment", "Enable JavaScript and cookies to continue",
              "Performing security verification")

PROFILE_DIR = os.path.abspath("data/chrome_profile")
os.makedirs(PROFILE_DIR, exist_ok=True)


def main():
    options = uc.ChromeOptions()
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument(f"--user-data-dir={PROFILE_DIR}")
    options.add_argument("--lang=en-US")

    print(f"Chrome profile 目录: {PROFILE_DIR}")
    print("启动 Chrome（首次运行请等待 Cloudflare 验证，约 30-60 秒）...")

    driver = uc.Chrome(options=options, headless=False, version_main=146,
                       use_subprocess=True)

    try:
        print("访问 oatd.org 搜索页 ...")
        driver.get("https://oatd.org/oatd/search?q=*&start=0")

        # 等待 Cloudflare 放行（最多 90 秒）
        passed = False
        for i in range(90):
            html = driver.page_source
            if not any(m in html for m in CF_MARKERS):
                print(f"Cloudflare 已通过（等待了 {i}s）")
                passed = True
                break
            if i % 5 == 0:
                print(f"等待 Cloudflare 验证... ({i}/90s)")
            time.sleep(1)

        if not passed:
            print("未能通过 Cloudflare")
            print(driver.page_source[:500])
            return

        html = driver.page_source
        print(f"页面大小: {len(html)} 字符")

        # 保存 Cookie 供后续使用
        cookies = driver.get_cookies()
        with open("data/oatd_cookies.json", "w") as f:
            json.dump(cookies, f, indent=2)
        print(f"已保存 {len(cookies)} 个 Cookie 到 data/oatd_cookies.json")

        # 解析搜索结果
        parser = OATDSearchParser()
        results = parser.parse_search_page(html, "https://oatd.org")
        total = parser.get_total_results(html)

        print(f"OATD 总记录数: {total}")
        print(f"本页解析到: {len(results)} 条")

        if results:
            print("\n前 3 条记录:")
            for r in results[:3]:
                print(json.dumps(r, indent=2, ensure_ascii=False))
        else:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(html, "lxml")
            print("\n页面文本（前 1000 字）:")
            print(soup.get_text()[:1000])
            links = soup.find_all("a", href=True)
            print(f"\n共 {len(links)} 个链接，前 15 个：")
            for lnk in links[:15]:
                print(f"  {lnk['href'][:80]}  |  {lnk.get_text(strip=True)[:50]}")

    finally:
        driver.quit()
        print("完成")


if __name__ == "__main__":
    main()
