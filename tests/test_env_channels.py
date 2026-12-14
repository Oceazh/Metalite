"""Every conda env spec must end its channel list with nodefaults.

Anaconda's `defaults` channel otherwise stays in the solve (conda's default flexible channel
priority), so its packages can be mixed with conda-forge's builds of the same stack. A
`metalite-checkm2` solved that way had `defaults`' tensorflow against conda-forge's libabseil and
failed to import with `undefined symbol: ...absl...`.
"""

from __future__ import annotations

import os

from metalite.commands.install_env import envs_dir


def _channels(path: str):
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "channels:")
    found = []
    for line in lines[start + 1 :]:
        stripped = line.strip()
        if not stripped.startswith("- "):
            continue
        found.append(stripped[2:].strip())
    return found


def _spec_files():
    return [
        os.path.join(envs_dir(), name)
        for name in sorted(os.listdir(envs_dir()))
        if name.endswith(".yaml")
    ]


def test_every_spec_excludes_anaconda_defaults():
    specs = _spec_files()
    assert specs, "no environment specs found"
    for path in specs:
        channels = _channels(path)
        assert "nodefaults" in channels, "%s must end its channels with nodefaults" % path


def test_every_spec_names_a_metalite_environment():
    # A spec without `name:` makes `conda env create` target the base environment and fail with
    # "prefix already exists".
    for path in _spec_files():
        with open(path, encoding="utf-8") as fh:
            names = [line.strip() for line in fh if line.strip().startswith("name:")]
        assert len(names) == 1, "%s must have exactly one name: line" % path
        assert names[0].split(":", 1)[1].strip().startswith("metalite-"), path


def test_checkm2_pins_the_scikit_learn_series_its_models_were_pickled_with():
    path = os.path.join(envs_dir(), "checkm2.yaml")
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    assert "scikit-learn" in text
    assert "scikit-learn=1.6.1" in text or "<1.7" in text


def test_conda_forge_comes_before_bioconda():
    for path in _spec_files():
        channels = _channels(path)
        assert "conda-forge" in channels, path
        if "bioconda" in channels:
            assert channels.index("conda-forge") < channels.index("bioconda"), path
