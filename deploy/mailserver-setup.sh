#!/bin/bash
# Почтовый сервер с нуля: postfix (приём и отправка) + dovecot (ящики, IMAP) + opendkim (подпись писем).
# Для чистой Ubuntu 22.04/24.04 или Debian 12. Описание и записи DNS - в docs/MAILSERVER.md.
#
#   MAIL_DOMAIN=example.com MAIL_HOST=mail.example.com bash deploy/mailserver-setup.sh
#
# Необязательное:
#   CERT=letsencrypt | selfsigned | files      откуда взять сертификат (по умолчанию letsencrypt)
#   CERT_FILE=... KEY_FILE=...                 для CERT=files: готовые fullchain и ключ
#   LE_EMAIL=you@example.com                   адрес для Let's Encrypt (напоминания об истечении)
#   IPV6=1                                     не отключать IPv6 (нужна обратная запись и для него)
#   FORCE=1                                    запустить повторно поверх уже настроенной почты
set -euo pipefail

die() { echo "ОШИБКА: $*" >&2; exit 1; }
say() { echo; echo "== $*"; }

[ "$(id -u)" = 0 ] || die "запускать от root"
D=${MAIL_DOMAIN:-}; H=${MAIL_HOST:-}
[ -n "$D" ] && [ -n "$H" ] || die "задайте MAIL_DOMAIN (домен ящиков) и MAIL_HOST (имя сервера, например mail.$D)"
echo "$D $H" | grep -Eq '^[a-z0-9.-]+\.[a-z]{2,} [a-z0-9.-]+\.[a-z]{2,}$' || die "домен и имя сервера - строчными латинскими буквами"
CERT=${CERT:-letsencrypt}
USERS=/etc/dovecot/users
VMAPS=/etc/postfix/virtual_mailbox_maps
BASE=/var/mail/vhosts

if [ "${FORCE:-0}" != 1 ]; then
  if command -v postconf >/dev/null 2>&1 && [ -n "$(postconf -h virtual_mailbox_domains 2>/dev/null)" ]; then
    die "postfix здесь уже обслуживает виртуальные ящики. Чтобы всё равно продолжить: FORCE=1"
  fi
  [ -s "$USERS" ] && die "в $USERS уже есть ящики. Чтобы всё равно продолжить: FORCE=1"
fi

say "Пакеты"
export DEBIAN_FRONTEND=noninteractive
echo "postfix postfix/main_mailer_type select Internet Site" | debconf-set-selections
echo "postfix postfix/mailname string $H" | debconf-set-selections
apt-get update -qq
apt-get install -y -qq postfix dovecot-imapd opendkim opendkim-tools openssl ca-certificates >/dev/null
dovecot --version | grep -q '^2\.3' || die "нужен dovecot 2.3 (у 2.4 другой формат настроек), здесь $(dovecot --version)"

bak() { [ -e "$1" ] && [ ! -e "$1.bak-glhf" ] && cp -a "$1" "$1.bak-glhf"; return 0; }
bak /etc/postfix/main.cf; bak /etc/postfix/master.cf; bak /etc/opendkim.conf; bak /etc/dovecot/conf.d/10-auth.conf

