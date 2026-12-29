#!/usr/bin/env bash
# One-time setup of the QQQ paper bot on a fresh Ubuntu server (run as root).
#   curl -fsSL https://raw.githubusercontent.com/simonmana22-ui/nq-orb-backtester/main/deploy/setup_server.sh | bash
# It asks for your Alpaca PAPER keys, stores them only on this server, and schedules:
#   9:33 New York time, weekdays: bot.py --watch   (watches the open until it trades or 11:30)
#   15:50 New York time, weekdays: bot.py          (closes anything still open)
# Before running the bot here, pause the Claude scheduled tasks so it isn't run twice.
set -euo pipefail

REPO=https://github.com/simonmana22-ui/nq-orb-backtester
DIR=/opt/orb-bot
ENV_FILE=/etc/orb-bot.env
LOG=/var/log/orb-bot.log

apt-get update -qq
apt-get install -y -qq git python3 cron tzdata >/dev/null
timedatectl set-timezone America/New_York        # cron times below are New York time
systemctl enable --now cron >/dev/null

if [ -d "$DIR/.git" ]; then git -C "$DIR" pull -q; else git clone -q --depth 1 "$REPO" "$DIR"; fi

if [ ! -s "$ENV_FILE" ]; then
  echo "Paste your Alpaca PAPER keys (nothing is shown while you type the secret)."
  read -r  -p "Key ID (starts with PK): " KEY_ID </dev/tty
  read -rs -p "Secret Key: " SECRET </dev/tty; echo
  umask 077
  read -r  -p "ntfy topic for phone notifications (Enter to skip): " TOPIC </dev/tty
  printf 'ALPACA_KEY_ID=%s\nALPACA_SECRET_KEY=%s\nNTFY_TOPIC=%s\n' "$KEY_ID" "$SECRET" "$TOPIC" > "$ENV_FILE"
fi
chmod 600 "$ENV_FILE"

cat > /usr/local/bin/orb-bot <<RUN
#!/usr/bin/env bash
# Runs the bot with the stored keys, after pulling the latest code. Output goes to $LOG.
set -a; . $ENV_FILE; set +a
cd $DIR && git pull -q || echo "\$(date) git pull failed, using the code already here"
echo "===== \$(date) bot.py \$*"
python3 $DIR/bot.py "\$@"
RUN
chmod 755 /usr/local/bin/orb-bot

cat > /etc/cron.d/orb-bot <<CRON
# QQQ paper bot, New York time (the server's clock is set to it)
33 9  * * 1-5 root /usr/local/bin/orb-bot --watch >> $LOG 2>&1
50 15 * * 1-5 root /usr/local/bin/orb-bot >> $LOG 2>&1
CRON
chmod 644 /etc/cron.d/orb-bot

echo; echo "Checking the connection to Alpaca..."
/usr/local/bin/orb-bot --dry-run
echo; echo "Done. The bot runs at 9:33 and 15:50 New York time on weekdays."
echo "See what it did:   tail -n 40 $LOG"
