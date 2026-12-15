"""Helm 차트가 만든 YAML이 이전(손으로 쓴) YAML과 같은 뜻인지 비교한다.
주석·순서가 아니라 값을 비교하고, 다른 경로만 출력한다. 이전 YAML은 git 커밋에서 읽는다.

    helm template ... > out.yaml
    python charts/compare_with_raw.py out.yaml <이전 파일 경로>... [--ref 4069851] [--set 이름=값 (envsubst 자리)]
"""
import argparse
import json
import subprocess
import sys

import yaml

ap = argparse.ArgumentParser()
ap.add_argument("rendered")
ap.add_argument("raw", nargs="+")
ap.add_argument("--ref", default="4069851")
ap.add_argument("--set", action="append", default=[])
a = ap.parse_args()


def docs(text):
    return {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(text) if d}


def flat(x, path=""):
    if isinstance(x, dict):
        for k, v in x.items():
            yield from flat(v, f"{path}.{k}")
    elif isinstance(x, list):
        named = all(isinstance(i, dict) and "name" in i for i in x)
        for n, i in enumerate(x):
            if named:
                yield from flat(i, f"{path}[{i['name']}]")
            elif path.endswith(".args"):      # 인자는 순서가 뜻을 바꾸지 않음 (첫 인자 = 모델은 따로 표시)
                yield (f"{path}[model]" if n == 0 else f"{path}[{i}]"), i
            else:
                yield from flat(i, f"{path}[{n}]")
    else:
        if isinstance(x, str) and x.startswith("{"):
            x = json.dumps(json.loads(x), sort_keys=True)
        yield path, x.strip() if isinstance(x, str) else x


old = {}
for f in a.raw:
    t = subprocess.run(["git", "show", f"{a.ref}:{f}"], capture_output=True, check=True).stdout.decode("utf-8")
    for s in a.set:
        k, v = s.split("=", 1)
        t = t.replace("${" + k + "}", v)
    old |= docs(t)
new = docs(open(a.rendered, encoding="utf-8").read())
diffs = same = 0
for key in sorted(old.keys() | new.keys()):
    if key not in new or key not in old:
        print(f"{'이전에만' if key not in new else '차트에만'} 있음: {key[0]}/{key[1]}")
        diffs += 1
        continue
    o, n = dict(flat(old[key])), dict(flat(new[key]))
    for p in sorted(o.keys() | n.keys()):
        if o.get(p) == n.get(p):
            same += 1
        else:
            diffs += 1
            print(f"{key[0]}/{key[1]} {p}: {o.get(p, '(없음)')} → {n.get(p, '(없음)')}")
print(f"같은 항목 {same}, 다른 항목 {diffs}")
sys.exit(0)
