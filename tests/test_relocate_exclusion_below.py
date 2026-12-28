from __future__ import annotations

# After a move the old place is a junction. An exclusion that names something below the folder, with
# nothing there that matches, must not turn it into a folder that has to stay (ADR-0058 addendum).
import dataclasses
import sys
from pathlib import Path

import pytest

from reclaim import relocate
from reclaim.config import Config
from reclaim.safety import SafetyValidator
from tests.agent_fixtures import make_junction
from tests.test_relocate import Env, _make_tree, env  # noqa: F401 -- `env` is a fixture

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows-only")


@pytest.mark.parametrize("entry", ["src/*.psd", "src/new/*", "src/*/private/*", "target/*.psd"])
def test_a_moved_folder_is_not_excluded_by_an_entry_nothing_matches(tmp_path, entry) -> None:  # type: ignore[no-untyped-def]
    (tmp_path / "target/sub").mkdir(parents=True)
    (tmp_path / "target/sub/a.txt").write_bytes(b"x")
    make_junction(tmp_path / "src", tmp_path / "target")
    deny = [f"{tmp_path.as_posix()}/{entry}"]
    validator = SafetyValidator(Config.model_validate({"safety": {"deny": deny}}))

    assert validator.exclusion_match(tmp_path / "src", is_dir=True) is None
    assert validator.exclusion_match(tmp_path / "src", is_dir=True, lexical=True) is None
    (tmp_path / "target/new").mkdir()
    (tmp_path / "target/sub/private").mkdir()
    for folder in ("target", "target/new", "target/sub/private"):
        (tmp_path / folder / "x.psd").write_bytes(b"x")
    assert validator.exclusion_match(tmp_path / "src", is_dir=True) is not None


@pytest.mark.parametrize("excluded", ["zzkeep", "other"])
def test_an_excluded_folder_left_only_in_the_old_copy_is_not_deleted(
    env: Env,  # noqa: F811
    excluded: str,
) -> None:
    _make_tree(env.source)
    (env.source / "zzkeep").mkdir()
    (env.source / "zzkeep/k.txt").write_bytes(b"keep")
    env.move()
    (env.target / "zzkeep").rename(env.d / "aside")
    config = Config.model_validate({"safety": {"deny": [f"{env.source.as_posix()}/{excluded}/*"]}})
    validator = SafetyValidator(config)
    policy = dataclasses.replace(env.policy, exclusion_match_held=validator.held_tree_exclusion)
    old_copy = Path(f"{env.source}{relocate.MOVED_SUFFIX}")

    def delete() -> None:
        relocate.delete_old_copy(
            env.journal_path(), policy=policy, confirmed=True, accept_missing=True
        )

    if excluded == "zzkeep":
        with pytest.raises(relocate.RelocateError, match="excluded project"):
            delete()
        assert (old_copy / "zzkeep/k.txt").exists()
    else:
        delete()
        assert not old_copy.exists()
