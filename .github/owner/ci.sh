set -euo pipefail
python3 -m pip install pytest .
python3 -m pytest -q tests
