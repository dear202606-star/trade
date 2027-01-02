
import datetime as dt
import json

# 模拟 equity.json 的内容
eq = {
    "base_date": "20261231",
    "points": [{"d": "20261231", "s": 1.0, "b": 1.0}]
}

_eq_pts = len((eq or {}).get("points") or [])
_base_date = (eq or {}).get("base_date") or ""
_min_pts = 60
print(f"_base_date = {_base_date!r}")
print(f"len(_base_date) = {len(_base_date)}")
print(f"bool(_base_date) = {bool(_base_date)}")

if _base_date and len(_base_date) == 8:
    try:
        _bd_dt = dt.datetime.strptime(_base_date, "%Y%m%d")
        _cd_dt = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=4)
        _elapsed_days = max(0, (_cd_dt - _bd_dt).days)
        _min_pts = min(60, max(1, _elapsed_days))
        print(f"_elapsed_days = {_elapsed_days}")
        print(f"_min_pts = {_min_pts}")
    except Exception as e:
        print(f"Exception: {e}")

print(f"Final check: eq and _eq_pts >= _min_pts = {eq and _eq_pts >= _min_pts}")
print(f"_eq_pts = {_eq_pts}, _min_pts = {_min_pts}")
