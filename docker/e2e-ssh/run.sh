#!/usr/bin/env bash
# Runs in the container of the clients: installs lshell on the server, then tests it over SSH.
set -euo pipefail

ansible-playbook -i ansible/inventory.ini ansible/playbooks/ssh_e2e.yml
ansible-playbook -i ansible/inventory.ini ansible/playbooks/ssh_users.yml

# One process for each class, as it has its own account. They mostly wait for the server.
options=(-q -n 8 --dist loadscope --tb=short --durations=10 -o "python_files=*.py")
options+=(-W ignore::DeprecationWarning -o cache_dir=/tmp/pytest)
python3 -B -m pytest "${options[@]}" --ignore=test/e2e/endurance.py test/e2e
if [[ "${E2E_LONG:-0}" == 1 ]]; then
    python3 -B -m pytest "${options[@]}" test/e2e/endurance.py
fi
