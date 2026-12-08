#!/bin/bash
# =====================================================
# CRYPTO 4H BOT — AWS EC2 (Ubuntu) KURULUMU  [DOCKER]
# =====================================================
# Neden Docker?
#   Sunucudaki sistem Python'u 3.14, bot ise pandas==2.2.3 /
#   numpy==2.1.3 (Python 3.11 icin derlenmis wheel) kullaniyor.
#   3.14 icin o sürümlerin wheel'i YOK -> venv kurulumu patlar.
#   Dockerfile.4h (python:3.11-slim) Railway ile birebir ayni
#   ortami kurar -> davranis ayni kalir.
#
# Kullanim:
#   sudo ./setup_aws.sh
#   (Kod ~/bots icinde olmali: rsync ile kopyala ya da REPO_URL ver)

set -e

PROJECT_DIR="/home/ubuntu/bots"
IMAGE_NAME="crypto-bot"
CONTAINER_NAME="crypto-bot"
REPO_URL="${REPO_URL:-}"

echo ""
echo "=============================================================="
echo "  CRYPTO 4H BOT — AWS (EC2 / Ubuntu) KURULUMU  [DOCKER]"
echo "=============================================================="
echo ""

# 1) Docker + git
echo "[1/6] Docker kuruluyor..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq docker.io git curl
systemctl enable --now docker >/dev/null 2>&1 || true
echo "      OK ($(docker --version))"

# 2) Proje klasoru + kod
echo "[2/6] Proje klasoru hazirlaniyor: $PROJECT_DIR"
mkdir -p "$PROJECT_DIR"
if [ ! -f "$PROJECT_DIR/requirements.txt" ]; then
    if [ -n "$REPO_URL" ]; then
        git clone "$REPO_URL" "$PROJECT_DIR"
    else
        echo "      HATA: Kod bulunamadi."
        echo "      rsync ile kopyala ya da:  sudo REPO_URL=https://github.com/MehmetAkifUrgen/bots.git ./setup_aws.sh"
        exit 1
    fi
fi
cd "$PROJECT_DIR"
echo "      OK"

# 3) .env kontrolu (docker --env-file tirnaklari degerin parcasi sayar -> temizle)
echo "[3/6] .env kontrolu..."
if [ -f "$PROJECT_DIR/.env" ]; then
    chmod 600 "$PROJECT_DIR/.env"
    sed -i -E 's/^([A-Za-z_][A-Za-z0-9_]*=)"(.*)"[[:space:]]*$/\1\2/' "$PROJECT_DIR/.env"
    echo "      OK ($(grep -c '=' "$PROJECT_DIR/.env") degisken, tirnaklar temizlendi)"
else
    echo "      HATA: .env yok. Olustur:  nano $PROJECT_DIR/.env"
    echo "      Icerik (TIRNAKSIZ yaz — quotes sart degil):"
    echo "        TELEGRAM_BOT_TOKEN=..."
    echo "        TELEGRAM_CHAT_ID=..."
    echo "        BINANCE_API_KEY=..."
    echo "        BINANCE_API_SECRET=..."
    echo "        BINANCE_MARKET=papi"
    echo "        AUTO_TRADE=true"
    echo "      NOT: BINANCE_PROXY_URL / FIXIE_URL / HTTPS_PROXY EKLEME (sabit Elastic IP)."
    exit 1
fi

# 4) Docker image (python:3.11-slim + sabit bagimliliklar)
echo "[4/6] Docker image derleniyor (python:3.11-slim)..."
if ! docker build -f Dockerfile.4h -t "$IMAGE_NAME" . >/tmp/docker_build.log 2>&1; then
    echo "      HATA: build basarisiz. Son satirlar:"
    tail -20 /tmp/docker_build.log
    exit 1
fi
echo "      OK"

# 5) Container baslat
echo "[5/6] Container baslatiliyor..."
docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
docker run -d \
    --name "$CONTAINER_NAME" \
    --restart always \
    --env-file "$PROJECT_DIR/.env" \
    "$IMAGE_NAME" >/dev/null
sleep 5
echo "      OK"

# 6) Durum
echo "[6/6] Durum:"
docker ps --filter "name=$CONTAINER_NAME" --format "      {{.Names}}  {{.Status}}"
echo ""
echo "--------------------------------------------------------------"
echo "  Log    : sudo docker logs -f $CONTAINER_NAME"
echo "  Durdur : sudo docker stop $CONTAINER_NAME"
echo "  Baslat : sudo docker start $CONTAINER_NAME"
echo "  Guncelle (kod degisince): rsync ile kopyala -> sudo ./setup_aws.sh"
echo "--------------------------------------------------------------"
echo ""
echo "  Beklenen log: '[GERÇEK (Binance)] Canli senkron: ...'"
echo "  401 (-2015) goruyorsan Elastic IP Binance whitelist'inde degil demektir."
echo ""
