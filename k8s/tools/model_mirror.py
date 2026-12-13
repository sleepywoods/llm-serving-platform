"""HF Hub → S3 모델 복사 (클러스터 안 Job에서 실행)

사용: python model_mirror.py <HF 모델 ID> <커밋 sha> <버킷>
- 디스크에 저장하지 않고 HTTP 응답을 그대로 S3 멀티파트 업로드로 흘려보냄 (시스템 노드 디스크 30 GiB 보호)
- 흘려보내면서 sha256·크기를 계산해 HF가 공개한 값과 비교 → 다르면 실패 (잘못 받은 가중치로 서빙하지 않음)
- 마지막에 manifest.json(파일·크기·sha256)을 올림 = "복사 완료" 표시. 받는 쪽은 manifest가 있는 리비전만 사용
"""
import hashlib
import json
import os
import sys
import time

import boto3
import requests
from boto3.s3.transfer import TransferConfig

DEFAULT_FILES = "config.json,generation_config.json,merges.txt,model.safetensors,tokenizer.json,tokenizer_config.json,vocab.json"


class HashingReader:
    """읽히는 바이트를 그대로 넘기면서 sha256과 길이를 누적 (S3 업로드가 순서대로 읽음)"""

    def __init__(self, raw):
        self.raw, self.h, self.n = raw, hashlib.sha256(), 0

    def read(self, size=-1):
        b = self.raw.read(size)
        self.h.update(b)
        self.n += len(b)
        return b


def main():
    repo, rev, bucket = sys.argv[1:4]
    files = os.environ.get("FILES", DEFAULT_FILES).split(",")
    prefix = f"models/{repo}/{rev}/"

    info = requests.get(f"https://huggingface.co/api/models/{repo}/revision/{rev}",
                        params={"blobs": "true"}, timeout=30).json()
    if info.get("sha") != rev:
        sys.exit(f"revision mismatch: {info.get('sha')} != {rev}")
    meta = {s["rfilename"]: s for s in info["siblings"]}

    s3 = boto3.client("s3")
    # 64 MiB 조각 × 동시 8개: 메모리 약 0.5 GiB 안에서 업로드 병렬화
    cfg = TransferConfig(multipart_chunksize=64 * 1024 * 1024, max_concurrency=8)
    manifest = {"repo": repo, "revision": rev, "files": {}}
    t_all = time.time()
    for f in files:
        t0 = time.time()
        url = f"https://huggingface.co/{repo}/resolve/{rev}/{f}"
        # identity: 압축 전송을 끄고 원본 바이트를 그대로 받아 해시를 비교
        with requests.get(url, stream=True, timeout=60, headers={"Accept-Encoding": "identity"}) as r:
            r.raise_for_status()
            rd = HashingReader(r.raw)
            s3.upload_fileobj(rd, bucket, prefix + f, Config=cfg)
        want_size = meta[f].get("size")
        want_sha = (meta[f].get("lfs") or {}).get("sha256")  # LFS 파일(가중치)만 공개 sha256이 있음
        got_sha = rd.h.hexdigest()
        if rd.n != want_size or (want_sha and got_sha != want_sha):
            sys.exit(f"{f}: size {rd.n} vs {want_size}, sha {got_sha[:12]} vs {str(want_sha)[:12]}")
        dt = time.time() - t0
        manifest["files"][f] = {"size": rd.n, "sha256": got_sha}
        print(f"{f:28s} {rd.n / 1e6:9.1f} MB {dt:6.1f} s {rd.n / 1e6 / max(dt, 1e-3):7.1f} MB/s"
              f"{'  sha256 ok' if want_sha else ''}", flush=True)

    s3.put_object(Bucket=bucket, Key=prefix + "manifest.json",
                  Body=json.dumps(manifest, indent=1).encode(), ContentType="application/json")
    print(f"done: s3://{bucket}/{prefix} ({time.time() - t_all:.0f} s)")


if __name__ == "__main__":
    main()
