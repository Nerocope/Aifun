"""用同一批 10 条已筛出相关内容对比候选免费模型。"""
import json, os, re, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))
import enrich

items = json.loads((ROOT / "data" / "items.json").read_text(encoding="utf-8"))
sample = [x for x in items if x["llm"].get("relevant")][:10]
print("batch:", len(sample), [x["id"][:18] for x in sample])

report = {}
samples_out = {}
for name, cfg in enrich.CFG["providers"].items():
    key = os.environ.get(cfg["api_key_env"], "")
    if not key:
        report[name] = {"status": "skipped", "reason": f"缺少 {cfg['api_key_env']}"}
        print(name, "SKIP", report[name]["reason"])
        continue
    prov = dict(cfg, name=name, api_key=key)
    ok = json_ok = schema_ok = 0
    lat, lens, cn_ratio, errs = [], [], [], []
    outs = []
    for it in sample:
        t0 = time.time()
        res = None
        for attempt in range(3):
            try:
                res = enrich.call_llm(it, prov)
                break
            except Exception as e:
                errs.append(f"{type(e).__name__}:{getattr(e,'code','')}")
                time.sleep(4)
        lat.append(time.time() - t0)
        if res and res.get("relevant") is not None:
            ok += 1
            json_ok += 1
            s = res.get("summary_zh", "")
            if res.get("title_zh") and s and res.get("category"):
                schema_ok += 1
            lens.append(len(s))
            cn_ratio.append(len(re.findall(r"[\u4e00-\u9fff]", s)) / max(1, len(s)))
            outs.append({"title_zh": res.get("title_zh"), "summary_zh": s, "cat": res.get("category"),
                         "score": res.get("fun_score"), "evidence": res.get("ai_evidence")})
    report[name] = {
        "status": "tested" if ok else "failed",
        "calls": len(sample), "ok": ok, "json_schema_ok": schema_ok,
        "avg_latency_s": round(sum(lat) / len(lat), 1) if lat else None,
        "avg_summary_len": round(sum(lens) / len(lens)) if lens else None,
        "avg_cn_ratio": round(sum(cn_ratio) / len(cn_ratio), 2) if cn_ratio else None,
        "errors": sorted(set(errs))[:5], "error_count": len(errs),
    }
    samples_out[name] = outs
    print(name, json.dumps(report[name], ensure_ascii=False))

(ROOT / "data" / "model_bench.json").write_text(
    json.dumps({"report": report, "samples": samples_out}, ensure_ascii=False, indent=1), encoding="utf-8")
