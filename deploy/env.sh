# Shared by backup.sh and restore.sh.
# Reads one value from .env without running the file as a script: values such as
# "Club Event Portal" or "Name <a@b.c>" are valid in .env but are shell errors.
#   env_value NAME default
env_value() {
  _v="$(sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" .env 2>/dev/null | tail -n 1 | tr -d '\r' | sed "s/[[:space:]]*\$//; s/^\"\(.*\)\"\$/\1/; s/^'\(.*\)'\$/\1/")"
  printf '%s' "${_v:-$2}"
}
