"""scripts/agent-plugin: the per-deployment plugin marketplace for Claude Code, Codex and omp."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from harness import REPO

pytestmark = pytest.mark.profile_local

URL = "https://docs-mcp.example.test/mcp"
COMMANDS = {"connect", "document", "ingest", "ask", "lint"}
SKILLS = {"docs-ingest", "docs-query", "docs-lint", "docs-capture"}


def build(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(REPO / "scripts" / "agent-plugin"), *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )


def frontmatter(path: Path) -> tuple[dict[str, object], str]:
    text = path.read_text()
    assert text.startswith("---\n"), path
    head, body = text[4:].split("\n---\n", 1)
    meta = yaml.safe_load(head)
    assert isinstance(meta, dict), path
    return meta, body


def test_every_harness_gets_the_address_and_the_skills(tmp_path: Path) -> None:
    out = tmp_path / "market"
    result = build("--url", URL, "--out", str(out))
    assert result.returncode == 0, result.stderr

    plugin = out / "docs-vault"
    claude_server = json.loads((plugin / ".mcp.json").read_text())["mcpServers"]["vault"]
    portable_server = json.loads((plugin / "mcp.json").read_text())["mcpServers"]["vault"]
    assert claude_server == {"type": "http", "url": URL}
    assert portable_server == {"type": "streamable-http", "url": URL}  # omp rejects extra fields

    for catalog in (
        out / ".claude-plugin" / "marketplace.json",
        out / ".agents" / "plugins" / "marketplace.json",
    ):
        entry = json.loads(catalog.read_text())["plugins"][0]
        assert entry["name"] == "docs-vault"
    for skill in (REPO / "vault-template" / "skills").iterdir():
        assert (plugin / "skills" / skill.name / "SKILL.md").read_text() == (
            skill / "SKILL.md"
        ).read_text()

    # Rebuilding with a new address replaces the old one everywhere.
    other = "https://vault.example.test/mcp"
    assert build("--url", other, "--out", str(out)).returncode == 0
    assert URL not in "".join(p.read_text() for p in out.rglob("*.json"))


def test_portable_version_grows_only_when_the_plugin_changes(tmp_path: Path) -> None:
    """omp reads plugin.json's version and its auto-update installs only a newer semver: a
    rebuild keeps the version when the plugin's files are unchanged and gets a newer one when they
    change. Claude Code's catalog and manifest carry none (it versions by commit)."""
    out = tmp_path / "market"

    def version() -> tuple[int, str]:
        manifest = json.loads((out / "docs-vault" / "plugin.json").read_text())
        match = re.fullmatch(r"0\.2\.(\d{14})\+([0-9a-f]{12})", manifest["version"])
        assert match, manifest["version"]
        return int(match[1]), match[2]

    assert build("--url", URL, "--out", str(out)).returncode == 0
    first = version()
    assert build("--url", URL, "--out", str(out)).returncode == 0
    assert version() == first
    capture = build("--url", URL, "--out", str(out), "--capture-repos", "github.com/acme/*")
    assert capture.returncode == 0, capture.stderr
    second = version()
    assert second[0] > first[0] and second[1] != first[1]  # newer, even within the same second

    assert (
        "version"
        not in json.loads((out / ".claude-plugin" / "marketplace.json").read_text())["plugins"][0]
    )
    assert "version" not in json.loads(
        (out / "docs-vault" / ".claude-plugin" / "plugin.json").read_text()
    )


def test_plugin_ships_the_authoring_commands_and_capture_skill(tmp_path: Path) -> None:
    out = tmp_path / "market"
    assert build("--url", URL, "--out", str(out)).returncode == 0
    plugin = out / "docs-vault"

    commands = {p.stem: p for p in (plugin / "commands").glob("*.md")}
    assert set(commands) == COMMANDS
    for name, path in commands.items():
        meta, _ = frontmatter(path)
        assert meta.get("description"), name

    skills = {p.parent.name for p in (plugin / "skills").glob("*/SKILL.md")}
    assert skills == SKILLS
    for name in skills:
        meta, _ = frontmatter(plugin / "skills" / name / "SKILL.md")
        assert meta["name"] == name
        assert meta.get("description")


