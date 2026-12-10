#!/bin/sh
# Set or change a calendar login. Run it yourself in an interactive SSH session:
#
#   ssh -t <you>@<server> sh /srv/docker/set-password.sh <user>
#
# The password is read without echo and stored only as a bcrypt hash.
set -eu
. /srv/docker/family.env   # USER_A, USER_B
user=${1:?usage: set-password.sh <$USER_A|$USER_B>}
[ "$user" = "$USER_A" ] || [ "$user" = "$USER_B" ] || { echo "unknown user: $user" >&2; exit 1; }

RAD=/srv/docker/radicale
RAD_IMAGE=$(sed -n 's/^ *image: *//p' "$RAD/docker-compose.yml")

stty -echo
printf 'New password for %s: ' "$user"; read -r pw1; echo
printf 'Repeat: '; read -r pw2; echo
stty echo
[ "$pw1" = "$pw2" ] || { echo "passwords differ" >&2; exit 1; }
[ ${#pw1} -ge 12 ] || { echo "please use at least 12 characters" >&2; exit 1; }

hash=$(printf '%s' "$pw1" | docker run --rm -i --entrypoint /venv/bin/python3 "$RAD_IMAGE" -c \
    'import sys,bcrypt; print(bcrypt.hashpw(sys.stdin.buffer.read(), bcrypt.gensalt()).decode())')
tmp=$(mktemp)
grep -v "^$user:" "$RAD/config/users" > "$tmp" || true
printf '%s:%s\n' "$user" "$hash" >> "$tmp"
cat "$tmp" > "$RAD/config/users"   # keep the file (and its permissions)
rm -f "$tmp"
echo "password for $user set (Radicale reads it on the next login)"
