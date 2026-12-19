"""Read-only export of harness evidence. Writes a gzipped tar archive to stdout.

Run inside the harness image, with the service stopped. No MCP, GitHub or LLM calls.
Review exported conversation text and molds before publishing.
"""
import argparse
import collections
import datetime
import hashlib
import io
import json
import re
import sqlite3
import sys
import tarfile
from pathlib import Path
from urllib.parse import quote

SENSITIVE = re.compile(r"(^|_)(token|secret|password|api_key|authorization|cookie|credential|relay_key|signing_key|private_key)(_|$)", re.I)
TOKEN = re.compile(r"(?i)(?:sk-or-v1-|sk-proj-|ghp_|github_pat_|gsk_|AIza)[A-Za-z0-9_-]{15,}|\bBearer\s+[A-Za-z0-9._~-]{10,}|https?://[^/\s@]+:[^/\s@]+@",re.I)

def safe_id(s):
    return hashlib.sha256(s.encode()).hexdigest()[:24]

def export(data, commit):
    db = data / "state/harness.db"
    if not db.is_file():
        raise FileNotFoundError(db)
    conn = sqlite3.connect(db.resolve().as_uri()+"?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("BEGIN")
    def rows(sql):
        return [dict(r) for r in conn.execute(sql)]
    all_orders = rows("SELECT * FROM orders ORDER BY created_at, order_id")
    secrets=set()
    def collect(obj):
        if isinstance(obj, dict):
            for k,v in obj.items():
                if SENSITIVE.search(k) and isinstance(v,str) and len(v)>=6:
                    secrets.add(v)
                elif isinstance(v,(dict,list)):
                    collect(v)
        elif isinstance(obj,list):
            for v in obj: collect(v)
    for o in all_orders:
        try: collect(json.loads(o["request_json"]))
        except (TypeError,ValueError): pass
    def redact(x):
        if isinstance(x,dict):
            return {k:("[REDACTED]" if SENSITIVE.search(k) else redact(v)) for k,v in x.items()}
        if isinstance(x,list): return [redact(v) for v in x]
        if isinstance(x,str):
            for secret in sorted(secrets,key=len,reverse=True):
                x=x.replace(secret,"[REDACTED]")
            return TOKEN.sub("[REDACTED]",x)
        return x
    def decode(value):
        try: return json.loads(value)
        except (ValueError,TypeError): return value
    files={}
    def write(name,val):
        files[name]=redact(val).encode() if isinstance(val,str) else (json.dumps(redact(val),indent=2,ensure_ascii=False)+"\n").encode()
    def select(table, fields):
        names={r["name"] for r in rows(f"PRAGMA table_info({table})")}
        if not names:
            raise RuntimeError(f"Required table missing: {table}")
        keep=[n for n in fields if n in names]
        return rows(f"SELECT {','.join(keep)} FROM {table} ORDER BY rowid")
    orders=[{k:o.get(k) for k in ("order_id","run_id","product_id","kind","runnable","state","stage","note","release","created_at","updated_at","retry_count","next_retry_at")} for o in all_orders]
    real=[o for o in orders if o["runnable"]]
    by_order={o["order_id"]:o for o in orders}
    by_product={o["product_id"] for o in real}
    stages=select("stage_runs",["id","order_id","product_id","stage","harness","model","input_tokens","output_tokens","cost_usd","duration_ms","outcome","commit_sha","error","started_at","finished_at"])
    for s in stages:
        s["run_id"]=by_order.get(s["order_id"],{}).get("run_id")
    answers=select("discovery_answers",["id","order_id","persona_id","question","answer_json","created_at"])
    for a in answers:
        a["answer"]=decode(a.pop("answer_json",None))
        a["run_id"]=by_order.get(a["order_id"],{}).get("run_id")
    releases=select("releases",["product_id","version","order_id","commit_sha","artifact_id","instance_id","status","created_at"])
    products=select("products",["product_id","client_name","repo_url","active_version","created_at"])
    deliveries=select("deliveries",["product_id","request_id","state","response_json","created_at"])
    for d in deliveries:
        d["response"]=decode(d.pop("response_json",None))
        d["scope"]="runnable_product" if d["product_id"] in by_product else "contract_check_or_unmapped"
    conn.close()
    write("ledger/orders.json",orders)
    write("ledger/stage-runs.json",stages)
    write("ledger/products.json",products)
    write("ledger/releases.json",releases)
    write("deliveries/records.json",deliveries)
    grouped=collections.defaultdict(list)
    for a in answers: grouped[a["order_id"]].append(a)
    index=[]
    for oid, items in sorted(grouped.items()):
        name=f"conversations/{safe_id(oid)}.json"
        write(name,{"order_id":oid,"run_id":by_order.get(oid,{}).get("run_id"),"answers":items})
        index.append({"order_id":oid,"run_id":by_order.get(oid,{}).get("run_id"),"file":name,"questions":len(items),"personas":len({a["persona_id"] for a in items})})
    write("conversations/index.json",index)
    # Copy only completed mold documents; do not export credentials or private fixture cases.
    molds=[]; reports=[]
    for o in real:
        ph,oh=safe_id(o["product_id"]),safe_id(o["order_id"])
        root=data/"products"/ph/"orders"/oh
        if (root/"mold.json").is_file():
            obj=json.loads((root/"mold.json").read_text())
            name=f"molds/{ph}/{oh}.json"
            write(name,obj)
            molds.append({"order_id":o["order_id"],"product_id":o["product_id"],"file":name})
        hroot=data/"holdouts"/ph/oh
        for path in sorted(hroot.rglob("report-*.json")):
            obj=json.loads(path.read_text())
            if not isinstance(obj,dict): continue
            values=obj.get("results",[])
            if not isinstance(values,list): values=[]
            valid=[v for v in values if isinstance(v,dict) and isinstance(v.get("passed"),bool)]
            reports.append({"order_id":o["order_id"],"run_id":o["run_id"],"product_id":o["product_id"],"source_relative_to_data":path.relative_to(data).as_posix(),"archived_invalid_suite":any(part.startswith("invalid-suite-") for part in path.parts),"commit_sha":obj.get("commit_sha"),"case_count":len(values),"passed":sum(v["passed"] for v in valid),"failed":sum(not v["passed"] for v in valid),"unknown_result_count":len(values)-len(valid),"missing_rules":obj.get("missing_rules")})
    write("molds/index.json",molds)
    write("ledger/verification-reports.json",reports)
    group=collections.defaultdict(list)
    for s in stages:group[(s["stage"],s["outcome"])].append(s)
    def totals(seq,key):
        vs=[v[key] for v in seq if v.get(key) is not None]
        return sum(vs) if vs else None
    def nfmt(x):
        return "not recorded" if x is None else str(round(x,3))
    stats=[]
    for (stage,outcome),ss in sorted(group.items()):
        stats.append(dict(stage=stage,outcome=outcome,executions=len(ss),duration_ms=totals(ss,"duration_ms"),input_tokens=totals(ss,"input_tokens"),output_tokens=totals(ss,"output_tokens"),cost_usd=totals(ss,"cost_usd")))
    write("ledger/stage-summary.json",stats)
    now=datetime.datetime.now(datetime.timezone.utc).isoformat()
    write("ledger/export-manifest.json",{"exported_utc":now,"harness_source_commit":commit,"scope":"local persisted database and selected artifacts; all orders including contract checks","raw_world_credentials_exported":False,"review_required":True,"counts":{"runnable_orders":len(real),"stage_rows":len(stages),"discovery_answers":len(answers),"release_rows":len(releases),"delivery_rows":len(deliveries),"molds":len(molds),"verification_report_files":len(reports)}})
    def cell(x): return str(x if x is not None else "—").replace("|","\\|").replace("\n"," ")
    def table(headers,values):
        return "\n".join(["| "+" | ".join(headers)+" |","| "+" | ".join(["---"]*len(headers))+" |"]+["| "+" | ".join(cell(x) for x in row)+" |" for row in values])
    text="# Results\n\nSnapshot UTC: "+now+"; harness source at export: `"+commit+"`. These are recorded executions, not proof every stage or the final revision succeeded.\n\n"
    text+=f"## Recorded outcomes\n\n- Runnable orders: {len(real)}.\n- Discovery answers: {len(answers)}.\n- Stage rows: {len(stages)}.\n- Release rows: {len(releases)}.\n- Runnable-product delivery rows: {sum(d['scope']=='runnable_product' for d in deliveries)}.\n- Other delivery rows (contract checks or unmapped): {sum(d['scope']!='runnable_product' for d in deliveries)}.\n\n"
    text+="Per-order status is a persisted snapshot; an interrupted run may remain marked testing even after credentials expire.\n\n"+table(["Run","Order","State","Stage","Note"],[[o[k] for k in ("run_id","order_id","state","stage","note")] for o in real])
    text+="\n\n## Stage executions\n\n"+table(["Stage","Outcome","Rows","Duration (s)","Input tokens","Output tokens","Recorded cost USD"],[[s["stage"],s["outcome"],s["executions"],nfmt(s["duration_ms"]/1000 if s["duration_ms"] is not None else None),nfmt(s["input_tokens"]),nfmt(s["output_tokens"]),nfmt(s["cost_usd"])] for s in stats])
    text+="\n\nDurations sum recorded stage time, not wall-clock elapsed time. Missing usage/cost is not free or zero. Token totals may be partial. Raw records: [ledger/stage-runs.json](ledger/stage-runs.json).\n\n## Independent verification reports\n\n"+table(["Run","File","Commit","Passed","Failed","Unknown","Archived invalid suite"],[[r["run_id"],r["source_relative_to_data"],r["commit_sha"],r["passed"],r["failed"],r["unknown_result_count"],r["archived_invalid_suite"]] for r in reports])
    text+="\n\nReports reflect individual candidates/rounds, including archived invalid suites; do not add case counts across rounds as unique coverage. A saved report is not necessarily gate approval. See [RELEASES.md](RELEASES.md).\n\n## Limits\n\nLocal deployment diagnostics and endpoint contract probes are not graded live deliveries. No unmeasured accuracy, live traffic, cost, or successful version switch is claimed. Tests supplied in the repository need to be executed against the final revision; this export does not run them.\n"
    write("RESULTS.md",text)
    text="# Releases\n\nPersisted release records (not manually promoted).\n\n"+table(["Product","Version","Commit","Status","Artifact","Instance"],[[r.get(k) for k in ("product_id","version","commit_sha","status","artifact_id","instance_id")] for r in releases])
    text+="\n\n## Active versions\n\n"+table(["Product","Repository","Active version"],[[p.get(k) for k in ("product_id","repo_url","active_version")] for p in products])
    text+="\n\nOnly recorded active releases indicate activation; a candidate or rejected commit is not a live release. See [ledger/releases.json](ledger/releases.json) and [ledger/products.json](ledger/products.json). A manual local diagnostic is not a release record.\n"
    write("RELEASES.md",text)
    write("CLAIMS.md","""# Claims and evidence

Claims distinguish implementation from observed execution. The grading source is the harness repository; manual product repairs are not autonomous evidence.

| Claim | Status and evidence |
|---|---|
| Harness can collect and persist discovery answers | Observed records: [conversations/index.json](conversations/index.json); linked per-order answers. |
| Harness records stage executions and failures | Observed: [ledger/stage-runs.json](ledger/stage-runs.json), [RESULTS.md](RESULTS.md). |
| Harness generated and retained product molds | Observed: [molds/index.json](molds/index.json). |
| Product repository management is implemented | Code: [repository.py](src/delivery_harness/infrastructure/repository.py), repository stage records and [ledger/products.json](ledger/products.json). Check remote commit/issue authors separately; this export does not authenticate remote identity. |
| Independent model routing and bounded paid budget are implemented | Code: [llm](src/delivery_harness/llm/), [configuration notes](docs/changes/LLM-ROUTER.md), [routing tests](tests/resilience/test_independent_llm_offline.py). No cost guarantee. |
| Builder checkpoints and preflight are implemented | Code: [builder](src/delivery_harness/agents/builder.py), [checkpoint](src/delivery_harness/infrastructure/build_checkpoint.py), [preflight](src/delivery_harness/infrastructure/builder_preflight.py). Execution outcomes: [ledger/stage-summary.json](ledger/stage-summary.json). |
| Verification runs independently and a release gate is implemented | [runner](src/delivery_harness/verification/runner.py), [gate](src/delivery_harness/verification/gate.py), [verification report summaries](ledger/verification-reports.json). Rejected candidates are not evidence of a successful release. |
| Deployment, delivery routing and version management are implemented | Code: [deployment](src/delivery_harness/infrastructure/deployment/), [runtime](src/delivery_harness/runtime/), [pipeline](src/delivery_harness/orchestration/pipeline.py). Actual status: [RELEASES.md](RELEASES.md) and [deliveries/records.json](deliveries/records.json). |
| Successful graded end-to-end release, delivery and change | Not claimed without verified release records and matching live delivery/change evidence. |

Evidence exported by [scripts/export_submission.py](scripts/export_submission.py). See [ledger/export-manifest.json](ledger/export-manifest.json) for scope and timestamp.
""")
    write("ledger/README.md","Stage records include all persisted rows, including failures and any incomplete stages. Model labels can reflect a stage's configured route rather than every actual model used. No raw request JSON, run tokens, or private holdout fixtures are exported. Review all files before pushing.\n")
    write("deliveries/README.md","Records are tagged by whether their product belongs to a runnable order. Contract-check/unmapped records do not demonstrate live product delivery.\n")
    return files

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--data-dir",type=Path,default=Path("/data"))
    p.add_argument("--source-commit",required=True)
    a=p.parse_args()
    if not re.fullmatch(r"[a-fA-F0-9]{7,64}",a.source_commit):
        p.error("source commit must be a Git hash")
    files=export(a.data_dir,a.source_commit)
    with tarfile.open(fileobj=sys.stdout.buffer,mode="w|gz") as t:
        for name,content in sorted(files.items()):
            info=tarfile.TarInfo(name)
            info.mode=0o644
            info.size=len(content)
            t.addfile(info,io.BytesIO(content))
    print(f"Exported {len(files)} files; review before committing.",file=sys.stderr)

if __name__=="__main__":main()
