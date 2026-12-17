#!/usr/bin/env bash
# E19 상시 요청 Job 시작 (Git Bash, 저장소 루트): bash k8s/test/e19-probe.sh <이름> <모델 ID> <초당 요청 수> <초>
#   결과: kubectl -n serving logs job/e19-<이름>
#   SA·비밀 클래스는 loadtest-job.yaml의 앞 두 문서를 그대로 씀
set -euo pipefail
export MSYS_NO_PATHCONV=1
NAME=$1 MODEL=$2 RATE=$3 DUR=$4
TAG=$(git log -1 --format=%H -- loadtest/vllm_client.py loadtest/vllm_sweep.py loadtest/Dockerfile.client onboarding/measure.py onboarding/decide.py onboarding/catalog.json | cut -c1-12)
awk '/^---/{n++} n<2' k8s/test/loadtest-job.yaml | kubectl apply -f - >/dev/null
kubectl -n serving create configmap e19-probe --from-file=k8s/test/e19_probe.py --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl apply -f - <<Y
apiVersion: batch/v1
kind: Job
metadata: { name: e19-$NAME, namespace: serving }
spec:
  backoffLimit: 0
  ttlSecondsAfterFinished: 86400
  template:
    metadata: { labels: { app: loadtest } }
    spec:
      restartPolicy: Never
      serviceAccountName: loadtest
      affinity:
        nodeAffinity:
          requiredDuringSchedulingIgnoredDuringExecution:
            nodeSelectorTerms: [{ matchExpressions: [{ key: karpenter.sh/nodepool, operator: DoesNotExist }] }]
      containers:
        - name: probe
          image: 547476790396.dkr.ecr.us-east-1.amazonaws.com/loadtest-client:$TAG
          command: ["sh", "-c", 'LLM_API_KEY=\$(head -n1 /etc/loadtest/api-key) exec python /probe/e19_probe.py "\$@"', "--"]
          args: ["http://router.serving", "$MODEL", "$RATE", "$DUR"]
          resources: { requests: { cpu: 200m, memory: 128Mi } }
          volumeMounts: [{ name: api-keys, mountPath: /etc/loadtest, readOnly: true }, { name: probe, mountPath: /probe }]
      volumes:
        - { name: probe, configMap: { name: e19-probe } }
        - name: api-keys
          csi: { driver: secrets-store.csi.k8s.io, readOnly: true, volumeAttributes: { secretProviderClass: loadtest-api-key } }
Y
