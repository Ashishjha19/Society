#!/usr/bin/env bash
# One-shot local setup: venv, deps, DB, demo data.
set -e

python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

cp -n .env.example .env || true

export FLASK_APP=run.py
export FLASK_ENV=development

flask db init 2>/dev/null || true
flask db migrate -m "init" || true
flask db upgrade

flask seed-demo

echo ""
echo "Setup complete. Run: source .venv/bin/activate && flask run"
echo "Demo admin login:  admin@societybylaw.example.com / Admin@123"
echo "Demo member login: member@societybylaw.example.com / Member@123"
