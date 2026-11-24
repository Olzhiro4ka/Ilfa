#!/usr/bin/env bash
# Run separately on each dedicated Linux server as root.
set -euo pipefail
umask 077
version='v1.34.5+k3s1'
mode=${1:?use init or join}
: "${K3S_NODE_NAME:?private node name}"
: "${K3S_PRIVATE_IP:?private IPv4 for this node}"
: "${K3S_PRIVATE_IFACE:?private interface}"
: "${K3S_API_ADDRESS:?private API VIP or DNS name}"
: "${K3S_DATA_DIR:=/srv/ilfa-ssd/k3s}"
: "${K3S_TOKEN_FILE:=/run/secrets/ilfa-k3s-token}"
[[ $EUID == 0 ]]
[[ $mode == init || $mode == join ]]
if [[ $mode == join ]]; then
  : "${K3S_JOIN_ADDRESS:?private address of the first server}"
fi
[[ $K3S_DATA_DIR =~ ^/[a-zA-Z0-9._/-]+$ ]]
[[ -s $K3S_TOKEN_FILE ]]
[[ -z $(find "$K3S_DATA_DIR" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null) ]]
[[ ! -e /etc/rancher/k3s/config.yaml ]]
[[ $(lsblk -no ROTA "$(findmnt -n -o SOURCE -T "$(dirname "$K3S_DATA_DIR")")") == 0 ]] ||
  { echo "Mount the SSD backing K3S_DATA_DIR first" >&2; exit 1; }
ip -o -4 addr show dev "$K3S_PRIVATE_IFACE" | awk '{print $4}' |
  cut -d/ -f1 | grep -Fxq "$K3S_PRIVATE_IP"
case $(uname -m) in
  x86_64) binary=k3s; platform=amd64 ;;
  aarch64) binary=k3s-arm64; platform=arm64 ;;
  *) echo "Unsupported architecture" >&2; exit 1 ;;
esac
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
release="https://github.com/k3s-io/k3s/releases/download/${version}"
curl -fsSL "$release/$binary" -o "$work/$binary"
curl -fsSL "$release/sha256sum-$platform.txt" -o "$work/checksums"
(cd "$work"; awk -v name="$binary" '$2 == name {print}' checksums | sha256sum --check --strict)
install -m 0755 "$work/$binary" /usr/local/bin/k3s
install -d -m 0700 /etc/rancher/k3s "$K3S_DATA_DIR"
install -m 0600 "$K3S_TOKEN_FILE" /etc/rancher/k3s/server-token
cat > /etc/rancher/k3s/config.yaml <<CONFIG
node-name: "$K3S_NODE_NAME"
node-ip: "$K3S_PRIVATE_IP"
advertise-address: "$K3S_PRIVATE_IP"
flannel-iface: "$K3S_PRIVATE_IFACE"
flannel-backend: wireguard-native
secrets-encryption: true
data-dir: "$K3S_DATA_DIR"
token-file: /etc/rancher/k3s/server-token
tls-san:
  - "$K3S_API_ADDRESS"
etcd-snapshot-schedule-cron: "0 */6 * * *"
etcd-snapshot-retention: 8
CONFIG
if [[ $mode == init ]]; then
  echo 'cluster-init: true' >> /etc/rancher/k3s/config.yaml
else
  echo "server: https://$K3S_JOIN_ADDRESS:6443" >> /etc/rancher/k3s/config.yaml
fi
cat > /etc/systemd/system/k3s.service <<UNIT
[Unit]
Description=K3s server
Wants=network-online.target
After=network-online.target
RequiresMountsFor=$K3S_DATA_DIR
[Service]
Type=notify
ExecStartPre=-/sbin/modprobe overlay
ExecStartPre=/sbin/modprobe wireguard
ExecStart=/usr/local/bin/k3s server
KillMode=process
Delegate=yes
LimitNOFILE=1048576
TasksMax=infinity
Restart=always
RestartSec=5
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now k3s
