#!/usr/bin/env bash
# Keep asking Oracle for an Always Free Ampere A1 VM until one is free, then stop.
# Run in OCI Cloud Shell (already authenticated):  bash oci-retry-launch.sh
# Safe to re-run: it exits immediately if the 'trip-planner' instance already exists.
set -uo pipefail

VCN_ID="ocid1.vcn.oc1.iad.amaaaaaayw4ilmqazd4bhablegmkt7e4nevumfcifkx3o2nlgator5axfura"
NAME="trip-planner"
OCPUS="${OCPUS:-1}"
MEM_GB="${MEM_GB:-6}"
SLEEP="${SLEEP:-60}"
PUBKEY='ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQCzxj8uQQ130UbSV5wSYzO6RVMs6eG6utdzQUiR+bK2rQs9T1v3M7LymK3xnfXvKu/2BEssBEq+/CRbcUqVIeR9NID0SRpXjCVigV+LtrznOPBR0evEX2ztufibLolNiFE4LylV4GBtzUT49mnAi5LH9D0P5QbmsW+c2NOLr/DcuJv8DC2mYsVp/LLVrtdwfS66l8DPQzMK5sxCwlJIPIO0zmIt1AsSCsrwB3DZDGrVUsvHDIdrQqRZpAgwDsFBEHHxTKldmS0DLXLeBXoPaF2K0L3p/1n/dNGkb+AE5j0jKCYcaiWMxiLn0RU+iZPk0h4y/fYDe0X9R8eYUK+7afsR ssh-key-2026-11-17'

echo "$PUBKEY" > "$HOME/trip-planner.pub"
C=$(oci network vcn get --vcn-id "$VCN_ID" --query 'data."compartment-id"' --raw-output)
SUBNET=$(oci network subnet list -c "$C" --vcn-id "$VCN_ID" --all \
  --query 'data[?"prohibit-public-ip-on-vnic"==`false`].id | [0]' --raw-output)
IMG=$(oci compute image list -c "$C" --operating-system "Canonical Ubuntu" --operating-system-version "24.04" \
  --shape VM.Standard.A1.Flex --sort-by TIMECREATED --sort-order DESC --all --query 'data[0].id' --raw-output)
mapfile -t ADS < <(oci iam availability-domain list -c "$C" --query 'data[].name' --raw-output | jq -r '.[]')

echo "compartment: ${C:0:30}..."; echo "subnet: ${SUBNET:0:40}..."; echo "image: ${IMG:0:40}..."; echo "ADs: ${ADS[*]}"
[ -n "$SUBNET" ] && [ -n "$IMG" ] && [ ${#ADS[@]} -gt 0 ] || { echo "setup lookup failed"; exit 1; }

exists() {
  oci compute instance list -c "$C" --display-name "$NAME" --all \
    --query 'data[?"lifecycle-state"!=`TERMINATED` && "lifecycle-state"!=`TERMINATING`].id | [0]' --raw-output 2>/dev/null | grep -q ocid1
}

tries=0
while true; do
  if exists; then echo "Instance '$NAME' exists. Done."; break; fi
  for AD in "${ADS[@]}"; do
    tries=$((tries+1))
    out=$(oci compute instance launch -c "$C" --availability-domain "$AD" --display-name "$NAME" \
      --shape VM.Standard.A1.Flex --shape-config "{\"ocpus\":$OCPUS,\"memoryInGBs\":$MEM_GB}" \
      --image-id "$IMG" --subnet-id "$SUBNET" --assign-public-ip true \
      --ssh-authorized-keys-file "$HOME/trip-planner.pub" 2>&1)
    if [ $? -eq 0 ]; then
      echo; echo "######## SUCCESS in $AD after $tries attempts at $(date) ########"
      echo "$out" | jq -r '.data.id'
      break 2
    fi
    msg=$(echo "$out" | grep -oE 'Out of (host )?capacity|TooManyRequests|NotAuthorized[A-Za-z]*|LimitExceeded|InternalError' | head -1)
    echo "$(date '+%m-%d %H:%M:%S') try $tries ${AD##*-} -> ${msg:-$(echo "$out" | tail -1 | cut -c1-120)}"
    [ "$msg" = "TooManyRequests" ] && sleep 30
  done
  sleep "$SLEEP"
done