say "Сертификат ($CERT)"
case "$CERT" in
  letsencrypt)
    apt-get install -y -qq certbot >/dev/null
    if [ ! -e "/etc/letsencrypt/live/$H/fullchain.pem" ]; then
      MAILOPT="--register-unsafely-without-email"; [ -n "${LE_EMAIL:-}" ] && MAILOPT="-m $LE_EMAIL"
      if systemctl is-active -q nginx 2>/dev/null; then
        apt-get install -y -qq python3-certbot-nginx >/dev/null
        certbot certonly --nginx --non-interactive --agree-tos $MAILOPT -d "$H" \
          || die "Let's Encrypt не выдал сертификат. Проверьте, что $H указывает на этот сервер и порт 80 открыт"
      else
        certbot certonly --standalone --non-interactive --agree-tos $MAILOPT -d "$H" \
          || die "Let's Encrypt не выдал сертификат. Проверьте, что $H указывает на этот сервер и порт 80 открыт и свободен"
      fi
    fi
    mkdir -p /etc/letsencrypt/renewal-hooks/deploy
    printf '#!/bin/sh\nsystemctl reload postfix dovecot\n' > /etc/letsencrypt/renewal-hooks/deploy/glhf-mail-reload.sh
    chmod 755 /etc/letsencrypt/renewal-hooks/deploy/glhf-mail-reload.sh
    CRT="/etc/letsencrypt/live/$H/fullchain.pem"; KEY="/etc/letsencrypt/live/$H/privkey.pem" ;;
  files)
    CRT=${CERT_FILE:-}; KEY=${KEY_FILE:-}
    [ -r "$CRT" ] && [ -r "$KEY" ] || die "для CERT=files задайте CERT_FILE и KEY_FILE" ;;
  selfsigned)
    mkdir -p /etc/ssl/glhf-mail
    CRT=/etc/ssl/glhf-mail/cert.pem; KEY=/etc/ssl/glhf-mail/key.pem
    [ -e "$CRT" ] || openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj "/CN=$H" \
      -addext "subjectAltName=DNS:$H" -keyout "$KEY" -out "$CRT" 2>/dev/null
    chmod 600 "$KEY" ;;
  *) die "CERT: letsencrypt, selfsigned или files" ;;
esac

say "Хозяин папок с письмами"
getent group vmail >/dev/null || groupadd -g 5000 vmail
id vmail >/dev/null 2>&1 || useradd -u 5000 -g vmail -d "$BASE" -s /usr/sbin/nologin vmail
VU=$(id -u vmail); VG=$(id -g vmail)
mkdir -p "$BASE/$D"; chown -R vmail:vmail "$BASE"; chmod 770 "$BASE"

say "dovecot"
touch "$USERS"; chown root:dovecot "$USERS"; chmod 640 "$USERS"
sed -i 's/^!include auth-system.conf.ext/#&/' /etc/dovecot/conf.d/10-auth.conf
cat > /etc/dovecot/local.conf <<EOF
# создано deploy/mailserver-setup.sh
protocols = imap
mail_location = maildir:$BASE/%d/%n
first_valid_uid = $VU
ssl = required
ssl_cert = <$CRT
ssl_key = <$KEY
ssl_min_protocol = TLSv1.2
auth_mechanisms = plain login
disable_plaintext_auth = yes
passdb {
  driver = passwd-file
  args = scheme=SHA512-CRYPT username_format=%u $USERS
}
userdb {
  driver = static
  args = uid=$VU gid=$VG home=$BASE/%d/%n
}
service auth {
  unix_listener /var/spool/postfix/private/auth {
    mode = 0660
    user = postfix
    group = postfix
  }
}
namespace inbox {
  inbox = yes
  mailbox Drafts {
    special_use = \\Drafts
    auto = subscribe
  }
  mailbox Sent {
    special_use = \\Sent
    auto = subscribe
  }
  mailbox Junk {
    special_use = \\Junk
    auto = subscribe
  }
  mailbox Trash {
    special_use = \\Trash
    auto = subscribe
  }
}
EOF

say "opendkim (подпись писем)"
KD=/etc/opendkim/keys/$D
mkdir -p "$KD"
[ -e "$KD/mail.private" ] || opendkim-genkey -b 2048 -s mail -d "$D" -D "$KD"
chown -R opendkim:opendkim /etc/opendkim; chmod 700 "$KD"; chmod 600 "$KD/mail.private"
echo "mail._domainkey.$D $D:mail:$KD/mail.private" > /etc/opendkim/KeyTable
echo "*@$D mail._domainkey.$D" > /etc/opendkim/SigningTable
printf '127.0.0.1\nlocalhost\n' > /etc/opendkim/TrustedHosts
cat > /etc/opendkim.conf <<EOF
# создано deploy/mailserver-setup.sh
Syslog                  yes
UMask                   007
Mode                    sv
Canonicalization        relaxed/simple
OversignHeaders         From
KeyTable                /etc/opendkim/KeyTable
SigningTable            refile:/etc/opendkim/SigningTable
ExternalIgnoreList      /etc/opendkim/TrustedHosts
InternalHosts           /etc/opendkim/TrustedHosts
Socket                  inet:8891@127.0.0.1
PidFile                 /run/opendkim/opendkim.pid
UserID                  opendkim
EOF

