"""Tests for the configuration layer and the ``.env`` loader.

Every test isolates itself from the real ``~/.config/sql-lab`` files and from
the ambient shell environment, so it exercises the resolution order rather
than whatever happens to be configured on this machine.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sql_lab import config


class ParseEnvFile(unittest.TestCase):
    """Parsing of a single ``.env`` file."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / ".env"

    def write(self, text: str) -> None:
        """Write the fixture file."""
        self.path.write_text(text, encoding="utf-8")

    def test_plain_assignment(self):
        self.write("MODEL=some-model\n")
        self.assertEqual(config._parse_env_file(self.path), {"MODEL": "some-model"})

    def test_comments_and_blank_lines_are_ignored(self):
        self.write("# a comment\n\n   \nMODEL=x\n")
        self.assertEqual(config._parse_env_file(self.path), {"MODEL": "x"})

    def test_export_prefix_is_accepted(self):
        self.write("export MODEL=x\n")
        self.assertEqual(config._parse_env_file(self.path), {"MODEL": "x"})

    def test_quoted_values_keep_their_spaces(self):
        self.write('A="quoted value"\nB=\'single value\'\n')
        values = config._parse_env_file(self.path)
        self.assertEqual(values["A"], "quoted value")
        self.assertEqual(values["B"], "single value")

    def test_inline_comment_is_stripped_from_unquoted_values(self):
        self.write("MODEL=x # trailing\n")
        self.assertEqual(config._parse_env_file(self.path), {"MODEL": "x"})

    def test_empty_value(self):
        self.write("MODEL=\n")
        self.assertEqual(config._parse_env_file(self.path), {"MODEL": ""})

    def test_line_without_equals_is_skipped(self):
        self.write("JUST_A_WORD\n")
        self.assertEqual(config._parse_env_file(self.path), {})

    def test_missing_file_yields_nothing(self):
        self.assertEqual(config._parse_env_file(Path(self.tmp.name) / "absent"), {})


