# Contributing

The full guide is [CONTRIBUTING.md](https://github.com/Oceazh/metalite/blob/main/.github/CONTRIBUTING.md)
in the repository. Setup and the test run:

```bash
pip install -e ".[dev]"
pre-commit install && pre-commit install --hook-type pre-push
python tests/run_on_small_machine.py -q
```

- Each module is one file, with its commands in the `COMMANDS` and `CONSTANTS` blocks at the top of
  `src/metalite/modules/<module>.py`.
- External tools run only through `metalite.command.run(...)`.
- Every change comes with tests. A default changes only with a committed measurement.
