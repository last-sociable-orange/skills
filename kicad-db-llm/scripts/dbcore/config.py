"""Where things live: the library tree, the database, and the sibling skills.

Defaults describe the ``kicad_lib`` layout this skill was written for:

    kicad_lib/
      Symbol/Standard/Standard.kicad_sym     read-only standard symbols
      Symbol/Symbol/<NAME>.kicad_sym         one downloaded symbol per file
      Footprint/Standard.pretty/<NAME>.kicad_mod
      Footprint/Footprint.pretty/<NAME>.kicad_mod
      Step/<NAME>.stp
      components.db                          the database library

Everything is overridable, because another project may name its tree
differently. Override order, lowest priority first:

1. the defaults below,
2. ``kicad_db.json`` next to this skill's ``SKILL.md``,
3. ``--config <file>``,
4. explicit command-line flags (``--libs-root``, ``--db``).

**``libs_root`` is never an absolute path in a config file.** A relative ``libs_root`` (or
``database``) is resolved against the *project root* — the nearest ancestor of this skill
folder that owns a ``kicad_lib`` directory — not against the current working directory, so
the config keeps working from any working directory. An absolute path supplied by a config
file is refused at load time (``ConfigProblem``): it breaks as soon as the project is moved
or cloned elsewhere, and it silently keeps pointing at whatever stale copy of the library
happens to sit at that path, so rows get written into a tree KiCad never reads. The
``--libs-root`` command-line flag may be absolute — that is a one-off explicit act, not a
portability promise.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SKILL_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = SKILL_ROOT / "scripts"

DEFAULTS: dict[str, Any] = {
    #: root of the library tree; resolved at runtime when left empty
    "libs_root": "",
    #: the SQLite file KiCad's database library reads; resolved from libs_root
    "database": "",
    "symbols": {
        "standard": {
            "nickname": "Standard",
            "file": "Symbol/Standard/Standard.kicad_sym",
        },
        "parts": {
            "nickname": "Symbol",
            "folder": "Symbol/Symbol",
            "suffix": ".kicad_sym",
        },
    },
    "footprints": {
        "standard": {
            "nickname": "Standard",
            "folder": "Footprint/Standard.pretty",
        },
        "parts": {
            "nickname": "Footprint",
            "folder": "Footprint/Footprint.pretty",
            "suffix": ".kicad_mod",
        },
    },
    "models": {
        "folder": "Step",
        "suffixes": [".stp", ".step"],
        #: written into a staged footprint's (model …) block
        "reference": "${KIPRJMOD}/../kicad_lib/Step/{name}.stp",
    },
    #: sibling skills, called as subprocesses
    "lcsc_parts": "",
    "lcsc_libs": "",
    #: en_US (lcsc.com, USD, English parameters) or zh_CN (szlcsc.com, CNY)
    "language": "en_US",
}


class ConfigProblem(RuntimeError):
    """A configuration the skill cannot act on."""


def _find_project_root() -> Path | None:
    """The nearest ancestor of this skill that owns a ``kicad_lib`` folder.

    For ``<project>/.dsh/skills/kicad_db_llm`` that is ``<project>``. It is the anchor every
    relative path in ``kicad_db.json`` is resolved against, which is what keeps the config
    independent of both the working directory and the machine.
    """
    for parent in [SKILL_ROOT, *SKILL_ROOT.parents]:
        if (parent / "kicad_lib").is_dir():
            return parent
    return None


def _default_libs_root() -> str:
    """``<project>/kicad_lib`` found by walking up from the skill; empty when not found."""
    root = _find_project_root()
    return str(root / "kicad_lib") if root is not None else ""


def _is_absolute_path(value: str) -> bool:
    """True for any spelling of an absolute path, on either platform.

    ``Path("/x").is_absolute()`` is False on Windows (a root-relative path is not anchored),
    and a UNC share starts with a separator too, so the drive and the leading separator are
    both checked.
    """
    text = value.strip()
    if not text:
        return False
    return Path(text).is_absolute() or bool(Path(text).drive) or text[0] in "/\\"


def _reject_absolute_libs_root(source: Path, payload: dict[str, Any]) -> None:
    """Refuse an absolute ``libs_root`` in a config *file*.

    A file is a portable artefact; the command line is not. See the module docstring.
    """
    raw = payload.get("libs_root")
    if raw in (None, ""):
        return
    text = str(raw).strip()
    if not _is_absolute_path(text):
        return
    anchor = _find_project_root()
    raise ConfigProblem(
        f"{source}: 'libs_root' must be a project-relative path, not {text!r}. "
        f"Set \"libs_root\": \"kicad_lib\" (resolved against the project root, "
        f"{anchor if anchor is not None else 'the folder holding kicad_lib'}), or leave the "
        f"key out and let the skill auto-detect it, or pass --libs-root on the command line "
        f"for a one-off absolute path."
    )


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise ConfigProblem(f"cannot read config {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigProblem(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigProblem(f"{path} must contain a JSON object")
    return data


@dataclass
class Location:
    """One library: a nickname plus the file or folder behind it."""

    nickname: str
    path: Path
    is_folder: bool

    def describe(self) -> str:
        kind = "folder" if self.is_folder else "file"
        return f"{self.nickname} ({kind}: {self.path})"


@dataclass
class Config:
    data: dict[str, Any] = field(default_factory=dict)
    sources: list[str] = field(default_factory=list)
    #: anchor for relative paths in ``kicad_db.json``; None means "find it from the skill"
    project_root: Path | None = None

    # -- paths ---------------------------------------------------------

    def _anchor(self) -> Path:
        """The directory a relative path from a config file is resolved against."""
        root = self.project_root or _find_project_root()
        return root if root is not None else Path.cwd()

    def _resolve(self, raw: str) -> Path:
        """Absolute paths pass through; relative ones hang off the project root."""
        candidate = Path(raw).expanduser()
        return candidate if candidate.is_absolute() else self._anchor() / candidate

    @property
    def libs_root(self) -> Path:
        raw = str(self.data.get("libs_root") or "").strip()
        if not raw:
            raise ConfigProblem(
                "no kicad_lib folder found. Leave 'libs_root' out of kicad_db.json to "
                "auto-detect it, set it to the project-relative folder (\"kicad_lib\"), "
                "or pass --libs-root <path>."
            )
        return self._resolve(raw)

    @property
    def database(self) -> Path:
        raw = str(self.data.get("database") or "").strip()
        if raw:
            return self._resolve(raw)
        return self.libs_root / "components.db"

    def path(self, relative: str) -> Path:
        candidate = Path(relative).expanduser()
        return candidate if candidate.is_absolute() else self.libs_root / candidate

    # -- libraries -----------------------------------------------------

    @property
    def standard_symbol(self) -> Location:
        section = self.data["symbols"]["standard"]
        return Location(str(section["nickname"]), self.path(str(section["file"])), False)

    @property
    def part_symbols(self) -> Location:
        section = self.data["symbols"]["parts"]
        return Location(str(section["nickname"]), self.path(str(section["folder"])), True)

    @property
    def standard_footprints(self) -> Location:
        section = self.data["footprints"]["standard"]
        return Location(str(section["nickname"]), self.path(str(section["folder"])), True)

    @property
    def part_footprints(self) -> Location:
        section = self.data["footprints"]["parts"]
        return Location(str(section["nickname"]), self.path(str(section["folder"])), True)

    @property
    def symbol_suffix(self) -> str:
        return str(self.data["symbols"]["parts"].get("suffix") or ".kicad_sym")

    @property
    def footprint_suffix(self) -> str:
        return str(self.data["footprints"]["parts"].get("suffix") or ".kicad_mod")

    @property
    def step_folder(self) -> Path:
        return self.path(str(self.data["models"]["folder"]))

    @property
    def step_suffixes(self) -> tuple[str, ...]:
        return tuple(str(item) for item in self.data["models"]["suffixes"])

    def model_reference(self, name: str) -> str:
        # ``{name}`` is substituted; ``${KIPRJMOD}`` and any other braces are left
        # alone, which ``str.format`` would not do.
        return str(self.data["models"]["reference"]).replace("{name}", name)

    # -- sibling skills -------------------------------------------------

    @property
    def lcsc_parts_cli(self) -> Path:
        raw = str(self.data.get("lcsc_parts") or "").strip()
        if raw:
            return Path(raw).expanduser()
        return SKILL_ROOT.parent / "lcsc-parts" / "scripts" / "lcsc.py"

    @property
    def lcsc_libs_cli(self) -> Path:
        raw = str(self.data.get("lcsc_libs") or "").strip()
        if raw:
            return Path(raw).expanduser()
        return SKILL_ROOT.parent / "lcsc-libs" / "scripts" / "lcsc_libs.py"

    @property
    def language(self) -> str:
        return str(self.data.get("language") or "en_US")


def load(
    *,
    config_path: str | Path | None = None,
    libs_root: str | Path | None = None,
    database: str | Path | None = None,
    language: str | None = None,
) -> Config:
    data = copy.deepcopy(DEFAULTS)
    sources: list[str] = []
    if not data["libs_root"]:
        found = _default_libs_root()
        if found:
            data["libs_root"] = found
            sources.append(f"auto-detected libs_root: {found}")

    local = SKILL_ROOT / "kicad_db.json"
    if local.is_file():
        payload = _read_json(local)
        _reject_absolute_libs_root(local, payload)
        data = _deep_merge(data, payload)
        sources.append(f"merged {local}")
    if config_path:
        path = Path(config_path).expanduser()
        payload = _read_json(path)
        _reject_absolute_libs_root(path, payload)
        data = _deep_merge(data, payload)
        sources.append(f"merged {path}")
    if libs_root:
        data["libs_root"] = str(Path(libs_root).expanduser())
        data["database"] = ""  # follow the new root unless --db says otherwise
        sources.append(f"libs_root from command line: {data['libs_root']}")
    if database:
        data["database"] = str(Path(database).expanduser())
        sources.append(f"database from command line: {data['database']}")
    if language:
        # The CLI flag must beat both the default and the config file, otherwise a part
        # that only exists on one storefront reads as a missing part.
        data["language"] = str(language)
        sources.append(f"language from command line: {data['language']}")
    return Config(data=data, sources=sources, project_root=_find_project_root())
