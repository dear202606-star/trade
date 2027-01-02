
import json
import re
import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/128.0 Safari/537.36")
PAT = re.compile(r"\(\s*(\[.*\])\s*\)", re.S)

sym = "WDC"
url = ("https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php/x/"
       f"US_MinKService.getDailyK?symbol={sym}")

r = requests.get(url, headers={"User-Agent": UA, "Referer": "https://finance.sina.com.cn"}, timeout=25)
print(f"Response length: {len(r.text)}")

m = PAT.search(r.text)
if not m:
    print("JSONP parse failed")
    exit(1)

arr = json.loads(m.group(1))
print(f"Total records: {len(arr)}")

out = {}
for x in arr:
    try:
        d, c = x["d"], float(x["c"])
        if c > 0 and d[:4].isdigit():
            out[d.replace("-", "")] = c
    except Exception:
        continue

print(f"Valid dates: {len(out)}")
if out:
    dates = sorted(out.keys())
    print(f"First date: {dates[0]}")
    print(f"Last date: {dates[-1]}")
    
    # 检查 202612 范围内的日期
    dec2026 = [d for d in dates if "20261201" <= d <= "20261231"]
    print(f"Dates in 202612: {len(dec2026)}")
    if dec2026:
        print(f"First in 202612: {dec2026[0]}")
        print(f"Last in 202612: {dec2026[-1]}")