@pytest.mark.skipif(shutil.which("claude") is None, reason="Claude Code CLI not installed")
def test_claude_validates_the_marketplace_and_plugin(tmp_path: Path) -> None:
    out = tmp_path / "market"
    assert build("--url", URL, "--out", str(out)).returncode == 0
    for target in (out, out / "docs-vault"):
        result = subprocess.run(
            ["claude", "plugin", "validate", str(target)],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "url",
    [
        'https://docs.example.test/mcp", "x": "y',  # would break out of the JSON string
        "http://docs.example.test/mcp",  # plain http off loopback
        "javascript:alert(1)",
    ],
)
def test_unsafe_addresses_are_refused(tmp_path: Path, url: str) -> None:
    out = tmp_path / "market"
    result = build("--url", url, "--out", str(out))
    assert result.returncode != 0
    assert not out.exists()


@pytest.mark.parametrize(
    "repos",
    [
        "*",
        "github.com/*",  # a whole host
        "github.com/org/*/x",
        "github.com/org/app/extra",  # GitHub ids are owner/name
        "github.com/org/$(id)",
        "https://github.com/org/*",
        "github.com/org/../app",
        "github.com/org/app\ngit.example/x/*",
        "git.example/group/*;touch x",
    ],
)
def test_unsafe_capture_allowlists_are_refused(tmp_path: Path, repos: str) -> None:
    out = tmp_path / "market"
    result = build("--url", URL, "--out", str(out), "--capture-repos", repos)
    assert result.returncode != 0
    assert not out.exists()


def test_refuses_to_overwrite_an_unrelated_folder(tmp_path: Path) -> None:
    out = tmp_path / "notes"
    out.mkdir()
    (out / "keep.md").write_text("mine")
    result = build("--url", URL, "--out", str(out))
    assert result.returncode != 0
    assert (out / "keep.md").read_text() == "mine"
    assert not (out / "docs-vault").exists()


def catalog_sources(out: Path) -> tuple[str, str]:
    claude = json.loads((out / ".claude-plugin" / "marketplace.json").read_text())["plugins"][0]
    codex = json.loads((out / ".agents" / "plugins" / "marketplace.json").read_text())["plugins"][0]
    assert claude["name"] == codex["name"] == "docs-vault"
    return claude["source"], codex["source"]["path"]


def portable_version(plugin: Path) -> tuple[int, str]:
    manifest = json.loads((plugin / "plugin.json").read_text())
    match = re.fullmatch(r"0\.2\.(\d{14})\+([0-9a-f]{12})", manifest["version"])
    assert match, manifest["version"]
    return int(match[1]), match[2]


