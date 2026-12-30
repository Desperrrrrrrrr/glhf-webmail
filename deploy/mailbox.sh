#!/bin/bash
# Ящики почтового сервера, настроенного deploy/mailserver-setup.sh (dovecot с файлом паролей + postfix).
#
#   mailbox.sh list                 все ящики
#   mailbox.sh add ivan             новый ящик ivan@<домен>, пароль спросит дважды
#   mailbox.sh passwd ivan          сменить пароль
#   mailbox.sh del ivan             убрать ящик (письма остаются на диске)
#   mailbox.sh del ivan --purge     убрать ящик вместе с письмами
#
# Имя можно писать целиком: ivan@example.com. Пароль без вопросов: MAILBOX_PASSWORD='...' mailbox.sh add ivan
set -euo pipefail
USERS=${HELPER_USERS:-/etc/dovecot/users}
VMAPS=${HELPER_VMAPS:-/etc/postfix/virtual_mailbox_maps}
BASE=$(postconf -h virtual_mailbox_base 2>/dev/null || true); BASE=${BASE:-/var/mail/vhosts}
DOMAIN=$(postconf -h virtual_mailbox_domains 2>/dev/null | tr ',' ' ' | awk '{print $1}')

die() { echo "ОШИБКА: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "запускать от root"
cmd=${1:-}; name=${2:-}

addr() {
  [ -n "$name" ] || die "не указано имя ящика"
  case "$name" in *@*) EMAIL=$name ;; *) [ -n "$DOMAIN" ] || die "домен не найден, укажите адрес целиком"; EMAIL=$name@$DOMAIN ;; esac
  EMAIL=$(echo "$EMAIL" | tr 'A-Z' 'a-z'); LOCAL=${EMAIL%@*}; DOM=${EMAIL#*@}
  echo "$LOCAL" | grep -Eq '^[a-z0-9]([a-z0-9._-]{0,30}[a-z0-9])?$' || die "имя ящика: a-z 0-9 . - _, до 32 знаков"
  echo "$DOM" | grep -Eq '^[a-z0-9.-]+\.[a-z]{2,}$' || die "странный домен: $DOM"
}
exists() { grep -q "^$(printf '%s' "$EMAIL" | sed 's/[.]/\\./g'):" "$USERS" 2>/dev/null; }
ask() {
  if [ -n "${MAILBOX_PASSWORD:-}" ]; then PW=$MAILBOX_PASSWORD; else
    read -rs -p "Пароль для $EMAIL: " PW; echo; read -rs -p "Ещё раз: " PW2; echo
    [ "$PW" = "$PW2" ] || die "пароли не совпали"
  fi
  [ "${#PW}" -ge 8 ] || die "пароль короче 8 знаков"
  HASH="{SHA512-CRYPT}$(printf '%s' "$PW" | openssl passwd -6 -stdin)"
}
drop() {   # убрать строку адреса из файла, сохранив права
  local f=$1 sep=$2 t; t=$(mktemp "$f.XXXXXX")
  awk -v e="$EMAIL" -v s="$sep" '{ split($0, a, s); if (a[1] != e) print }' "$f" > "$t"
  chown --reference="$f" "$t"; chmod --reference="$f" "$t"; mv "$t" "$f"
}

case "$cmd" in
  list)
    cut -d: -f1 "$USERS" ;;
  add)
    addr; exists && die "ящик $EMAIL уже есть"
    [ -e "$BASE/$DOM/$LOCAL" ] && die "папка $BASE/$DOM/$LOCAL уже есть: в ней чужие старые письма. Уберите её или выберите другое имя"
    ask
    echo "$EMAIL:$HASH" >> "$USERS"
    echo "$EMAIL  $DOM/$LOCAL/" >> "$VMAPS"; postmap "$VMAPS"
    echo "Создан ящик $EMAIL" ;;
  passwd)
    addr; exists || die "ящика $EMAIL нет"
    ask; drop "$USERS" ":"; echo "$EMAIL:$HASH" >> "$USERS"
    doveadm kick "$EMAIL" >/dev/null 2>&1 || true
    echo "Пароль $EMAIL изменён" ;;
  del)
    addr; exists || die "ящика $EMAIL нет"
    drop "$USERS" ":"; drop "$VMAPS" " "; postmap "$VMAPS"
    doveadm kick "$EMAIL" >/dev/null 2>&1 || true
    if [ "${3:-}" = "--purge" ]; then rm -rf "${BASE:?}/$DOM/$LOCAL"; echo "Ящик $EMAIL и его письма удалены"
    else echo "Ящик $EMAIL убран. Письма остались в $BASE/$DOM/$LOCAL"; fi ;;
  *)
    sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
