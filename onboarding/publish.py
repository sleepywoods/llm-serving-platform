"""온보딩 5단계: 결정 결과를 배포 제안 브랜치로 올린다. 배포는 사람이 PR을 승인(merge)해야 시작된다.

  python onboarding/publish.py <워크플로 이름>      1차: deploy/<이름>.yaml + 근거 문서 → 브랜치 onboard/<이름>
  python onboarding/publish.py --register <이름>    2차: 모델이 Ready가 된 뒤 라우터 목록에 한 줄 → 브랜치 onboard/<이름>-route
둘로 나눈 이유: 모델은 준비에 수 분 걸리는데 라우터는 바로 바뀜 → 한 번에 하면 그동안 새 모델 요청이 실패
작업 중인 폴더를 건드리지 않게 임시 worktree에서 커밋. GitHub 토큰을 따로 쓰지 않음 (평소의 git push 권한)
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = "https://github.com/sleepywoods/llm-serving-platform"
NAME = re.compile(r"[a-z][a-z0-9-]{1,30}")   # 쿠버네티스 이름이자 파일 이름


def sh(*cmd, cwd=None):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        sys.exit(f"실패: {' '.join(cmd[:4])}\n{r.stderr}")
    return r.stdout


def decide_outputs(nodes):
    """묶음(StepGroup) 노드에는 templateName이 없음 → get으로 찾음"""
    node = next(n for n in nodes.values() if n.get("templateName") == "decide" and n["type"] == "Pod")
    return {p["name"]: p["value"] for p in node["outputs"]["parameters"]}


def workflow_outputs(name):
    wf = json.loads(sh("kubectl", "-n", "onboarding", "get", "workflow", name, "-o", "json"))
    if wf["status"]["phase"] != "Succeeded":
        sys.exit(f"워크플로가 성공 상태가 아님: {wf['status']['phase']}")
    out = decide_outputs(wf["status"]["nodes"])
    return json.loads(out["decision"]), out["values"], out["report"]


def add_route(text, model_id, release):
    """models: 블록의 마지막 줄 뒤에 추가 (주석을 보존하려고 YAML을 다시 쓰지 않음)"""
    lines = text.splitlines()
    i = lines.index("models:") + 1
    while i < len(lines) and lines[i].startswith("  "):
        if lines[i].strip().startswith(f"{model_id}:"):
            sys.exit(f"이미 등록됨: {model_id}")
        i += 1
    lines.insert(i, f"  {model_id}: {release}")
    return "\n".join(lines) + "\n"


def push(branch, files, message, trailer=None):
    sh("git", "fetch", "-q", "origin", "main")
    with tempfile.TemporaryDirectory() as d:
        wt = (Path(d) / "wt").resolve().as_posix()
        # 저장소가 exFAT(소유자 기록 없음)에 있으면 git이 새 worktree를 거부 → 방금 만든 이 폴더만, 이 명령에서만 허용
        git = ("git", "-c", f"safe.directory={wt}")
        sh("git", "worktree", "add", "-q", "--detach", wt, "origin/main")
        try:
            for path, make in files.items():
                f = Path(wt) / path
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(make(f), encoding="utf-8", newline="\n")
                sh(*git, "add", path, cwd=wt)
            sh(*git, "commit", "-q", "-m", message, *(["--trailer", trailer] if trailer else []), cwd=wt)
            sh(*git, "push", "-q", "--force-with-lease", "origin", f"HEAD:refs/heads/{branch}", cwd=wt)
        finally:
            sh("git", "worktree", "remove", "--force", wt)
    print(f"PR 만들기: {REPO}/compare/main...{branch}?expand=1")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("target")
    p.add_argument("--register", action="store_true")
    p.add_argument("--trailer", help="커밋 메시지 끝에 붙일 줄 (예: Co-Authored-By: ...)")
    a = p.parse_args()
    if a.register:
        name = a.target
        if not NAME.fullmatch(name):
            sys.exit("이름 형식이 틀림")
        dep = json.loads(sh("kubectl", "-n", "serving", "get", "deploy", name, "-o", "json"))
        if not dep["status"].get("readyReplicas"):
            sys.exit(f"{name}에 Ready 파드가 없음 → 등록하면 요청이 실패함")
        model = re.search(r"^  id: (\S+)", sh("git", "show", f"origin/main:deploy/{name}.yaml"), re.M).group(1)
        push(f"onboard/{name}-route", {"deploy/router.yaml": lambda f: add_route(f.read_text(encoding="utf-8"), model, name)},
             f"onboard: route {model} to {name}", a.trailer)
        return
    decision, values, report = workflow_outputs(a.target)
    print(report)
    if decision["status"] != "ok":
        sys.exit("배포 제안을 만들지 않음: " + decision["reason"])
    name = decision["request"]["name"]
    if not NAME.fullmatch(name) or name == "router":
        sys.exit("이름 형식이 틀림")
    push(f"onboard/{name}", {
        f"deploy/{name}.yaml": lambda _: values,
        f"docs/onboarding/{name}.md": lambda _: report,
        f"docs/onboarding/{name}.json": lambda _: json.dumps(decision, ensure_ascii=False, indent=1) + "\n",
    }, f"onboard: {decision['request']['model']} on {decision['winner']} x{decision['replicas']}", a.trailer)


if __name__ == "__main__":
    main()
