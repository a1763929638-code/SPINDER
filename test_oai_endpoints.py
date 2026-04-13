"""验证哪些 OAI-PMH 端点可正常访问"""
import asyncio
import xml.etree.ElementTree as ET
import aiohttp

ENDPOINTS = [
    ("MIT DSpace",              "https://dspace.mit.edu/oai/request"),
    ("UCL Discovery",           "https://discovery.ucl.ac.uk/cgi/oai2"),
    ("Edinburgh ERA",           "https://era.ed.ac.uk/oai/request"),
    ("Southampton ePrints",     "https://eprints.soton.ac.uk/cgi/oai2"),
    ("TDX (Spain)",             "https://www.tdx.cat/oai/request"),
    ("NARCIS (Netherlands)",    "https://oai.narcis.nl/oai"),
    ("HAL (France)",            "https://api.archives-ouvertes.fr/oai/hal"),
    ("NDLTD Union Catalog",     "http://union.ndltd.org/OAI-PMH/"),
    ("OhioLINK ETD",            "https://etd.ohiolink.edu/oai"),
    ("Virginia Tech VTechWorks","https://vtechworks.lib.vt.edu/oai/request"),
    ("Purdue e-Pubs",           "https://docs.lib.purdue.edu/do/oai/"),
    ("Iowa Research Online",    "https://iro.uiowa.edu/oai/request"),
    ("UT Austin",               "https://repositories.lib.utexas.edu/oai/request"),
    ("Penn State ScholarSphere","https://scholarsphere.psu.edu/api/oai"),
    ("ORCHID (Ireland)",        "https://repository.wit.ie/cgi/oai2"),
]

NS_OAI = "http://www.openarchives.org/OAI/2.0/"

async def check(session, name, base_url):
    url = f"{base_url}?verb=Identify"
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=15),
                               allow_redirects=True) as resp:
            if resp.status != 200:
                return name, base_url, False, f"HTTP {resp.status}"
            text = await resp.text(errors="replace")
            root = ET.fromstring(text)
            repo_el = root.find(f".//{{{NS_OAI}}}repositoryName")
            repo_name = repo_el.text.strip() if repo_el is not None else "unknown"
            # Quick count
            list_url = f"{base_url}?verb=ListRecords&metadataPrefix=oai_dc"
            async with session.get(list_url, timeout=aiohttp.ClientTimeout(total=20)) as r2:
                if r2.status != 200:
                    return name, base_url, True, f"OK (Identify), ListRecords HTTP {r2.status}"
                t2 = await r2.text(errors="replace")
                r2_root = ET.fromstring(t2)
                size_el = r2_root.find(f".//{{{NS_OAI}}}resumptionToken")
                size = size_el.get("completeListSize") if size_el is not None else "?"
                return name, base_url, True, f"OK | repo={repo_name} | total={size}"
    except Exception as exc:
        return name, base_url, False, str(exc)[:80]

async def main():
    headers = {"User-Agent": "OAI-Harvester/1.0 (research)"}
    async with aiohttp.ClientSession(headers=headers) as session:
        tasks = [check(session, n, u) for n, u in ENDPOINTS]
        results = await asyncio.gather(*tasks)
    
    print(f"\n{'状态':4} {'名称':30} {'信息'}")
    print("-" * 80)
    for name, url, ok, info in sorted(results, key=lambda x: not x[2]):
        status = "OK" if ok else "FAIL"
        print(f"[{status}] {name:30} {info}")
        if ok:
            print(f"       URL: {url}")

if __name__ == "__main__":
    asyncio.run(main())
