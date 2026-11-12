"""Resolve trusted Codex installation settings without executing shell wrappers.

Only the native executable (or the explicitly recognized local routing wrapper) is
accepted in production. Credentials and provider definitions stay in memory and the
private Codex home; neither should be included in launch/request telemetry (launch.json
keeps only the route: the provider's name and base URL). A model with an api_key
(runtime.api_route) reaches its endpoint with that key instead of the Codex login.
"""
from __future__ import annotations

import base64
import copy
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import threading
import tomllib
import uuid

import runtime


_UNSET = ("CODEX_HOME OPENAI_BASE_URL OPENAI_API_KEY ANTHROPIC_BASE_URL "
          "ANTHROPIC_AUTH_TOKEN ANTHROPIC_API_KEY CLAUDE_CONFIG_DIR "
          "ANTHROPIC_DEFAULT_OPUS_MODEL ANTHROPIC_DEFAULT_SONNET_MODEL "
          "ANTHROPIC_DEFAULT_HAIKU_MODEL")
_WRAPPER_PREFIX = '''set -eu
task_codex_command=''
task_skip_next=0
for task_argument in "$@"; do
if (( task_skip_next )); then
task_skip_next=0
continue
fi
case "$task_argument" in
-c|--config|-C|--cd|-m|--model|-p|--profile|-s|--sandbox|-a|--ask-for-approval|--enable|--disable|--remote|--remote-auth-token-env|--add-dir|-i|--image)
task_skip_next=1 ;;
--) break ;;
-*) ;;
*) task_codex_command="$task_argument"; break ;;
esac
done
if [[ "$task_codex_command" == 'app' ]]; then
'''
_PROVIDER_FIELDS = frozenset({
    "name", "base_url", "env_key", "env_key_instructions", "experimental_bearer_token",
    "wire_api", "query_params", "http_headers", "env_http_headers", "request_max_retries",
    "stream_max_retries", "stream_idle_timeout_ms", "requires_openai_auth", "supports_websockets",
    "supports_responses_websockets_v2", "supports_audio", "supports_remote_compaction",
    "auth",
})
_PROVIDER_AUTH_FIELDS = frozenset({"command", "args", "timeout_ms", "refresh_interval_ms", "cwd"})
PUBLIC_MODEL_METADATA = frozenset({
    "slug", "context_window", "max_context_window", "effective_context_window_percent",
    "supported_reasoning_levels", "default_reasoning_level",
    "supports_reasoning_summary_parameter", "default_reasoning_summary",
})
_NATIVE_HEADERS = (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf",
                   b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca", b"MZ")


def _literal(value, environment):
    """Parse one literal shell word; never evaluate shell code or substitutions."""
    if any(x in value for x in ("`", "$(", "\n", "\r", ";", "|", "&", ">", "<")):
        raise ValueError("Unsupported dynamic expression in configured Codex wrapper")
    value = value.replace("${HOME}", environment.get("HOME", str(Path.home())))
    value = value.replace("$HOME", environment.get("HOME", str(Path.home())))
    if "$" in value:
        raise ValueError("Only a literal HOME expansion is supported in the Codex wrapper")
    try:
        words = shlex.split(value)
    except ValueError:
        raise ValueError("Malformed literal in configured Codex wrapper") from None
    if len(words) != 1 or not words[0]:
        raise ValueError("Expected one literal path in configured Codex wrapper")
    return words[0]


def _wrapper(text, environment):
    """Recognize the installed desktop/CLI split wrapper in its entirety.

    This intentionally is not a shell interpreter. Even an extra command in a
    recognized wrapper makes it unsupported, before any credential file is read.
    """
    lines = [line.strip() for line in text.splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    prefix = _WRAPPER_PREFIX.strip().splitlines()
    if lines[:len(prefix)] != prefix:
        raise ValueError("Unsupported Codex shell wrapper; configure the native executable explicitly")
    tail = lines[len(prefix):]
    if len(tail) != 9 or tail[0] != "unset " + _UNSET or tail[2] != "fi" \
            or tail[3] != "unset " + _UNSET or tail[6] != 'export OPENAI_API_KEY="$task_proxy_key"' \
            or tail[7] != "unset task_proxy_key":
        raise ValueError("Unsupported Codex routing wrapper body")
    first = re.fullmatch(r'exec (.+) "\$@"', tail[1])
    last = re.fullmatch(r'exec (.+) --no-daemon "\$@"', tail[8])
    home = re.fullmatch(r'export CODEX_HOME=(.+)', tail[4])
    key = re.fullmatch(r'task_proxy_key=\$\(cat (.+)\)', tail[5])
    if not all((first, last, home, key)):
        raise ValueError("Unsupported Codex routing wrapper expressions")
    native = _literal(last[1], environment)
    if native != _literal(first[1], environment):
        raise ValueError("Codex wrapper routes commands to different executables")
    auth_home = _literal(home[1], environment)
    key_path = Path(_literal(key[1], environment))
    if not Path(native).is_absolute() or not Path(auth_home).is_absolute() or not key_path.is_absolute():
        raise ValueError("Codex wrapper paths must be absolute")
    resolved = dict(environment)
    for name in _UNSET.split():
        resolved.pop(name, None)
    # Shell command substitution removes trailing newlines, not spaces.
    try:
        secret = key_path.read_text(encoding="utf-8").rstrip("\n")
    except (OSError, UnicodeError):
        raise ValueError("Cannot read the configured Codex wrapper credential file") from None
    if not secret or "\x00" in secret:
        raise ValueError("The configured Codex wrapper credential is empty or invalid")
    resolved.update(CODEX_HOME=auth_home, OPENAI_API_KEY=secret)
    return [native, "--no-daemon"], resolved


def _native(path):
    try:
        with Path(path).open("rb") as stream:
            return stream.read(4).startswith(_NATIVE_HEADERS)
    except OSError:
        return False


def _validate_provider_auth(auth):
    """Codex's trusted command credential helper; never run it or echo its arguments here."""
    valid = isinstance(auth, dict) and not (set(auth) - _PROVIDER_AUTH_FIELDS)
    if valid:
        command = auth.get("command")
        valid = isinstance(command, str) and bool(command.strip()) and "\x00" not in command
    if valid and "args" in auth:
        valid = isinstance(auth["args"], list) and all(
            isinstance(value, str) and "\x00" not in value for value in auth["args"])
    if valid and "cwd" in auth:
        valid = isinstance(auth["cwd"], str) and "\x00" not in auth["cwd"]
    for name, minimum in (("timeout_ms", 1), ("refresh_interval_ms", 0)):
        if valid and name in auth:
            value = auth[name]
            valid = type(value) is int and minimum <= value <= (1 << 64) - 1
    if not valid:
        raise ValueError("Invalid trusted Codex provider authentication helper definition")


def login_account(home):
    """Which ChatGPT account a Codex home is logged in with: its auth.json's tokens.account_id, else
    the id token's subject; None without such a login (no file, an API key, a file that cannot be
    read). An id, never a secret: steps.harness_try compares a paused try's own home with the
    trusted home, so that a try paused under an account the user has since switched away from
    starts again with the current login instead of resuming (and failing) with the old one."""
    try:
        data = json.loads((Path(home) / "auth.json").read_text(encoding="utf-8"))
        tokens = data.get("tokens") if isinstance(data, dict) else None
        if not isinstance(tokens, dict):
            return None
        if isinstance(tokens.get("account_id"), str) and tokens["account_id"]:
            return tokens["account_id"]
        payload = str(tokens.get("id_token") or "").split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        subject = claims.get("sub") if isinstance(claims, dict) else None
        return subject if isinstance(subject, str) and subject else None
    except (OSError, ValueError, IndexError, TypeError, UnicodeError):
        return None


def sandbox_command(resolved):
    """The `codex sandbox` launcher of a codex-cli-v1 harness (cli_episode.CliEpisode): the base
    model's own native Codex as resolve() made it from models.<base>.command, [native,
    --no-daemon], so the `codex` that PATH names (a shell wrapper resolve() refuses: a UI started
    from a plain shell, 2026-10-16) never matters. Only an isolated test's fake CLI
    (allow_test_script: a script, or an interpreter with its arguments) falls back to the Codex on
    PATH, which has the `sandbox` subcommand the fake lacks; so does a models.<name>.stand_in."""
    if resolved.command[1:] == ["--no-daemon"] and _native(resolved.command[0]):
        return list(resolved.command)
    return resolve({"command": ["codex"]}).command


def untrusted_project(cwd):
    """A thread-config override, applied after candidate configuration."""
    return {"projects": {str(Path(cwd).resolve()): {"trust_level": "untrusted"}}}


@dataclass(repr=False)
class Environment:
    command: list[str]
    environment: dict = field(repr=False)
    auth_home: Path
    provider: str
    _config: dict = field(repr=False)
    api: object = field(default=None, repr=False)  # runtime.ApiRoute: an api_key, not the login
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _homes: dict = field(default_factory=dict, repr=False)
    # models.<name>.stand_in: an offline stand-in program (resolve), which never gets the login
    stand_in: bool = field(default=False, repr=False)

    def __repr__(self):
        return f"Environment(command={self.command!r}, provider={self.provider!r}, credentials=<private>)"

    def for_home(self, home):
        return {**self.environment, "CODEX_HOME": str(Path(home).resolve())}

    def route(self):
        """Where its calls send their model requests, as launch.json keeps it ("route":
        goal.provider_route's shape, which the token profile lists): an API route's base URL, a
        custom provider's, the openai_base_url, else Codex's own endpoint (None)."""
        if self.api is not None:
            return self.api.route()
        if self.provider != "openai":
            base = ((self._config.get("model_providers") or {}).get(self.provider) or {}).get("base_url")
        else:
            base = self._config.get("openai_base_url")
        if isinstance(base, str) and base.strip():
            return {"provider": self.provider, "openai_base_url": base.strip(), "from": "config.toml"}
        return {"provider": self.provider, "openai_base_url": None, "from": "built-in"}

    def recorded_command(self, command):
        """The launch record's argv: private provider definitions stay in the native process only."""
        def recorded(argument):
            prefix = ""
            value = argument
            if value.startswith("--config="):
                prefix, value = "--config=", value[len("--config="):]
            elif value.startswith("-c") and len(value) > 2:
                prefix, value = "-c", value[2:]
            key, equals, _ = value.partition("=")
            root = key.split(".", 1)[0].strip().strip("\"'")
            if equals and root == "model_providers":
                return prefix + key + equals + runtime.PRIVATE
            return argument

        return [recorded(argument) for argument in command]

    def model_metadata(self, model):
        """Selected account metadata for a harness, frozen with the run; no prompts or credentials."""
        if self.stand_in:
            return {}
        frozen = Path(runtime.RUN_TAG) / "private" / runtime.API_CATALOG if runtime.RUN_TAG else None
        if self.api is None and not (self.auth_home / "models_cache.json").is_file() \
                and not (frozen and frozen.is_file()):
            return {}
        source = (self.api.catalog if self.api is not None else
                  runtime.api_catalog({**model, "command": self.command}, self.environment))
        if source is None:
            return {}
        try:
            catalog = json.loads(Path(source).read_text(encoding="utf-8"))
            for entry in catalog.get("models", []):
                if isinstance(entry, dict) and entry.get("slug") == model.get("model"):
                    return {key: copy.deepcopy(entry[key]) for key in PUBLIC_MODEL_METADATA if key in entry}
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        return {}

    def install_home(self, target, work):
        """Import authentication and selected HTTP provider only; no user plugins/rules/trust. An
        API route (api_key) needs no login: the account's auth.json stays out."""
        target = Path(target)
        if target.is_symlink():
            raise ValueError("The private Codex home must not be a symlink")
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        target.chmod(0o700)
        if target.resolve() == self.auth_home.resolve():
            raise ValueError("The private Codex home must differ from the source authentication home")
        for name in ("models_cache.json",) if self.api is not None or self.stand_in \
                else ("auth.json", "models_cache.json"):
            source, destination = self.auth_home / name, target / name
            if destination.is_symlink():
                raise ValueError("A private Codex authentication file must not be a symlink")
            if source.is_file() and not destination.exists():
                with source.open("rb") as incoming:
                    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, "wb") as outgoing:
                        shutil.copyfileobj(incoming, outgoing)
            if destination.exists():
                destination.chmod(0o600)
        config = copy.deepcopy(self._config)
        if self.api is not None and self.api.catalog:
            # the run's frozen model catalog, copied into this home: Codex reads it from here, also
            # inside runner.cli_transport_sandbox's outer profile, which cannot read <records>/private
            catalog = target / runtime.API_CATALOG
            shutil.copyfile(self.api.catalog, catalog)
            catalog.chmod(0o600)
            config["model_catalog_json"] = str(catalog.resolve())
        with self._lock:
            self._homes[str(target.resolve())] = config
            self.ensure_untrusted(target, work)

    def home_config(self, home):
        """A copy of what the private home's config.toml holds (install_home, ensure_untrusted): the
        launcher's -c flags for a harness that gives --ignore-user-config (cli_episode.home_flags)."""
        with self._lock:
            return copy.deepcopy(self._homes.get(str(Path(home).resolve()), {}))

    def ensure_untrusted(self, home, cwd):
        """Call before each real CLI launch / thread cwd change, never from the candidate."""
        with self._lock:
            root = Path(home).resolve()
            config = self._homes[str(root)]
            config.setdefault("projects", {}).update(untrusted_project(cwd)["projects"])
            text = "\n".join(f"{runtime.toml_key(k)} = {runtime.toml_value(v)}" for k, v in config.items()) + "\n"
            path = root / (".config-" + uuid.uuid4().hex)
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    stream.write(text)
                os.replace(path, root / "config.toml")
            finally:
                path.unlink(missing_ok=True)


def resolve(model, base_environment=None, *, allow_test_script=False):
    """Resolve evaluator-owned model configuration. Never accept candidate environment.

    allow_test_script is only for isolated fake-CLI unit tests, not production runs; a model whose
    file sets `stand_in: true` (an offline stand-in program, such as the web UI's demo's
    ui/demo/fake_codex.py) is taken the same way, with Codex's built-in provider and nothing of
    the trusted home: no provider definition, and no login (install_home).
    Unknown wrappers fail closed rather than changing authentication or routing.
    """
    environment = {**(runtime.cli_environment() if base_environment is None else base_environment),
                   **model.get("env", {})}
    stand_in = model.get("stand_in") is True
    allow_test_script = allow_test_script or stand_in
    command = list(model.get("command") or ["codex"])
    executable = shutil.which(command[0], path=environment.get("PATH"))
    if not executable:
        raise ValueError("The configured Codex executable was not found")
    executable = str(Path(executable).resolve())
    if _native(executable):
        command[0] = executable
    elif allow_test_script:
        command[0] = executable
    else:
        try:
            wrapper = Path(executable).read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            raise ValueError("The configured Codex executable is neither native nor a recognized wrapper") from None
        native, environment = _wrapper(wrapper, environment)
        if not _native(native[0]):
            raise ValueError("The Codex wrapper target is not a native executable")
        command = [str(Path(native[0]).resolve()), *native[1:], *command[1:]]
    if not allow_test_script and any(arg != "--no-daemon" for arg in command[1:]):
        raise ValueError("Configure Codex routing in the trusted home, not extra executable arguments")
    if not allow_test_script and "--no-daemon" not in command:
        command.append("--no-daemon")
    auth_home = runtime.codex_home(environment).resolve()
    if stand_in:
        # An offline stand-in reaches no provider: Codex's built-in one by name, nothing of the
        # trusted home's configuration and, in install_home, no login.
        config = {"model_provider": "openai", "cli_auth_credentials_store": "file"}
        return Environment(command, environment, auth_home, "openai", config, stand_in=True)
    # models.<name>.api_key (runtime.api_route): the provider is the API route, whatever the
    # trusted home configures; its key is in the CLI's environment only, never in the home.
    api = runtime.api_route(model, environment)
    if api is not None:
        provider = runtime.API_PROVIDER
        config = {"model_provider": provider, "cli_auth_credentials_store": "file",
                  "model_providers": {provider: api.definition()}, **api.settings()}
        environment[runtime.API_KEY_VARIABLE] = api.key
        return Environment(command, environment, auth_home, provider, config, api)
    try:
        source = tomllib.loads((auth_home / "config.toml").read_text(encoding="utf-8"))
    except FileNotFoundError:
        source = {}
    except (OSError, ValueError):
        raise ValueError("Cannot read the trusted Codex provider configuration") from None
    # models.<name>.provider (openai: the login) wins over the home's own default provider, which
    # the account's Codex setup may change at any time.
    provider = model.get("model_provider") or model.get("provider") or source.get("model_provider", "openai")
    if not isinstance(provider, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", provider):
        raise ValueError("Invalid configured Codex provider name")
    config = {"model_provider": provider, "cli_auth_credentials_store": "file"}
    for name in ("openai_base_url", "forced_login_method"):
        if name in source:
            config[name] = source[name]
    providers = source.get("model_providers", {})
    definition = providers.get(provider)
    if definition is not None:
        if not isinstance(definition, dict) or set(definition) - _PROVIDER_FIELDS:
            raise ValueError("Unsupported fields in the trusted Codex HTTP provider definition")
        if "auth" in definition:
            _validate_provider_auth(definition["auth"])
        config["model_providers"] = {provider: copy.deepcopy(definition)}
        needed = [definition.get("env_key"), *(definition.get("env_http_headers") or {}).values()]
        for name in needed:
            if isinstance(name, str) and name not in environment and name in os.environ:
                environment[name] = os.environ[name]
    elif provider != "openai":
        raise ValueError("The selected custom Codex provider has no trusted provider definition")
    return Environment(command, environment, auth_home, provider, config)
