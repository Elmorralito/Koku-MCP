"""DuckDB spills beside the environment file, not under the process working directory."""

from __future__ import annotations

from pathlib import Path

from koku.security.keys import generate_data_key
from koku.storage.environment import EnvironmentFile, spill_directory


def test_spills_go_beside_the_environment_file(tmp_path: Path) -> None:
    path = tmp_path / "env-1.duckdb"
    env = EnvironmentFile.create(path, generate_data_key())
    try:
        (setting,) = env.execute("SELECT current_setting('temp_directory')").fetchone()
    finally:
        env.close()
    assert setting == str(spill_directory(path))
    assert Path(str(setting)).parent == tmp_path.resolve()
    assert Path(str(setting)).name == "env-1.duckdb.tmp"