class EnvValue(unittest.TestCase):
    """The lookup order between the ``.env`` files and the environment."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / ".env"
        self.path.write_text("TOKEN=from-file\nONLY_FILE=file-value\n", encoding="utf-8")
        patcher = mock.patch.dict(os.environ, {"SQLLAB_ENV_FILE": str(self.path)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_file_is_read(self):
        self.assertEqual(config.env_value("TOKEN"), "from-file")

    def test_file_wins_over_the_environment(self):
        with mock.patch.dict(os.environ, {"TOKEN": "from-shell"}):
            self.assertEqual(config.env_value("TOKEN"), "from-file")

    def test_environment_is_the_fallback(self):
        with mock.patch.dict(os.environ, {"TOKEN": "from-shell"}):
            self.assertEqual(config.env_value("ONLY_FILE"), "file-value")

    def test_default_when_unset(self):
        self.assertEqual(config.env_value("NOT_SET_ANYWHERE", "fallback"), "fallback")

    def test_resolve_api_key_returns_empty_string_when_unset(self):
        self.assertEqual(config.resolve_api_key("NOT_SET_ANYWHERE"), "")

    def test_resolve_api_key_finds_the_named_variable(self):
        self.assertEqual(config.resolve_api_key("TOKEN"), "from-file")


class LoadSettings(unittest.TestCase):
    """The order settings.json, the ``.env`` files and the defaults resolve in."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.env_path = root / ".env"
        self.settings_path = root / "settings.json"
        self.env_path.write_text(
            "ANTHROPIC_BASE_URL=https://from-file/anthropic\n"
            "ANTHROPIC_MODEL=model-from-file\n",
            encoding="utf-8",
        )
        patcher = mock.patch.dict(os.environ, {"SQLLAB_ENV_FILE": str(self.env_path)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.settings_patch = mock.patch.object(config, "SETTINGS_FILE", self.settings_path)
        self.settings_patch.start()
        self.addCleanup(self.settings_patch.stop)

    def write_settings(self, data: dict) -> None:
        """Write the settings fixture."""
        self.settings_path.write_text(json.dumps(data), encoding="utf-8")

    def test_env_fills_the_default_when_settings_are_silent(self):
        self.write_settings({})
        llm = config.load_settings()["llm"]
        self.assertEqual(llm["base_url"], "https://from-file/anthropic")
        self.assertEqual(llm["model"], "model-from-file")

    def test_settings_json_wins_over_the_env_file(self):
        self.write_settings({"llm": {"model": "model-from-settings"}})
        self.assertEqual(config.load_settings()["llm"]["model"], "model-from-settings")

    def test_partial_settings_keep_the_other_defaults(self):
        self.write_settings({"llm": {"model": "model-from-settings"}})
        llm = config.load_settings()["llm"]
        self.assertEqual(llm["base_url"], "https://from-file/anthropic")
        self.assertEqual(llm["max_tokens"], 8000)
        self.assertEqual(llm["api_key_env"], "ANTHROPIC_AUTH_TOKEN")

    def test_max_rows_is_read_from_settings(self):
        self.write_settings({"max_rows": 42})
        self.assertEqual(config.load_settings()["max_rows"], 42)

    def test_a_malformed_settings_file_falls_back_to_the_defaults(self):
        self.settings_path.write_text("{not json", encoding="utf-8")
        self.assertEqual(config.load_settings()["max_rows"], 500)

    def test_the_env_file_is_read_on_every_call(self):
        self.write_settings({})
        self.assertEqual(config.load_settings()["llm"]["model"], "model-from-file")
        self.env_path.write_text("ANTHROPIC_MODEL=model-reloaded\n", encoding="utf-8")
        self.assertEqual(config.load_settings()["llm"]["model"], "model-reloaded")


class Connections(unittest.TestCase):
    """Storing, updating and removing connections."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for name, value in (("CONNECTIONS_FILE", root / "connections.json"),
                            ("SETTINGS_FILE", root / "settings.json"),
                            ("CONFIG_DIR", root)):
            patcher = mock.patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def payload(self, **overrides) -> dict:
        """Return a connection payload."""
        conn = {
            "name": "Local PostgreSQL",
            "kind": "postgres",
            "host": "localhost",
            "port": 5432,
            "user": "tax_ai",
            "database": "tax_ai",
        }
        conn.update(overrides)
        return conn

    def test_saving_the_same_connection_twice_updates_one_record(self):
        config.upsert_connection(self.payload(password="secret"))
        config.upsert_connection(self.payload(password="secret"))
        stored = config.load_connections()
        self.assertEqual(len(stored), 1)

    def test_the_id_survives_a_resave(self):
        first = config.upsert_connection(self.payload(password="secret"))
        second = config.upsert_connection(self.payload(password="secret"))
        self.assertEqual(first["id"], second["id"])

    def test_a_new_id_is_generated_when_there_is_no_match(self):
        first = config.upsert_connection(self.payload(password="secret"))
        second = config.upsert_connection(self.payload(host="other", password="secret"))
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(len(config.load_connections()), 2)

    def test_an_explicit_id_is_honoured(self):
        stored = config.upsert_connection(self.payload(id="fixed", password="secret"))
        self.assertEqual(stored["id"], "fixed")

    def test_the_stored_password_is_kept_when_the_edit_omits_it(self):
        first = config.upsert_connection(self.payload(password="secret"))
        config.upsert_connection({k: v for k, v in self.payload().items()
                                   if k != "password"})
        stored = config.get_connection(first["id"])
        self.assertEqual(stored["password"], "secret")

    def test_the_password_is_not_returned(self):
        stored = config.upsert_connection(self.payload(password="secret"))
        self.assertNotIn("password", stored)

    def test_deleting_removes_the_connection(self):
        stored = config.upsert_connection(self.payload(password="secret"))
        config.delete_connection(stored["id"])
        self.assertEqual(config.load_connections(), [])


class SaveSettings(unittest.TestCase):
    """Persisting the settings."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for name, value in (("SETTINGS_FILE", root / "settings.json"),
                            ("CONFIG_DIR", root)):
            patcher = mock.patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_partial_update_keeps_the_other_settings(self):
        config.save_settings({"llm": {"model": "model-a"}, "max_rows": 42})
        config.save_settings({"llm": {"base_url": "https://host"}})
        stored = json.loads(config.SETTINGS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(stored["max_rows"], 42)
        self.assertEqual(stored["llm"]["model"], "model-a")
        self.assertEqual(stored["llm"]["base_url"], "https://host")

    def test_the_file_is_written_with_owner_only_permissions(self):
        config.save_settings({"max_rows": 42})
        mode = config.SETTINGS_FILE.stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_no_temporary_file_is_left_behind(self):
        config.save_settings({"max_rows": 42})
        leftovers = list(config.SETTINGS_FILE.parent.glob("*.tmp"))
        self.assertEqual(leftovers, [])


class EnvFileOrder(unittest.TestCase):
    """Which ``.env`` file is consulted when several exist."""

    def test_the_project_file_wins_over_the_config_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            conf = root / "conf"
            project.mkdir()
            conf.mkdir()
            (project / ".env").write_text("WHO=project\n", encoding="utf-8")
            (conf / ".env").write_text("WHO=config\n", encoding="utf-8")
            environment = {k: v for k, v in os.environ.items() if k != "SQLLAB_ENV_FILE"}
            with mock.patch.dict(os.environ, environment, clear=True):
                with mock.patch.object(config, "PROJECT_ROOT", project):
                    with mock.patch.object(config, "CONFIG_DIR", conf):
                        values = config._env_values()
            self.assertEqual(values["WHO"], "project")

    def test_the_override_selects_a_single_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            chosen = Path(tmp) / "chosen.env"
            chosen.write_text("WHO=chosen\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"SQLLAB_ENV_FILE": str(chosen)}):
                self.assertEqual(config._env_values()["WHO"], "chosen")


if __name__ == "__main__":
    unittest.main()