say "postfix"
touch "$VMAPS"; postmap "$VMAPS"
postconf -e \
  "myhostname=$H" \
  "mydestination=localhost" \
  "mynetworks=127.0.0.0/8" \
  "virtual_mailbox_domains=$D" \
  "virtual_mailbox_base=$BASE" \
  "virtual_mailbox_maps=hash:$VMAPS" \
  "virtual_uid_maps=static:$VU" \
  "virtual_gid_maps=static:$VG" \
  "virtual_mailbox_limit=0" \
  "message_size_limit=27000000" \
  "smtpd_tls_cert_file=$CRT" \
  "smtpd_tls_key_file=$KEY" \
  "smtpd_tls_security_level=may" \
  "smtp_tls_security_level=may" \
  "smtpd_tls_auth_only=yes" \
  "smtpd_sasl_type=dovecot" \
  "smtpd_sasl_path=private/auth" \
  "smtpd_helo_required=yes" \
  "disable_vrfy_command=yes" \
  "smtpd_relay_restrictions=permit_mynetworks,permit_sasl_authenticated,reject_unauth_destination" \
  "smtpd_recipient_restrictions=reject_non_fqdn_sender,reject_non_fqdn_recipient" \
  "milter_default_action=accept" \
  "milter_protocol=6" \
  "smtpd_milters=inet:127.0.0.1:8891" \
  "non_smtpd_milters=inet:127.0.0.1:8891"
[ "${IPV6:-0}" = 1 ] || postconf -e "inet_protocols=ipv4"
postconf -M submission/inet="submission inet n - y - - smtpd"
postconf -P "submission/inet/syslog_name=postfix/submission" \
  "submission/inet/smtpd_tls_security_level=encrypt" \
  "submission/inet/smtpd_sasl_auth_enable=yes" \
  "submission/inet/smtpd_recipient_restrictions=permit_sasl_authenticated,reject"

say "Запуск"
systemctl enable -q opendkim dovecot postfix
systemctl restart opendkim dovecot postfix
sleep 2
for s in opendkim dovecot postfix; do
  systemctl is-active -q "$s" || die "служба $s не запустилась: journalctl -u $s -n 30"
done
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q '^Status: active'; then
  ufw allow 25/tcp >/dev/null; ufw allow 587/tcp >/dev/null; ufw allow 993/tcp >/dev/null
  echo "в ufw открыты порты 25, 587, 993"
fi

DKIM=$(grep -o '"[^"]*"' "$KD/mail.txt" | tr -d '"\n')
IP=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' || true)
cat <<EOF

Готово: почтовый сервер работает.

Записи DNS для домена $D (заводятся у регистратора или там, где лежит зона):

  A    $H  ->  ${IP:-<адрес сервера>}
  MX   $D  ->  10 $H.
  TXT  $D  ->  "v=spf1 mx -all"
  TXT  _dmarc.$D  ->  "v=DMARC1; p=none; rua=mailto:postmaster@$D"
  TXT  mail._domainkey.$D  ->  "$DKIM"

Обратная запись (PTR) для ${IP:-адреса сервера} должна указывать на $H - её ставят в панели хостинга.

Дальше:
  bash $(dirname "$(readlink -f "$0")")/mailbox.sh add postmaster     # первый ящик
  и установка интерфейса по README.
EOF
