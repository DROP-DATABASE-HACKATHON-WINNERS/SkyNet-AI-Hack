set -eu
docker compose config --quiet
python -m pip install -r requirements.txt pytest numpy beautifulsoup4
python -m compileall -q api core pipelines
python -m pytest -q tests
npm --prefix frontend ci
npm --prefix frontend run build
docker compose up --build -d frontend policy facts analysis emotion summary feedback mail
trap 'docker compose down' EXIT
curl --silent --show-error --fail --retry 20 --retry-connrefused --retry-delay 1 http://127.0.0.1:8000/health
curl --silent --show-error --fail http://127.0.0.1:8000/calls | grep -q 'id="root"'
docker compose exec -T app python -c "import httpx; r=httpx.get('http://policy:8000/policy/current'); r.raise_for_status(); assert r.json()['policy_version']"

