Contribution Guidelines
=======================

Great to have you here. Whether it's improving documentation, adding a new component, or suggesting an issue that will help us improve, all contributions are welcome!

- [Contribution Expectations](#contribution-expectations)
- [Contribution Process](#contribution-process)
- [After Contribution is Merged](#after-contribution-is-merged)
- [Contact Information](#contact-information)

## Contribution Expectations

#### Adding Functionality or Reporting Bugs
* You can look through the existing features/bugs in the project and contribute.
* Report bugs as GitHub issues. Give as much detail as possible. (Logs, stacktraces, versions, etc.)

#### Code Quality Expectations
- **Tests:** All new Python code should have correlated pytest tests.
- **Coverage:** Ensure that code coverage does not fall below 80%.
- **Type hints:** All functions must have type annotations.
- **Docstrings:** Use numpy-style docstrings (`convention = "numpy"` in ruff config). Code should be self-explanatory for *what* it does; comments should explain *why*.
- **Code Style:** We use [black](https://github.com/psf/black), [isort](https://pycqa.github.io/isort/), and [ruff](https://docs.astral.sh/ruff/) for formatting and linting. Run `poetry run tox -e lint` before committing — CI will fail otherwise.
- **pyspark:** Never add pyspark as a dependency. Mock it in tests via `MagicMock` and `patch.dict(sys.modules, ...)`.

#### SLAs
The team that owns this repo is expected to practice the following:

- Address any incoming PRs for contributions
- Prioritize feature requests if handled by the team itself
- Support the contributor through code guidance and contribution recognition

## Contribution Process

1. **Clone and branch.** Create a feature branch from `main`:
   ```shell
   git clone <repo-url>
   cd pydatalake
   git checkout -b feature/short-description
   ```

2. **Install dependencies:**
   ```shell
   poetry install --all-extras
   ```

3. **Make your changes,** including documentation and tests. Writing good commit logs is important — explain what changed and why.

4. **Run tests and linting:**
   ```shell
   poetry run pytest tests/ -v
   poetry run tox -e lint
   ```

5. **If you changed docs,** also validate the docs build:
   ```shell
   poetry run mkdocs build --strict
   ```

6. **Push and open a PR.** Use `git rebase` (not `git merge`) to sync with main:
   ```shell
   git fetch origin
   git rebase origin/main
   git push origin feature/short-description
   ```

7. Open a Pull Request on GitHub. Use a [conventional-commit](https://www.conventionalcommits.org) title, e.g. `feat: add DuckDB partition pruning`.

   PRs are squash-merged, and the title becomes the changelog entry, so write it for users of the library:

   | Prefix | Changelog section |
   |---|---|
   | `feat:` | Added |
   | `fix:` | Fixed |
   | `refactor:`, `perf:` | Changed |
   | `docs:` | Documentation |
   | `ci:`, `test:`, `chore:`, `build:`, `style:` | not listed |

   Mark a breaking change with `!`, e.g. `feat!: rename DataFetcher.fetch`. Do not add a `CHANGELOG.md` entry; it is generated at release time.

## After Contribution is Merged

Once the PR is approved and merged, your change ships in the next release. Releases are
tagged and published to PyPI by a maintainer; you do not need to do anything further.

#### Cutting a release (maintainers)

1. Run the **Prepare release** workflow from the Actions tab. It picks the next version from the
   merged PR titles, updates `version` in `pyproject.toml`, adds the new section to
   `CHANGELOG.md` with git-cliff, and opens a PR. Pass a version to override the one it picks.
2. Review the PR, fix the wording of any entry there, and merge it.
3. Straight away, publish a GitHub Release with the tag `vX.Y.Z` on that merge commit, using the
   notes from the PR description. The **Release** workflow then builds and uploads to PyPI.
   Anything merged between steps 2 and 3 would ship without a changelog entry.

## Contact Information

* Need to get in contact with the team? The best people to start with are the project [code owners](./.github/CODEOWNERS).
