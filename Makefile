clean:
	@rm -rf build dist .eggs *.egg-info
	@rm -rf .benchmarks .coverage coverage.xml htmlcov report.xml .tox
	@find . -type d -name '.mypy_cache' -exec rm -rf {} +
	@find . -type d -name '__pycache__' -exec rm -rf {} +
	@find . -type d -name '*pytest_cache*' -exec rm -rf {} +
	@find . -type f -name "*.py[co]" -exec rm -rf {} +
	@find . -type f -name "*.xml*" -exec rm -rf {} +
	@find . -type f -name ".coverage_db*" -exec rm -rf {} +
	@find . -type d -name "htmlcov_*" -exec rm -rf {} +


lint:
	poetry run isort .
	poetry run black .
	poetry run ruff check --fix .

tox:
	poetry run tox

test:
	poetry run pytest

setup:
	poetry lock
	poetry install --all-extras --all-groups

docs:
	poetry run mkdocs build --strict

docs-serve:
	poetry run mkdocs serve

docs-deploy:
	poetry run mkdocs gh-deploy --force

diagrams-install:
	npm install -g @mermaid-js/mermaid-cli

diagrams:
	mmdc -i docs/assets/diagrams/architecture.mmd -o docs/assets/diagrams/architecture.svg -b transparent
	mmdc -i docs/assets/diagrams/architecture.mmd -o docs/assets/diagrams/architecture.png -b white -s 3
