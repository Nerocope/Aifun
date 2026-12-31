"""采集入口：按注册表运行各源，单源失败不影响其他源，输出 data/raw.json 与 data/health.json。
可用 --skip a,b 或环境变量 AIQ_SKIP_SOURCES=a,b 跳过指定来源（如云端跳过 bilibili）。"""
import json, os, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from sources import ADAPTERS

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def skipped_sources(argv):
    names = {x.strip() for x in os.environ.get("AIQ_SKIP_SOURCES", "").split(",") if x.strip()}
    if "--skip" in argv:
        i = argv.index("--skip")
        if i + 1 < len(argv):
            names |= {x.strip() for x in argv[i + 1].split(",") if x.strip()}
    return names


def main():
    DATA.mkdir(exist_ok=True)
    raw_path, health_path = DATA / "raw.json", DATA / "health.json"
    skip = skipped_sources(sys.argv[1:])
    # 合并历史数据，避免旧条目丢失，同时保留缓存命中
    existing = {}
    if raw_path.exists():
        for it in json.loads(raw_path.read_text(encoding="utf-8")):
            existing[it["id"]] = it
    if (DATA / "items.json").exists():
        # 历史条目以 items.json 为准补齐：云端没有 raw.json，本地 raw 也可能漏掉过条目
        for it in json.loads((DATA / "items.json").read_text(encoding="utf-8")):
            if it["id"] not in existing:
                existing[it["id"]] = {k: v for k, v in it.items() if k not in ("llm", "status", "drop_reason")}
    old_health = {}
    if health_path.exists():
        old_health = (json.loads(health_path.read_text(encoding="utf-8")).get("sources") or {})

    now = time.strftime("%Y-%m-%d %H:%M:%S")
    health, new_count = {}, 0
    for name, cfg in ADAPTERS.items():
        prev = old_health.get(name, {})
        if name in skip:
            health[name] = {"status": "skipped", "count": 0, "elapsed_sec": 0,
                            "last_success_at": prev.get("last_success_at"), "reason": "按配置跳过来源"}
            print(f"[{name}] skipped")
            continue
        if not cfg.get("enabled", True):
            health[name] = {"status": "disabled", "count": 0, "elapsed_sec": 0,
                            "last_success_at": prev.get("last_success_at"), "reason": cfg.get("reason", "")}
            print(f"[{name}] disabled: {cfg.get('reason','')}")
            continue
        t0 = time.time()
        try:
            items, notes = cfg["fn"]()
        except Exception as e:
            items, notes = [], [f"{type(e).__name__}: {e}"]
        elapsed = round(time.time() - t0, 1)
        for it in items:
            it["id"] = f"{it['source']}:{it['source_id']}"
            it["collected_at"] = now
            it.pop("last_seen", None)
            old = existing.get(it["id"]) or {}
            for k in ("cover", "timestamps"):
                if not it.get(k) and old.get(k):
                    it[k] = old[k]
            existing[it["id"]] = it
            new_count += 1
        if items and not notes:
            status = "ok"
        elif items and notes:
            status = "partial"
        else:
            status = "failed"
        health[name] = {
            "status": status, "count": len(items), "elapsed_sec": elapsed,
            "last_success_at": now if items else prev.get("last_success_at"),
            "reason": "; ".join(notes[:3]) if status != "ok" else "",
        }
        print(f"[{name}] {status} count={len(items)} {elapsed}s {health[name]['reason'][:100]}")

    all_items = list(existing.values())
    for it in all_items:
        it["last_seen"] = now
    raw_path.write_text(json.dumps(all_items, ensure_ascii=False, indent=1), encoding="utf-8")
    health_path.write_text(json.dumps({"updated_at": now, "sources": health}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"fetched={new_count} merged_total={len(all_items)}")


if __name__ == "__main__":
    main()
