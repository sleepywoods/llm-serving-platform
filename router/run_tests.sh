#!/usr/bin/env bash
# 라우터 테스트를 깨끗한 컨테이너에서 실행 (CI와 같은 Python 버전). 저장소 루트에서: bash router/run_tests.sh
set -euo pipefail
export MSYS_NO_PATHCONV=1
ROOT=$(pwd -W 2>/dev/null || pwd)
docker run --rm -v "$ROOT/router:/w:ro" -w /tmp python:3.11-slim sh -c \
  'cp /w/*.py . && pip install -q --root-user-action=ignore -r /w/requirements.txt -r /w/requirements-test.txt && python -m pytest -q -p no:cacheprovider test_app.py'
