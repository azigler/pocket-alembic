.PHONY: test demo scan hooks run

test:
	python3 -m unittest -v

demo:
	scripts/demo-local.sh

scan:
	scripts/secret-scan.sh

hooks:
	scripts/install-hooks.sh

run:
	python3 -m pocket_alembic
