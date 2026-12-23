#!/bin/bash
# Installs everything. Safe to run again: it continues where it stopped.
# To change the saved LDAP password: ./setup.sh --ldap-password
set -euo pipefail
cd "$(dirname "$0")"
say()  { echo; echo "==> $*"; }
fail() { echo; echo "STOPPED: $*" >&2; exit 1; }
K="kubectl -n llm"

say "1/6 Checking your computer and cluster"
for c in kubectl envsubst openssl; do command -v $c >/dev/null || fail "please install $c"; done
for f in ca.crt tls.crt tls.key; do [ -s $f ] || fail "put $f in this folder"; done
set -a; . ./settings.env; set +a
[ "$LLM_HOST" != llm.example.com ] || fail "please edit settings.env first"
gpus=$(kubectl get node "$NODE_NAME" -o jsonpath='{.status.allocatable.nvidia\.com/gpu}') || fail "node $NODE_NAME not found"
[ "${gpus:-0}" -ge 1 ] || fail "Kubernetes sees no GPU on $NODE_NAME (see the guide)"
kubectl get storageclass "$STORAGE_CLASS" >/dev/null || fail "storage class not found"
kubectl get ingressclass "$INGRESS_CLASS" >/dev/null || fail "ingress class not found"

fill() { envsubst "$(grep -oE '^[A-Z_]+=' settings.env | sort -u | sed 's/=//; s/.*/${&}/' | tr '\n' ' ')" < "$1"; }
put()  { "$@" --dry-run=client -o yaml | kubectl apply -f - ; }

say "2/6 Storage and model download (starts in the background)"
if $K get job download-model >/dev/null 2>&1; then echo "Download was already started."
else fill k8s/1-storage.yaml | kubectl apply -f -; fi

say "3/6 Passwords and certificates"
if $K get secret llm-secrets >/dev/null 2>&1; then
  echo "Passwords already exist. Keeping them."
  if [ "${1:-}" = "--ldap-password" ]; then
    read -rsp "New password of the read-only LDAP account: " LDAP_PW; echo
    printf '{"data":{"LDAP_BIND_PASSWORD":"%s"}}' "$(printf %s "$LDAP_PW" | base64 | tr -d '\n')" \
      | $K patch secret llm-secrets --type=merge --patch-file=/dev/stdin
  fi
else
  read -rsp "Password of the read-only LDAP account: " LDAP_PW; echo
  tmp=$(umask 077; mktemp); trap 'rm -f "$tmp"' EXIT
  { echo "LITELLM_MASTER_KEY=sk-$(openssl rand -hex 32)"
    echo "LITELLM_SALT_KEY=sk-$(openssl rand -hex 32)"
    echo "SGLANG_KEY=$(openssl rand -hex 32)"
    echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)"
    echo "LDAP_BIND_PASSWORD=$LDAP_PW"; } > "$tmp"
  $K create secret generic llm-secrets --from-env-file="$tmp"
fi
put $K create secret tls llm-tls --cert=tls.crt --key=tls.key
put $K create configmap ldap-ca --from-file=ca.crt
put $K create configmap portal-code --from-file=portal.py

say "4/6 LiteLLM, database and login page"
fill k8s/2-app.yaml | kubectl apply -f -
$K rollout restart deploy/portal
$K rollout status statefulset/db --timeout=10m
$K rollout status deploy/litellm --timeout=15m
$K rollout status deploy/portal --timeout=10m
$K exec deploy/portal -- python3 /portal/portal.py --check || fail "LDAP does not work yet. Fix settings.env and run ./setup.sh again"

say "5/6 Waiting for the model download (129 GB, this can take hours)"
echo "To watch it, run in another window: $K logs -f job/download-model"
$K wait --for=condition=complete job/download-model --timeout=24h || fail "see: $K logs job/download-model"

say "6/6 Starting the model on one H200 (first start can take up to an hour)"
fill k8s/3-model.yaml | kubectl apply -f -
$K rollout status deploy/sglang --timeout=65m || fail "see: $K logs deploy/sglang"

say "Finished. Open https://$LLM_HOST and log in."
