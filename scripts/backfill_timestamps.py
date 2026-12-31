# -*- coding: utf-8 -*-
"""回填源侧硬时间戳（epoch 秒）：GitHub created_at/pushed_at、B站 pubdate、
魔搭 CreatedTime/LastUpdatedTime、量子位 pubDate。拿不到的字段明确写 unknown，不猜。
同时把旧的模糊 published_at 字段迁移掉，输出 data/timestamps_report.json。
"""
import argparse, json, os, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))
from freshness import UNKNOWN, norm_ts, parse_ts  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}


def http_json(url, headers=None, timeout=25, retries=2):
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={**UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            last = e
            if i < retries:
                time.sleep(1.5 * (i + 1))
    raise last


def fetch_github(sid):
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    hdr = {"Accept": "application/vnd.github+json"}
    if token:
        hdr["Authorization"] = f"Bearer {token}"
    r = http_json(f"https://api.github.com/repos/{sid}", hdr)
    return {"created_at": norm_ts(r.get("created_at")), "pushed_at": norm_ts(r.get("pushed_at")),
            "age_basis": "created_at"}


def fetch_modelscope(sid):
    r = http_json(f"https://modelscope.cn/api/v1/studio/{sid}", timeout=25)
    d = r.get("Data") or {}
    return {"created_at": norm_ts(d.get("CreatedTime")), "updated_at": norm_ts(d.get("LastUpdatedTime")),
            "age_basis": "updated_at"}


def resolve_one(source, sid, old_published):
    """返回 (timestamps, error)。"""
    if source == "github":
        try:
            return fetch_github(sid), ""
        except Exception as e:
            # 旧 published_at 本身就是搜索接口返回的 created_at，可继续作为 known 值
            return {"created_at": norm_ts(old_published), "pushed_at": UNKNOWN, "age_basis": "created_at"}, \
                   f"{type(e).__name__}: {e}"
    if source == "modelscope":
        try:
            return fetch_modelscope(sid), ""
        except Exception as e:
            return {"created_at": norm_ts(old_published), "updated_at": UNKNOWN, "age_basis": "updated_at"}, \
                   f"{type(e).__name__}: {e}"
    if source in ("bilibili", "qbitai"):
        return {"pubdate": norm_ts(old_published), "age_basis": "pubdate"}, ""
    return {"age_basis": UNKNOWN}, "未知来源，无时间戳规则"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--items", default=str(ROOT / "data" / "items.json"))
    ap.add_argument("--raw", default=str(ROOT / "data" / "raw.json"))
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    items = json.loads(Path(args.items).read_text(encoding="utf-8"))
    raw = json.loads(Path(args.raw).read_text(encoding="utf-8")) if Path(args.raw).exists() else None

    # 收集唯一 source_id，避免 items/raw 重复请求
    todo = {}
    for it in items:
        key = (it["source"], it["source_id"])
        if key not in todo:
            todo[key] = it.get("published_at")
    for it in raw or []:
        key = (it["source"], it["source_id"])
        if key not in todo:
            todo[key] = it.get("published_at")
    print(f"[backfill] unique={len(todo)} workers={args.workers}")

    result, errors = {}, {}
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(resolve_one, s, sid, old): (s, sid) for (s, sid), old in todo.items()}
        for n, f in enumerate(as_completed(futs), 1):
            key = futs[f]
            ts, err = f.result()
            result[key] = ts
            if err:
                errors[f"{key[0]}:{key[1]}"] = err
            if n % 20 == 0 or n == len(todo):
                print(f"[{n}/{len(todo)}] done errors={len(errors)}", flush=True)

    def apply(list_items):
        for it in list_items:
            it.pop("published_at", None)
            it["timestamps"] = result[(it["source"], it["source_id"])]

    apply(items)
    if raw is not None:
        apply(raw)
    Path(args.items).write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    if raw is not None:
        Path(args.raw).write_text(json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8")

    # 统计缺失
    def analyze(rows):
        by_src = {}
        for it in rows:
            s = it["source"]
            ts = it.get("timestamps") or {}
            basis = ts.get("age_basis")
            rec = by_src.setdefault(s, {"total": 0, "basis_missing": 0, "field_missing": {}})
            rec["total"] += 1
            if parse_ts(ts.get(basis)) is None:
                rec["basis_missing"] += 1
            if basis in ts and parse_ts(ts.get(basis)) is None:
                rec["field_missing"][basis] = rec["field_missing"].get(basis, 0) + 1
            for k in ("created_at", "pushed_at", "pubdate", "updated_at"):
                if k in ts and parse_ts(ts[k]) is None:
                    rec["field_missing"][k] = rec["field_missing"].get(k, 0) + 1
        return by_src

    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "items_total": len(items),
        "items_age_missing": sum(1 for it in items if parse_ts((it.get("timestamps") or {}).get((it.get("timestamps") or {}).get("age_basis"))) is None),
        "raw_total": len(raw or []),
        "raw_age_missing": sum(1 for it in (raw or []) if parse_ts((it.get("timestamps") or {}).get((it.get("timestamps") or {}).get("age_basis"))) is None),
        "by_source_items": analyze(items),
        "fetch_errors": errors,
        "note": "age_basis: github=created_at, bilibili=qbitai=pubdate, modelscope=updated_at；拿不到时间的字段写 unknown",
    }
    (ROOT / "data" / "timestamps_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "fetch_errors"}, ensure_ascii=False, indent=1))
    print(f"fetch_errors={len(errors)}")
    for k, v in list(errors.items())[:10]:
        print("  ", k, v[:100])


if __name__ == "__main__":
    main()
