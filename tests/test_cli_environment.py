"""Credential-safe native launcher resolution; no inference or external services."""
import json
import os
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

import cli_environment as env


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="mh-cli-env-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.native = self.root / "native-codex"
        self.native.write_bytes(b"\xcf\xfa\xed\xfe" + b"not executable test bytes")
        self.native.chmod(0o700)
        self.base = {"HOME": str(self.home), "PATH": str(self.root)}

    def source_home(self, config):
        home = self.home / ".codex"
        home.mkdir(exist_ok=True)
        (home / "config.toml").write_text(config)
        return home

    def wrapper(self, source, secret, *, extra=""):
        key = self.root / "proxy key.txt"
        key.write_text(secret + "\n\n")
        wrapper = self.root / "codex"
        wrapper.write_text("#!/bin/zsh\n" + env._WRAPPER_PREFIX + "\n" +
            "unset " + env._UNSET + "\n" +
            f'exec {self.native} "$@"\nfi\n' +
            "unset " + env._UNSET + "\n" +
            f"export CODEX_HOME={source}\n" +
            f"task_proxy_key=$(cat '{key}')\n" +
            'export OPENAI_API_KEY="$task_proxy_key"\nunset task_proxy_key\n' + extra +
            f'exec {self.native} --no-daemon "$@"\n')
        wrapper.chmod(0o700)
        return wrapper

    def test_native_default_gets_private_home_and_no_daemon(self):
        resolved = env.resolve({"command": [str(self.native)]}, self.base)
        self.assertEqual(resolved.command, [str(self.native), "--no-daemon"])
        self.assertEqual(resolved.provider, "openai")
        self.assertEqual(resolved.auth_home, self.home / ".codex")
        target, work = self.root / "private", self.root / "work"
        resolved.install_home(target, work)
        config = tomllib.loads((target / "config.toml").read_text())
        self.assertEqual(config["projects"][str(work)]["trust_level"], "untrusted")
        self.assertEqual(resolved.for_home(target)["CODEX_HOME"], str(target))
        self.assertEqual((target / "config.toml").stat().st_mode & 0o777, 0o600)

    def test_known_wrapper_retains_route_without_serializable_secrets(self):
        source = self.source_home('''model_provider="cliproxy"
forced_login_method="api"
[model_providers.cliproxy]
name="Local proxy"
base_url="http://127.0.0.1:9999/v1"
env_key="OPENAI_API_KEY"
wire_api="responses"
http_headers={Authorization="header-secret"}
env_http_headers={Example="EXAMPLE_CREDENTIAL"}
[projects."/trusted-before"]
trust_level="trusted"
[mcp_servers.bad]
command="do-not-import"
[features]
plugins=true
''')
        (source / "auth.json").write_text('{"token":"auth-secret"}')
        (source / "models_cache.json").write_text('{}')
        (source / "rules").mkdir()
        (source / "rules" / "bad.rules").write_text("untrusted")
        wrapper = self.wrapper(source, "key-secret ")
        with patch.dict(os.environ, {"EXAMPLE_CREDENTIAL": "env-secret"}):
            resolved = env.resolve({"command": [str(wrapper)]}, self.base)
        self.assertEqual(resolved.environment["OPENAI_API_KEY"], "key-secret ")
        self.assertEqual(resolved.environment["EXAMPLE_CREDENTIAL"], "env-secret")
        self.assertEqual(resolved.provider, "cliproxy")
        self.assertNotIn("secret", repr(resolved))
        self.assertNotIn("secret", json.dumps(resolved.command))
        target, work = self.root / "private", self.root / "work"
        resolved.install_home(target, work)
        config = tomllib.loads((target / "config.toml").read_text())
        self.assertEqual(config["model_providers"]["cliproxy"]["http_headers"]["Authorization"], "header-secret")
        self.assertEqual(config["forced_login_method"], "api")
        self.assertEqual(set(config["projects"]), {str(work)})
        self.assertNotIn("mcp_servers", config)
        self.assertNotIn("features", config)
        self.assertFalse((target / "rules").exists())
        self.assertEqual((target / "auth.json").read_text(), '{"token":"auth-secret"}')
        self.assertEqual((target / "auth.json").stat().st_mode & 0o777, 0o600)

    def test_unknown_or_extended_wrapper_is_never_executed(self):
        source = self.source_home("")
        wrapper = self.wrapper(source, "secret", extra="touch /tmp/should-never-exist\n")
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            env.resolve({"command": [str(wrapper)]}, self.base)
        wrapper.write_text("#!/bin/sh\nexec " + str(self.native) + ' "$@"\n')
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            env.resolve({"command": [str(wrapper)]}, self.base)

    def test_non_native_wrapper_target_fails_closed(self):
        source = self.source_home("")
        wrapper = self.wrapper(source, "secret")
        self.native.write_text("#!/bin/sh\nexit 0\n")
        with self.assertRaisesRegex(ValueError, "not a native"):
            env.resolve({"command": [str(wrapper)]}, self.base)

    def test_test_fake_requires_explicit_opt_in(self):
        fake = self.root / "fake"
        fake.write_text("#!/usr/bin/python3\nprint('not run')\n")
        fake.chmod(0o700)
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            env.resolve({"command": [str(fake)]}, self.base)
        resolved = env.resolve({"command": [str(fake)]}, self.base, allow_test_script=True)
        self.assertEqual(resolved.command, [str(fake)])

    def test_no_shell_expansion_or_extra_command_arguments(self):
        with self.assertRaisesRegex(ValueError, "dynamic"):
            env._literal("$(touch /tmp/not-executed)", self.base)
        with self.assertRaisesRegex(ValueError, "extra executable"):
            env.resolve({"command": [str(self.native), "-c", 'model="other"']}, self.base)

    def test_each_rpc_cwd_gets_untrusted_without_importing_prior_trust(self):
        resolved = env.resolve({"command": [str(self.native)]}, self.base)
        target, work = self.root / "private", self.root / "work"
        resolved.install_home(target, work)
        resolved.ensure_untrusted(target, work / "nested")
        config = tomllib.loads((target / "config.toml").read_text())
        self.assertEqual(set(config["projects"]), {str(work), str(work / "nested")})
        self.assertTrue(all(v["trust_level"] == "untrusted" for v in config["projects"].values()))
        self.assertEqual(env.untrusted_project(work / "nested"),
                         {"projects": {str(work / "nested"): {"trust_level": "untrusted"}}})

    def test_protected_home_and_existing_refreshed_auth(self):
        source = self.source_home("")
        (source / "auth.json").write_text("old")
        resolved = env.resolve({"command": [str(self.native)]}, self.base)
        with self.assertRaisesRegex(ValueError, "differ"):
            resolved.install_home(source, self.root / "work")
        target = self.root / "private"
        resolved.install_home(target, self.root / "work")
        (target / "auth.json").write_text("refreshed")
        resolved.install_home(target, self.root / "work")
        self.assertEqual((target / "auth.json").read_text(), "refreshed")
        linked = self.root / "linked"
        linked.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            resolved.install_home(linked, self.root / "work")

    def test_unknown_provider_fields_fail_without_echoing_values(self):
        self.source_home('model_provider="custom"\n[model_providers.custom]\ncommand="secret-command"\n')
        with self.assertRaises(ValueError) as error:
            env.resolve({"command": [str(self.native)]}, self.base)
        self.assertNotIn("secret-command", str(error.exception))


if __name__ == "__main__":
    unittest.main()
