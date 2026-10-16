"""Credential-safe native launcher resolution; no inference or external services."""
import json
import os
from pathlib import Path
import sys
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

    def test_api_key_route_replaces_the_login_and_keeps_the_key_in_memory(self):
        # models.<name>.api_key/api_url/api_header (2026-10-16): the provider is the API route,
        # whatever the trusted home configures; the key is in the CLI's environment only.
        source = self.source_home('model_provider="other"\n[model_providers.other]\nname="x"\n'
                                  'base_url="http://127.0.0.1:1/v1"\nwire_api="responses"\n')
        (source / "auth.json").write_text('{"token":"login-secret"}')
        (source / "models_cache.json").write_text('{"models": [{"slug": "m"}]}')
        key = self.root / "api-key"
        key.write_text("cp-test-api-secret\n")
        model = {"command": [str(self.native)], "name": "base_model", "model": "m", "api_key": f"file:{key}",
                 "api_url": "https://proxy.example/", "api_header": "mbk-test-source"}
        resolved = env.resolve(model, self.base)
        self.assertEqual(resolved.provider, "mh_api")
        self.assertEqual(resolved.command, [str(self.native), "--no-daemon"])
        self.assertEqual(resolved.environment["MH_CODEX_API_KEY"], "cp-test-api-secret")
        self.assertNotIn("secret", repr(resolved))
        self.assertNotIn("secret", json.dumps(resolved.command))
        route = resolved.route()
        self.assertEqual({key: route[key] for key in ("provider", "from", "openai_base_url")},
                         {"provider": "mh_api", "from": "api_key", "openai_base_url": "https://proxy.example/v1"})
        target, work = self.root / "private", self.root / "work"
        resolved.install_home(target, work)
        config = tomllib.loads((target / "config.toml").read_text())
        self.assertEqual(config["model_provider"], "mh_api")
        self.assertEqual(config["model_providers"], {"mh_api": {
            "name": "API key", "base_url": "https://proxy.example/v1",
            "env_key": "MH_CODEX_API_KEY", "wire_api": "responses",
            "supports_standalone_web_search": True,
            "http_headers": {"X-CLIProxy-Source": "mbk-test-source"}}})
        self.assertFalse((target / "auth.json").exists())  # no login: the account stays out
        # outside a flow the catalog is the trusted home's own file (in a flow: the run's copy),
        # copied into the private home, from which Codex reads it
        self.assertEqual(config["model_catalog_json"], str((target / "codex-models.json").resolve()))
        self.assertEqual((target / "codex-models.json").read_text(), (source / "models_cache.json").read_text())
        self.assertEqual(resolved.route()["catalog"], str(source / "models_cache.json"))
        self.assertTrue((target / "models_cache.json").is_file())
        for path in target.rglob("*"):
            if path.is_file():
                self.assertNotIn("secret", path.read_text(), path)
        self.assertEqual(resolved.for_home(target)["MH_CODEX_API_KEY"], "cp-test-api-secret")

    def test_api_route_values_and_what_blocks_a_call(self):
        import runtime
        route = runtime.api_route({"api_key": " literal-key ", "api_url": "http://h:8317/v1"})
        self.assertEqual((route.key, route.base_url, route.headers), ("literal-key", "http://h:8317/v1", {}))
        route = runtime.api_route({"api_key": "k", "api_header": "X-Other: some value"})
        self.assertEqual((route.base_url, route.headers), ("https://api.openai.com/v1", {"X-Other": "some value"}))
        self.assertIsNone(runtime.api_route({"api_key": ""}))
        self.assertIsNone(runtime.api_route({"api_url": "https://x", "api_header": "y"}))
        for model, words in (({"api_key": f"file:{self.root / 'missing'}"}, "cannot be read"),
                             ({"api_key": "two words"}, "not one word"),
                             ({"api_key": "k", "api_url": "ftp://x"}, "http"),
                             ({"api_key": "k", "api_header": "Bad Name: v"}, "Name: value"),
                             ({"api_key": "k", "api_header": "X-A:"}, "Name: value"),
                             ({"api_key": "k", "api_header": "X-A:\tb"}, "one line")):
            with self.subTest(model=model), self.assertRaisesRegex(runtime.PermanentError, words):
                runtime.api_route(model)
        # A bare value may hold a colon (not ": "); a URL that names the endpoint is cut there.
        for header in ("team:alpha", "https://x"):
            self.assertEqual(runtime.api_route({"api_key": "k", "api_header": header}).headers,
                             {"X-CLIProxy-Source": header})
        self.assertEqual(runtime.api_route({"api_key": "k", "api_url": "https://h/v1/responses"}).base_url,
                         "https://h/v1")
        self.assertEqual(runtime.recorded_model({"api_key": "k", "model": "m"}),
                         {"api_key": "<private>", "model": "m"})

    def test_a_written_key_is_never_shown_in_records_or_change_notes(self):
        import cli_observer, engine, goal, runtime
        observer = cli_observer.Observer(self.root / "call", {"api_key": "k-secret", "env": {"A": "b"},
                                                               "model": "m"}, self.root, 0.0)
        observer._stream.close()
        self.assertEqual(observer.model, {"api_key": "<private>", "model": "m"})
        lines = []
        engine.compare({"models": {"judge": {}}}, {"models": {"judge": {"api_key": "k-secret"}}}, "", lines)
        engine.compare({"models": {"judge": {"api_key": "k-old"}}}, {"models": {"judge": {"api_key": "k-new"}}},
                       "", lines)
        self.assertEqual(lines, ["models.judge.api_key: added (<private>)",
                                 "models.judge.api_key: <private> -> <private>"])
        self.assertEqual(engine.shown("file:~/key", "models.judge.api_key"), "file:~/key")
        # A legacy goal session (llm(goal=True)): the same provider, the scrub last, no key.
        model = {"effort": "max", "api_key": "k-secret", "api_url": "https://proxy.example",
                 "shell_env": {"CPLUS_INCLUDE_PATH": "/sdk"}, "env": {"CODEX_HOME": str(self.root / "none")}}
        overrides = goal.config_overrides(model)
        self.assertEqual(overrides["model_provider"], "mh_api")
        self.assertEqual(overrides["model_providers.mh_api"]["base_url"], "https://proxy.example/v1")
        self.assertEqual(list(overrides)[-1], "shell_environment_policy.ignore_default_excludes")
        self.assertNotIn("k-secret", repr(overrides))

    def test_a_runs_model_catalog_is_frozen_checked_and_repaired(self):
        import runtime
        home = self.source_home("")
        source = home / "models_cache.json"
        source.write_text('{"models": [{"slug": "m", "v": "one"}]}')
        records = self.root / "records"
        environment = {"CODEX_HOME": str(home)}
        warnings = []
        frozen = records / "private" / "codex-models.json"
        with patch.object(runtime, "RUN_TAG", str(records)), patch.object(runtime, "CATALOG_WAIT", 0), \
                patch.object(runtime, "WARN", lambda text, where: warnings.append(text)):
            # the source is being rewritten at the first call (empty), then whole: the copy is taken again
            real, calls = runtime.shutil.copyfile, []
            def torn(src, dst):
                calls.append(src)
                if len(calls) == 1:
                    Path(dst).write_text("")
                    return dst
                return real(src, dst)
            with patch.object(runtime.shutil, "copyfile", torn):
                self.assertEqual(runtime.api_catalog({"model": "m", "command": [str(self.native)]}, environment), frozen)
            self.assertEqual(len(calls), 2)
            source.write_text('{"models": [{"slug": "m", "v": "two"}]}')  # refreshed later: not taken
            self.assertEqual(runtime.api_catalog({"model": "m", "command": [str(self.native)]}, environment), frozen)
            self.assertIn('"one"', frozen.read_text())
            route = runtime.api_route({"api_key": "k", "model": "m", "env": environment})
            self.assertEqual(route.settings(), {"model_catalog_json": str(frozen)})
            self.assertEqual(route.route()["catalog"], str(frozen))
            self.assertEqual(route.route()["catalog_sha256"], runtime.digest(frozen))
            # a model the frozen catalog lacks: Codex's built-in catalog, and a warning
            self.assertIsNone(runtime.api_catalog({"model": "other", "command": [str(self.native)]}, environment))
            self.assertEqual(runtime.api_route({"api_key": "k", "model": "other", "env": environment}).route()["catalog"],
                             "built-in")
            # a frozen file that is not a catalog is replaced by a checked copy
            frozen.write_text("{cut")
            self.assertEqual(runtime.api_catalog({"model": "m", "command": [str(self.native)]}, environment), frozen)
            self.assertIn('"two"', frozen.read_text())
            # no usable source at all: no catalog, one warning
            source.write_text('{"not": "a catalog"}')
            with patch.object(runtime, "RUN_TAG", str(self.root / "other-run")):
                self.assertIsNone(runtime.api_catalog({"model": "m", "command": [str(self.native)]}, environment))
                self.assertIsNone(runtime.api_catalog({"model": "m", "command": [str(self.native)]}, environment))
        self.assertEqual(sum("has no other" in text for text in warnings), 1)
        self.assertEqual(sum("no usable model catalog" in text for text in warnings), 1)
        self.assertFalse(list((records / "private").glob(".codex-models.json.*")))

    @unittest.skipUnless(Path("/Users/yonggangjiang/.codex/packages/standalone/releases/0.160.0-aarch64-apple-darwin/bin/codex").is_file(),
                         "needs the native Codex 0.160.0")
    def test_codex_refuses_a_catalog_with_a_value_it_does_not_know(self):
        import runtime
        codex = "/Users/yonggangjiang/.codex/packages/standalone/releases/0.160.0-aarch64-apple-darwin/bin/codex"
        good = self.root / "good.json"
        good.write_text(json.dumps({"models": [{
            "slug": "m", "display_name": "m", "description": "d", "default_reasoning_level": "medium",
            "supported_reasoning_levels": [], "shell_type": "shell_command", "visibility": "list",
            "supported_in_api": True, "priority": 1}]}))
        bad = self.root / "bad.json"
        bad.write_text(good.read_text().replace('"shell_command"', '"future_shell"'))
        self.assertFalse(runtime.codex_parses_catalog(codex, bad))
        self.assertTrue(runtime.codex_parses_catalog(sys.executable, bad))  # not Codex: not checked

    def test_a_login_route_is_recorded_as_built_in_or_its_base_url(self):
        resolved = env.resolve({"command": [str(self.native)]}, self.base)
        self.assertEqual(resolved.route(), {"provider": "openai", "openai_base_url": None, "from": "built-in"})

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

    def test_the_harness_sandbox_launcher_is_the_models_own_native_codex(self):
        # A web UI started from a plain shell (2026-10-16): PATH's first codex is a zsh wrapper
        # the resolver refuses, while the model names the native Codex, which then launches the
        # harness's `codex sandbox` too, --no-daemon kept.
        shell = self.root / "local-bin"
        shell.mkdir()
        (shell / "codex").write_text("#!/bin/zsh\nset -eu\nexport CODEX_HOME=/nowhere\n"
                                     f'exec {self.native} --no-daemon "$@"\n')
        (shell / "codex").chmod(0o700)
        private = {"HOME": str(self.home), "CODEX_HOME": str(self.home / ".codex")}
        with patch.dict(os.environ, {**private, "PATH": str(shell)}):
            with self.assertRaisesRegex(ValueError, "Unsupported Codex shell wrapper"):
                env.resolve({"command": ["codex"]})  # the launcher until 2026-10-16
            resolved = env.resolve({"command": [str(self.native)]}, self.base)
            self.assertEqual(env.sandbox_command(resolved), [str(self.native), "--no-daemon"])
        # A fake CLI of a test (a script, or an interpreter with its arguments) has no `sandbox`
        # subcommand: the Codex on PATH launches the sandbox, as before.
        on_path = self.root / "bin" / "codex"
        on_path.parent.mkdir()
        on_path.write_bytes(self.native.read_bytes())
        on_path.chmod(0o700)
        script = self.root / "fake"
        script.write_text("#!/usr/bin/python3\nprint('not run')\n")
        script.chmod(0o700)
        with patch.dict(os.environ, {**private, "PATH": str(on_path.parent)}):
            for command in ([str(script)], [sys.executable, "-B", str(script)]):
                with self.subTest(command=command):
                    fake = env.resolve({"command": command}, self.base, allow_test_script=True)
                    self.assertEqual(env.sandbox_command(fake), [str(on_path), "--no-daemon"])

    def test_unknown_provider_fields_fail_without_echoing_values(self):
        self.source_home('model_provider="custom"\n[model_providers.custom]\ncommand="secret-command"\n')
        with self.assertRaises(ValueError) as error:
            env.resolve({"command": [str(self.native)]}, self.base)
        self.assertNotIn("secret-command", str(error.exception))


if __name__ == "__main__":
    unittest.main()
