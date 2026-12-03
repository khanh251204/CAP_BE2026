#!/bin/sh
# Tạo chứng chỉ tự ký để THỬ NGHIỆM HTTPS (trình duyệt sẽ cảnh báo). Production dùng Let's Encrypt.
# Cách dùng: sh deploy/nginx/gen-self-signed.sh api.example.com
set -e
DOMAIN="${1:-localhost}"
DIR="$(dirname "$0")/certs"
mkdir -p "$DIR"
openssl req -x509 -nodes -newkey rsa:2048 -days 365 \
  -keyout "$DIR/privkey.pem" -out "$DIR/fullchain.pem" \
  -subj "/CN=$DOMAIN" -addext "subjectAltName=DNS:$DOMAIN"
echo "Đã tạo $DIR/fullchain.pem và $DIR/privkey.pem cho $DOMAIN"
