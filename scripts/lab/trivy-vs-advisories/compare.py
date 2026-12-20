"""Reconcile Trivy's native findings with the Advisories service's report for the same
image archive. Usage: compare.py NAME   (reads out/NAME.trivy.json and out/NAME.adv.json)"""
import json, re, sys
from collections import Counter, defaultdict

name = sys.argv[1]
trivy = json.load(open(f"out/{name}.trivy.json"))
adv = json.load(open(f"out/{name}.adv.json"))

def norm(n): return re.sub(r"[-_.]+", "-", n).lower()

T = defaultdict(dict)   # (pkg, ver) -> {id: record}
for r in trivy.get("Results", []):
    for v in r.get("Vulnerabilities") or []:
        ids = {v["VulnerabilityID"]}
        T[(norm(v["PkgName"]), v["InstalledVersion"])][v["VulnerabilityID"]] = {
            "ids": ids, "status": v.get("Status", ""), "fixed": v.get("FixedVersion", ""),
            "sev": v.get("Severity", ""), "class": r.get("Class", ""), "type": r.get("Type", ""),
            "source": (v.get("DataSource") or {}).get("ID", ""),
        }
A = defaultdict(dict)
for f in adv["findings"]:
    p = f["package"]
    ids = {f.get("id"), f.get("cve"), *(f.get("aliases") or [])} - {None, ""}
    A[(norm(p["name"]), p["version"])][f.get("cve") or f["id"]] = {"ids": ids, "fixed": f.get("fixed") or []}

both, t_only, a_only = [], [], []
for key in set(T) | set(A):
    tv, av = T.get(key, {}), A.get(key, {})
    matched_a = set()
    for tid, t in tv.items():
        hit = next((aid for aid, a in av.items() if t["ids"] & a["ids"] or tid in a["ids"]), None)
        if hit:
            both.append((key, tid)); matched_a.add(hit)
        else:
            t_only.append((key, tid, t))
    for aid, a in av.items():
        if aid not in matched_a:
            a_only.append((key, aid, a))

print(f"## {name}")
print(f"trivy findings {sum(len(v) for v in T.values())}, advisories findings {sum(len(v) for v in A.values())}")
print(f"both {len(both)}, trivy only {len(t_only)}, advisories only {len(a_only)}")
print("trivy-only by status:", dict(Counter(t["status"] for _, _, t in t_only)))
print("trivy-only by class/type:", dict(Counter((t["class"], t["type"]) for _, _, t in t_only)))
print("trivy-only by data source:", dict(Counter(t["source"] for _, _, t in t_only)))
print("trivy-only severity:", dict(Counter(t["sev"] for _, _, t in t_only)))
cov = [(c["ecosystem"], c["source"], c.get("packages")) for c in adv.get("coverage", [])]
print("advisories coverage:", cov)
print("both by type:", dict(Counter(next((t["type"] for k, i in [(k, i)] for t in [T[k][i]]), "") for k, i in both)))
json.dump({"both": len(both), "trivy_only": [(list(k), i, t["status"], t["fixed"], t["sev"], t["type"]) for k, i, t in t_only],
           "adv_only": [(list(k), i, a["fixed"]) for k, i, a in a_only]}, open(f"out/{name}.diff.json", "w"), indent=1)
