#!/bin/sh
# One-time setup on the homeserver, run as a user in the docker group after copying
# radicale/ and dashboard/ to /srv/docker/ and family.env.example to
# /srv/docker/family.env (adjusted). Safe to run again: existing
# secrets, users and calendars are kept.
#
#   sh /srv/docker/dashboard/../setup.sh
set -eu

RAD=/srv/docker/radicale
DASH=/srv/docker/dashboard
. /srv/docker/family.env   # USER_A, NAME_A, USER_B, NAME_B
RAD_IMAGE=$(sed -n 's/^ *image: *//p' "$RAD/docker-compose.yml")

# --- 1. secrets for the display service (never printed) ---------------------
if [ ! -f "$DASH/.env" ]; then
    umask 077
    key=$(head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 40)
    pw=$(head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 40)
    sed -e "s/^DISPLAY_KEY=.*/DISPLAY_KEY=$key/" -e "s/^CALDAV_PASSWORD=.*/CALDAV_PASSWORD=$pw/" \
        -e "s/^CAL_USERS=.*/CAL_USERS=$USER_A:$(echo "$NAME_A" | cut -c1-2),$USER_B:$(echo "$NAME_B" | cut -c1-2)/" \
        "$DASH/.env.example" > "$DASH/.env"
    umask 022
    echo "created $DASH/.env (fill in location and station)"
fi
mkdir -p "$DASH/data"
# the container runs as nobody (65534) and writes battery.csv here
docker run --rm -v "$DASH/data:/d" --entrypoint chown "$RAD_IMAGE" 65534:65534 /d

# --- 2. Radicale login for the display service --------------------------------
touch "$RAD/config/users"
chmod 644 "$RAD/config/users"          # bcrypt hashes; the container's user must read it
if ! grep -q '^dashboard:' "$RAD/config/users"; then
    pw=$(sed -n 's/^CALDAV_PASSWORD=//p' "$DASH/.env")
    hash=$(printf '%s' "$pw" | docker run --rm -i --entrypoint /venv/bin/python3 "$RAD_IMAGE" -c \
        'import sys,bcrypt; print(bcrypt.hashpw(sys.stdin.buffer.read(), bcrypt.gensalt()).decode())')
    printf 'dashboard:%s\n' "$hash" >> "$RAD/config/users"
    echo "added Radicale user 'dashboard'"
fi

# --- 3. calendars --------------------------------------------------------------
root="$RAD/data/collections/collection-root"
mkcal() {   # mkcal <path> <display name> <color>
    [ -e "$root/$1" ] && return 0
    props=$(printf '{"tag": "VCALENDAR", "D:displayname": "%s", "ICAL:calendar-color": "%s", "C:supported-calendar-component-set": "VEVENT"}' "$2" "$3")
    if [ ! -e "$root" ] || [ -w "$(dirname "$root/$1")" ]; then
        mkdir -p "$root/$1"
        printf '%s' "$props" > "$root/$1/.Radicale.props"
    else   # after the first start the folders belong to the container's user (2999)
        printf '%s' "$props" | docker exec -i -u 2999 radicale sh -c \
            "mkdir -p '/data/collections/collection-root/$1' && cat > '/data/collections/collection-root/$1/.Radicale.props'"
    fi
    echo "created calendar $1"
}
mkcal $USER_A/gemeinsam   "Gemeinsam"   "#2E7D32"
# the cake makes calendar apps sort it last (they sort by name)
mkcal $USER_A/geburtstage "🎂 Geburtstage" "#F9A825"
mkcal $USER_A/privat      "$NAME_A"     "#1565C0"
mkcal $USER_B/privat      "$NAME_B"     "#AD1457"
# strictly private: only the owner sees these (not the partner, not the display)
mkcal $USER_A/vertraulich "Privat" "#455A64"
mkcal $USER_B/vertraulich "Privat" "#6D4C41"
# user B sees the shared calendars under their own account, and each partner sees
# the other's personal calendar (see config/rights)
link() {   # link <target relative to the link's folder> <link path>
    [ -e "$root/$2" ] || [ -L "$root/$2" ] && return 0
    if [ -w "$(dirname "$root/$2")" ]; then
        ln -s "$1" "$root/$2"
    else   # after the first start the folders belong to the container's user (2999)
        docker exec -u 2999 radicale ln -s "$1" "/data/collections/collection-root/$2"
    fi
    echo "linked $2 -> $1"
}
link ../$USER_A/gemeinsam   $USER_B/gemeinsam
link ../$USER_A/geburtstage $USER_B/geburtstage
link ../$USER_A/privat      $USER_B/$USER_A
link ../$USER_B/privat      $USER_A/$USER_B

echo "setup done"
