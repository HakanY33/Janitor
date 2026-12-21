#!/usr/bin/env bash
# Janitor vs RC Hawk — Google Cloud VM (Ubuntu 24.04, e2-micro europe-west1) Tek Komut Kurulum
set -euo pipefail

APP_DIR="$HOME/Janitor"
REPO_URL="https://github.com/HakanY33/Janitor.git"
USER_NAME="$(whoami)"

echo "==> 1/5: 2 GB Swap kontrol ediliyor (e2-micro 1 GB RAM güvenliği için)..."
if ! swapon --show | grep -q "/swapfile"; then
  sudo fallocate -l 2G /swapfile
  sudo chmod 600 /swapfile
  sudo mkswap /swapfile
  sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

echo "==> 2/5: Sistem paketleri (python3, venv, git) kuruluyor..."
sudo apt-get update -y
sudo apt-get install -y python3 python3-venv python3-pip git

echo "==> 3/5: Repo klonlanıyor / güncelleniyor..."
if [ ! -d "$APP_DIR/.git" ]; then
  git clone "$REPO_URL" "$APP_DIR"
else
  cd "$APP_DIR" && git pull --ff-only origin main
fi

cd "$APP_DIR"
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

echo "==> 4/5: .env kontrolü..."
if [ ! -f "$APP_DIR/.env" ]; then
  cp "$APP_DIR/.env.example" "$APP_DIR/.env"
  chmod 600 "$APP_DIR/.env"
  echo "UYARI: $APP_DIR/.env oluşturuldu. Başlatmadan önce API/Telegram/Token bilgilerini içine yazın!"
fi

echo "==> 5/5: systemd servisi (janitor-arena.service) kuruluyor..."
SERVICE_FILE="/etc/systemd/system/janitor-arena.service"
sudo tee "$SERVICE_FILE" >/dev/null <<EOF
[Unit]
Description=Janitor (1H Cross FullX VST) vs RC Hawk V4.0 (15m) Arena Bot + Live Web Dashboard
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$USER_NAME
WorkingDirectory=$APP_DIR
ExecStart=$APP_DIR/.venv/bin/python -u -m scripts.arena --watch --serve --port 8080 --vst-demo --full-lev --equity 10 --risk 5 --max-lev 5 --max-pos 4 --min-vol 500000 --hawk-top 50
Restart=always
RestartSec=20
MemoryMax=750M
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable janitor-arena.service

echo ""
echo "========================================================================"
echo " KURULUM TAMAMLANDI!"
echo " 1) nano ~/Janitor/.env  ile anahtarlarını ve ARENA_WEB_TOKEN değerini gir"
echo " 2) sudo systemctl restart janitor-arena"
echo " 3) journalctl -u janitor-arena -f  ile canlı logları izle"
echo "========================================================================"
