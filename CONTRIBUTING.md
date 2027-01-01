# Contributing

To report an unexpected placement or a problem trying Fractal, open a [placement feedback issue](https://github.com/fmguerreiro/fractal/issues/new?template=placement.yml). Issues are public: remove secrets, private code and identifying paths from examples and output before sharing them.

To contribute a change, fork and clone the repository, run `make setup`, make the change with focused tests, and open a pull request explaining the behavior and how you tested it. Run `make check` before submitting. Python 3.10 or newer, Node.js and npm are needed for setup; see the [reference](docs/reference.md#run-the-checks) for check details.

## Weekly adoption and feedback review

Count **independent public repositories with evidence of using this Fractal**, not stars, mentions or people. Once a week, record the UTC date and run these GitHub code searches:

```sh
gh api --method GET search/code -f q='"github.com/fmguerreiro/fractal" is:public' -f per_page=100 --paginate
gh api --method GET search/code -f q='"fractal-planner" is:public' -f per_page=100 --paginate
gh api --method GET search/code -f q='"fractal check-commit" is:public' -f per_page=100 --paginate
gh api --method GET search/code -f q='"fmguerreiro/fractal@" is:public' -f per_page=100 --paginate
```

Inspect matching files for evidence such as an install reference, workflow invocation or committed configuration that identifies this project. Record the repository and file URL, evidence, and observation date. Exclude this repository, forks and mirrors, duplicates, unrelated projects named Fractal, and documentation that only mentions the project. Count each independent repository once across all queries; record new and previously observed repositories separately and compare the total with the prior week. Review placement feedback issues alongside the count: group recurring obstacles and unexpected suggestions, link the issues, and note their frequency and any unresolved questions.

GitHub code search covers indexed public code, can miss repositories and can return false positives; results are a lower bound on observable adoption, not a count of users or all usage. Check pagination, errors and search limits, and record incomplete searches rather than treating them as zero. Private and local use is invisible. Fractal collects no telemetry.

For the weekly repository study, pick a public project and pin its revision. Follow the [web](docs/web-studies.md) or [Python and Terraform](docs/python-terraform-studies.md) examples. Record the Fractal version, commands, scope, counts and warnings. Trace one suggestion back to the imports and check what would break, including public paths and non-code dependencies. If there are no moves, explain which files stayed put and why. Do not run the project's scripts or apply moves.
