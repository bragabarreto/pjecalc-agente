#!/bin/bash
# publica.sh — roda NA VM, na pasta do projeto, ao fim do deploy: constrói, sobe
# e confere se o site responde pelo endereço HTTPS. A porta 8000 fica fechada
# para fora; se o HTTPS não alcançar o aplicativo assim, reabre-a e acusa erro,
# para o site não sair do ar por causa da mudança.
set -euo pipefail

SITE="${SITE:-147.15.26.201.sslip.io}"
TENTATIVAS="${TENTATIVAS:-36}"   # 36 x 5 s = 3 min
INTERVALO="${INTERVALO:-5}"

# --resolve: vai ao Caddy desta máquina, sem depender de a VM alcançar o próprio
# IP público, e ainda confere o certificado do endereço.
responde() {
    [ "$(curl -s -m 10 -o /dev/null -w '%{http_code}' \
         --resolve "$SITE:443:127.0.0.1" "https://$SITE/login" || true)" = "200" ]
}

espera() {
    for _ in $(seq 1 "$TENTATIVAS"); do
        if responde; then return 0; fi
        sleep "$INTERVALO"
    done
    return 1
}

[ ! -f .env ] || chmod 600 .env
docker compose build pjecalc
docker compose up -d

if espera; then
    echo "OK: https://$SITE responde; portas 8000 e 9257 só nesta máquina."
    exit 0
fi

echo "ERRO: https://$SITE não respondeu com a porta 8000 fechada. Reabrindo." >&2
printf '\nAPP_BIND=0.0.0.0\n' >> .env
docker compose up -d
exit 1
