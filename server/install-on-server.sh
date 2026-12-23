#!/bin/bash
# Run once on the autopilot server (Ubuntu). Installs the service, cron jobs and the approval page.
set -e
sudo apt-get update -y && sudo apt-get install -y python3-venv
sudo mkdir -p /opt/autopilot /var/lib/autopilot && sudo cp autopilot.py brands.json requirements.txt /opt/autopilot/
sudo python3 -m venv /opt/autopilot/venv && sudo /opt/autopilot/venv/bin/pip install -q -r /opt/autopilot/requirements.txt
KEY=$(openssl rand -hex 16)
echo "APPROVE_KEY=$KEY" | sudo tee /opt/autopilot/env >/dev/null
echo "APPROVAL=1" | sudo tee -a /opt/autopilot/env >/dev/null
sudo tee /etc/systemd/system/autopilot-web.service >/dev/null <<S
[Unit]
Description=Marketing autopilot approval page
[Service]
EnvironmentFile=/opt/autopilot/env
ExecStart=/opt/autopilot/venv/bin/python /opt/autopilot/autopilot.py web
Restart=always
[Install]
WantedBy=multi-user.target
S
sudo systemctl daemon-reload && sudo systemctl enable --now autopilot-web
R="cd /opt/autopilot && set -a && . ./env && set +a && venv/bin/python autopilot.py"
( echo "*/10 * * * * root $R tick >> /var/log/autopilot.log 2>&1"
  echo "0 9 * * * root $R ads >> /var/log/autopilot.log 2>&1"
  echo "0 8 * * 1 root $R report >> /var/log/autopilot.log 2>&1" ) | sudo tee /etc/cron.d/autopilot >/dev/null
echo "Installed. Approval page: http://<server>:8090/?k=<APPROVE_KEY in /opt/autopilot/env>"
