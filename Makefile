PY ?= .venv/bin/python
PIP ?= .venv/bin/pip

.PHONY: install login run test models docker logs backup

install:
	python3 -m venv .venv
	$(PIP) install -r requirements-dev.txt
	$(PIP) install -r requirements-optional.txt

login:
	$(PY) scripts/login.py

run:
	$(PY) -m app.main

test:
	$(PY) -m pytest
	$(PY) -m compileall -q app scripts

models:
	$(PY) scripts/models.py

backup:
	$(PY) -c "from app.config import Settings; from app.db import Database; import asyncio; \
cfg=Settings.load(); db=Database(cfg.db_file); asyncio.run(db.open()); asyncio.run(db.checkpoint()); \
asyncio.run(db.close()); print('checkpoint done')"

docker:
	docker compose up -d --build

logs:
	docker compose logs -f