def test_plugin_dir_moves_the_generated_plugin_and_keeps_its_identity(tmp_path: Path) -> None:
    """A deployment repo that also holds live docs renames docs-vault/ to plugin/: the installed
    name and server stay, both catalogs point at the new folder, omp sees a newer version, a
    rerun is stable and nothing else in the repo is touched."""
    out = tmp_path / "market"
    repos = "github.com/bookbot-hive/*,github.com/bookbot-kids/*"
    assert build("--url", URL, "--out", str(out), "--capture-repos", repos).returncode == 0
    before = portable_version(out / "docs-vault")
    (out / "vault" / "wiki").mkdir(parents=True)
    (out / "vault" / "wiki" / "page.md").write_text("live")
    (out / "ops").mkdir()
    (out / "ops" / "notes.md").write_text("ops")
    (out / "README.md").write_text("repo readme")

    moved = build(
        "--url", URL, "--out", str(out), "--plugin-dir", "plugin", "--capture-repos", repos
    )
    assert moved.returncode == 0, moved.stderr
    plugin = out / "plugin"
    assert not (out / "docs-vault").exists()
    assert catalog_sources(out) == ("./plugin", "./plugin")
    for manifest in (plugin / "plugin.json", plugin / ".claude-plugin" / "plugin.json"):
        assert json.loads(manifest.read_text())["name"] == "docs-vault"
    assert json.loads((plugin / ".mcp.json").read_text())["mcpServers"]["vault"]["url"] == URL
    assert (plugin / "hooks" / "capture-repos").read_text() == (
        "github.com/bookbot-hive/*\ngithub.com/bookbot-kids/*\n"
    )
    after = portable_version(plugin)
    assert after[0] > before[0] and after[1] != before[1]  # same files, newer for omp

    rerun = build(
        "--url", URL, "--out", str(out), "--plugin-dir", "plugin", "--capture-repos", repos
    )
    assert rerun.returncode == 0, rerun.stderr
    assert portable_version(plugin) == after
    assert (out / "vault" / "wiki" / "page.md").read_text() == "live"
    assert (out / "ops" / "notes.md").read_text() == "ops"
    assert (out / "README.md").read_text() == "repo readme"
    assert sorted(p.name for p in out.iterdir()) == [
        ".agents",
        ".claude-plugin",
        "README.md",
        "ops",
        "plugin",
        "vault",
    ]

    back = build("--url", URL, "--out", str(out), "--capture-repos", repos)
    assert back.returncode == 0, back.stderr
    assert not plugin.exists()
    assert catalog_sources(out) == ("./docs-vault", "./docs-vault")
    assert portable_version(out / "docs-vault")[0] > after[0]


@pytest.mark.parametrize(
    "plugin_dir", ["vault", "ops", "../plugin", "a/b", ".git", "Plugin", "plugin-", ""]
)
def test_unsafe_plugin_dirs_are_refused(tmp_path: Path, plugin_dir: str) -> None:
    out = tmp_path / "market"
    assert build("--url", URL, "--out", str(out)).returncode == 0
    (out / "vault").mkdir()
    (out / "vault" / "page.md").write_text("live")
    before = sorted(str(p.relative_to(out)) for p in out.rglob("*"))
    result = build("--url", URL, "--out", str(out), "--plugin-dir", plugin_dir)
    assert result.returncode != 0
    assert sorted(str(p.relative_to(out)) for p in out.rglob("*")) == before
    assert (out / "vault" / "page.md").read_text() == "live"


def test_plugin_dir_refuses_an_unrelated_folder(tmp_path: Path) -> None:
    out = tmp_path / "market"
    assert build("--url", URL, "--out", str(out)).returncode == 0
    (out / "plugin").mkdir()
    (out / "plugin" / "keep.md").write_text("mine")
    result = build("--url", URL, "--out", str(out), "--plugin-dir", "plugin")
    assert result.returncode != 0
    assert (out / "plugin" / "keep.md").read_text() == "mine"
    assert (out / "docs-vault" / "plugin.json").exists()
    assert catalog_sources(out) == ("./docs-vault", "./docs-vault")


def test_catalog_pointing_at_an_unrelated_folder_leaves_it_alone(tmp_path: Path) -> None:
    out = tmp_path / "market"
    assert build("--url", URL, "--out", str(out)).returncode == 0
    (out / "notes").mkdir()
    (out / "notes" / "keep.md").write_text("mine")
    for catalog in (
        out / ".claude-plugin" / "marketplace.json",
        out / ".agents" / "plugins" / "marketplace.json",
    ):
        catalog.write_text(catalog.read_text().replace('"./docs-vault"', '"./notes"'))
    result = build("--url", URL, "--out", str(out), "--plugin-dir", "plugin")
    assert result.returncode == 0, result.stderr
    assert (out / "notes" / "keep.md").read_text() == "mine"
    assert catalog_sources(out) == ("./plugin", "./plugin")
