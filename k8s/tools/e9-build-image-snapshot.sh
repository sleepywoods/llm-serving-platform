#!/usr/bin/env bash
# 사용: bash k8s/tools/e9-build-image-snapshot.sh  (저장소 루트, Git Bash). 빌더 노드는 gpu-ebs-cache.yaml(SNAPSHOT_ID 비움)으로 띄움
# 빌더 노드(빈 xvdb에 vLLM 이미지가 pull된 GPU 노드)의 containerd 볼륨으로 EBS 스냅샷 생성
#   전제: gpt2-xl 파드가 그 노드에서 한 번 Ready가 된 상태 (이미지가 볼륨에 있음)
set -euo pipefail
export MSYS_NO_PATHCONV=1
P="--profile llm-platform --region us-east-1"
NODE=$(kubectl get nodes -l karpenter.sh/nodepool=gpu -o jsonpath='{.items[0].metadata.name}')
IID=$(kubectl get node "$NODE" -o jsonpath='{.spec.providerID}' | awk -F/ '{print $NF}')
echo "node=$NODE instance=$IID"
# 1) 파드를 내려도 Karpenter가 빈 노드를 지우지 않게
kubectl annotate node "$NODE" karpenter.sh/do-not-disrupt=true --overwrite
kubectl -n serving scale deploy/gpt2-xl --replicas=0
kubectl -n serving wait --for=delete pod -l app=gpt2-xl --timeout=180s || true
# 2) 노드에서 kubelet·containerd를 멈추고 파일 시스템을 얼림 → 일관된 스냅샷 (노드는 이후 버림)
#    systemd-run: kubelet이 멈추면 debug 파드 연결도 끊기므로 호스트 systemd가 대신 실행
kubectl debug node/"$NODE" --profile=sysadmin --image=public.ecr.aws/docker/library/busybox:1.37 -- \
  chroot /host systemd-run --unit=e9-freeze sh -c \
  'sleep 5; systemctl stop kubelet; systemctl stop containerd; sync; fsfreeze -f /var/lib/containerd; echo frozen $(date +%s) >> /var/log/e9-cache.log'
sleep 40
VOL=$(aws ec2 describe-instances $P --instance-ids "$IID" \
  --query "Reservations[0].Instances[0].BlockDeviceMappings[?DeviceName=='/dev/xvdb'].Ebs.VolumeId" --output text)
echo "volume=$VOL"
SNAP=$(aws ec2 create-snapshot $P --volume-id "$VOL" --description "E9 containerd cache: vllm-openai v0.35.0 (al2023@v20261210)" \
  --tag-specifications 'ResourceType=snapshot,Tags=[{Key=Project,Value=llm-serving-platform},{Key=Stage,Value=7-4},{Key=Name,Value=e9-containerd-vllm-v0.35.0}]' \
  --query SnapshotId --output text)
echo "snapshot=$SNAP"
T=$(date +%s)
until [ "$(aws ec2 describe-snapshots $P --snapshot-ids $SNAP --query 'Snapshots[0].State' --output text)" = completed ]; do sleep 20; done
echo "snapshot completed in $(( $(date +%s) - T )) s"
aws ec2 describe-snapshots $P --snapshot-ids $SNAP --query 'Snapshots[0].[VolumeSize,FullSnapshotSizeInBytes]' --output text
# 3) 빌더 노드 삭제 (Karpenter가 인스턴스 종료)
kubectl delete node "$NODE" --wait=false
echo "$SNAP" > results/e9/snapshot_id
