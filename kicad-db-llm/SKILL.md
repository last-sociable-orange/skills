---
name: kicad-db-llm
description: "Fill a KiCad database-library SQLite file (components_db / components.db, the 80-column `components` table) from a BOM of LCSC part numbers, using the symbol, footprint and STEP files already in the kicad_lib tree. Use when a BOM exists and the parts must become placeable KiCad database symbols: 'add these parts to the component database', 'fill components.db from this BOM', 'make KiCad's database library show this part', or after lcsc-libs download + worker file staging. Standard library only — no packages, no KiCad needed. Do NOT use it to search parts (use lcsc-parts), to download library files (use lcsc-libs), or to edit `.kicad_dbl` files."
allowed-tools: Bash(python:*), Bash(python3:*)
---

# KiCad database library — fill `components.db` from a BOM

One command turns a BOM line into a row KiCad's **database library** can place:
the symbol, footprint, parameters, price, stock and datasheet, written into the
same 80-column `components` table that `KicadLibGui-LCSC` writes by hand.

The skill decides one thing that a GUI user decides by typing: **which symbol and
which footprint**. It does that from the files on disk, never from a guess.

## The two rules, and how they are enforced

| Rule | How the skill enforces it |
|---|---|
| **Passives use the standard library.** Resistor, capacitor, inductor, ferrite bead, fuse, NTC, crystal. | Candidate names come from `Symbol/Standard/Standard.kicad_sym` and `Footprint/Standard.pretty`. A candidate is only used when its **pins exist on the footprint** and — for anything polarised or with named pins — when the **downloaded symbol's own pin names agree** (`1=A 2=K`, `1=+ 2=−`, `1=G 2=S 3=D`, …). Otherwise it falls back and says why. |
| **Actives use the downloaded files.** ICs, connectors, switches, modules. | No standard candidate is ever proposed for them; the row points at the downloaded symbol and footprint *by the name of the file on disk* (`Symbol/<stem>`, `Footprint/<stem>`), which must exist and carry the part's full number. |

`Standard.kicad_sym` and `Standard.pretty` are **read-only** for this skill
(`assert_writable` refuses them). Downloaded material goes where the worker agent
puts it: one symbol per file in `Symbol/Symbol/`, one footprint per file in
`Footprint/Footprint.pretty/`, STEP in `Step/`.

## Setup check (once per session)

```bash
python skills/kicad-db-llm/scripts/kicad_db.py check
python skills/kicad-db-llm/scripts/kicad_db.py selftest      # offline, 13 checks
python skills/kicad-db-llm/scripts/kicad_db.py catalog        # standard library + mapping table
```

`check` prints the library root, the database, the two sibling CLIs and the counts
of standard symbols/footprints and downloaded files. `selftest` builds a miniature
library in a scratch folder and asserts the reader, the writer, the mapping gates,
staging, verification and the `add` CLI path (dry run, insert, skip, `--report`) —
no network, no user data.

## `libs_root` is always project-relative

`kicad_db.json`, next to this `SKILL.md`, is the only config the CLI reads by default. Its
one path setting is a **relative** path:

```json
{ "libs_root": "kicad_lib", "language": "zh_CN" }
```

| Rule | Why |
|---|---|
| A relative `libs_root` (and `database`) resolves against the **project root** — the nearest ancestor of this skill folder that owns a `kicad_lib` folder — never against the current working directory. | `check` gives the same answer whether it is run from the project, from `C:\Windows`, or by a sub-agent with a different CWD. |
| An **absolute** `libs_root` in `kicad_db.json` or in a `--config` file is **refused at load time** (`ConfigProblem`, exit 2). Leave the key out to auto-detect. | It breaks as soon as the project moves or is cloned on another machine. The failure seen in practice is worse than a crash: the stale path still existed, so `apply` wrote rows into a *mirror* copy of the library while KiCad read the project's, and every schematic build still answered "not in the component database". |
| `--libs-root <path>` on the command line **may** be absolute. | A one-off, explicit act by a human or agent, not a portability promise committed to the repo. |

`selftest`'s `config paths` check enforces this: relative resolves off the project root,
absolute passes through when given programmatically or by flag, and every spelling of
absolute (`C:/…`, `C:\…`, `/posix`, `\\server\share`) is refused from a file.

## Workflow

1. **Design done, BOM known** — the designer agent's BOM with LCSC part numbers
   (`C…`). An MPN-only line is resolved by exact match on the storefront; a fuzzy
   match is never accepted.
2. **Download** with the `lcsc-libs` skill:
   ```bash
   python skills/lcsc-libs/scripts/lcsc_libs.py --out <project>/WIP fetch C25804 C8734
   ```
3. **Worker agent organises the files** into `kicad_lib/` (its naming:
   `<ProductType>_<FullProductNumber>`, which need not equal the store's MPN — the
   row follows the file). Verify it wrote what the row will point at:
   ```bash
   python skills/kicad-db-llm/scripts/kicad_db.py verify
   ```
4. **Plan — no writes** (this is where mismatches show up):
   ```bash
   python skills/kicad-db-llm/scripts/kicad_db.py plan bom.csv --bundle <project>/WIP --show-evidence
   ```
5. **Stage** anything the plan reports as blocked because the files are still in the
   bundle (dry run first; existing files are never replaced):
   ```bash
   python skills/kicad-db-llm/scripts/kicad_db.py stage C8734 --bundle <project>/WIP --dry-run
   python skills/kicad-db-llm/scripts/kicad_db.py stage C8734 --bundle <project>/WIP
   ```
6. **Apply** the BOM:
   ```bash
   python skills/kicad-db-llm/scripts/kicad_db.py apply bom.csv --report WIP/db-report.md
   ```
7. **Verify** the database against the tree, then register nothing: the
   `.kicad_dbl` is read-only for this skill.
   ```bash
   python skills/kicad-db-llm/scripts/kicad_db.py verify
   ```
8. **Repair** anything `verify` reports, before any schematic is built from the
   database (dry run first):
   ```bash
   python skills/kicad-db-llm/scripts/kicad_db.py repair --dry-run
   python skills/kicad-db-llm/scripts/kicad_db.py repair
   ```

## Double-check the row against the tree

A row is correct only when **both** reference columns name a file that exists **and**
that file carries the row's part number:

| Column | Must resolve to | Must carry |
|---|---|---|
| `KicadSymbolLibrary` | `Symbol/<stem>.kicad_sym` (or `Standard:…`) | the row's MPN |
| `KicadFootprintLibrary` | `Footprint/Footprint.pretty/<stem>.kicad_mod` (or `Standard:…`) | the row's MPN |

The stem is **not** always `<TYPE>_<MPN>`. The worker stages a file under the
datasheet's **full product number**, the storefront's MPN can be the abbreviated
ordering code, the type prefix can differ per library (`IC_TPP053010-S56R` symbol
beside `SW_TPP053010-S56R` footprint), and a footprint's stem may carry a package
suffix (`IC_LSF0102DCUR_VSSOP-8`). So:

- **`plan` / `add`** already do the check for a part they are about to write: when the
  tree holds this part's symbol or footprint under another name, the row follows the
  **file** and the `evidence:` line says so. The constructed name is used only when no
  file exists yet; if two files carry the part number the line carries a `WARNING:`
  naming both, and nothing is guessed.
- **`verify`** runs the check over *every* row, and reports both ways it can fail:

  ```
  row 45  GH1.25mm-3P-WT
      Symbol:CON_GH1.25-3P-WT: missing …/CON_GH1.25-3P-WT.kicad_sym; the tree has
      CON_GH1.25mm-3P-WT for this part — point the row at it (repair rewrites only this column)
  ```

  A reference that *resolves* but reaches a file for another part is reported as
  `resolves, but that name does not carry this row's part number` — KiCad would place
  the wrong part silently, which is worse than a missing one. When the tree also holds
  no file that carries the part number, that line is a **warning** instead of a problem:
  the name may be a shared family file that only a human can judge.
- **`repair`** fixes exactly those two columns to the file on disk. It never touches
  `Value`, price, parameters or any other column, and it never renames a file. A part
  with no file, or with more than one candidate file, is left alone and reported —
  the fix for those is a download/stage, or an explicit `--symbol`/`--footprint`.

Never rename a staged file backwards to match a stale row: the file name is the
worker's full part number, and other rows and footprints reference it.

## Commands

| Command | Writes? | Purpose |
|---|---|---|
| `check` | no | configuration, library tree, database, sibling CLIs |
| `catalog` | no | every standard symbol/footprint, and the class → candidate table |
| `plan <bom>` | no | decide every line; `--show-evidence` prints the reasoning |
| `apply <bom>` | **yes** | decide and write; `--dry-run` to preview, `--report FILE` to file the table |
| `add <part>` | **yes** | one part from the command line; `--dry-run` to preview, `--bundle DIR --auto-stage` to stage its files first, `--report FILE` to file the table |
| `stage <part> --bundle DIR` | **yes** | copy/rename bundle files into the tree; `--dry-run` |
| `verify` | no | check every row's symbol/footprint/model against the files |
| `repair` | **yes** | rewrite only the two reference columns to the files on disk; `--dry-run` |
| `show <mpn\|C…>` | no | print one row |
| `selftest` | no | offline checks in a scratch folder |

Common options: `--libs-root`, `--db`, `--config`, `--json`, `--lang en_US|zh_CN`,
`--detail-json FILE` (repeatable), `--offline`, `--mode auto|all|off`,
`--on-exist skip|update|fail`, `--auto-stage` (`add` and `apply` both accept every
write/report flag).

## Reading the report

```
#  lcsc      part             class     symbol      footprint                    action
1  C6808014  AHW1608FE100KTF  INDUCTOR  Standard:L  Footprint:L_AHW1608FE100KTF  INSERT
```

| Action | Meaning |
|---|---|
| `INSERT` | a new row will be written / was written |
| `SKIP` | the MPN is already in the database; nothing overwritten |
| `BLOCKED` | the mapping cannot be proven or the files are missing — the note names the file it wants |
| `ERROR` | the part could not be looked up (bad number, storefront down, CLI missing) |

Under the table, each line gets `evidence:` (why this symbol), `WARNING:`
(non-Active status, no datasheet, missing 3D model), `ASSUMED:` (only with
`--mode all` or a forced override) and `BLOCKED:` (what to do next). **Never hide a
`BLOCKED` line** — it is a part that would not appear in KiCad.

## BOM input

CSV or JSON; headers are matched case-insensitively:

```csv
ref,qty,lcsc,value
"R1,R2",4,C2906982,10k
"C1,C2",2,C52711259,100nF
U1,1,C8734,
L1,1,C6808014,10uH
```

| Column | Meaning |
|---|---|
| `lcsc` | LCSC part number (`C…`) — the authoritative identity |
| `mpn` | manufacturer part number; used when `lcsc` is absent (exact match only) |
| `value` | schematic value; defaults to the storefront's value, then the MPN |
| `symbol` / `footprint` | explicit `Library:Name` override — still validated |
| `name` | file/symbol stem for downloaded material (default `<TYPE>_<MPN>`) |
| `type` | product-type prefix (`IC`, `CON`, `D`, …) when classification is wrong |
| `keywords` | `Keywords` column (the storefront payload has none) |
| `ref`, `qty`, `notes` | reported only; not columns |

Honest gap: `lcsc-parts --json` does not publish storefront **keywords**, so the
`Keywords` column stays empty unless the BOM supplies them.

## Existing rows

Default `--on-exist skip`: an MPN already in the database is reported and left
**untouched**; a second run never duplicates it. `--on-exist update` rewrites every
column except the MPN and lists the changed fields; `--on-exist fail` refuses the
whole batch.

## What lands in a row

`ID` = `<store category>/<MPN>`, `ManufacturerProductNumber` = MPN (the key KiCad
and the GUI upsert use), `KicadSymbolLibrary`/`KicadFootprintLibrary` = `Lib:<file
stem>` (the name of the file on disk — see *Double-check the row against the tree*),
`UnitPrice` = `price@qty/…` (largest quantity first, the layout the existing
database uses), the 32 `ParamNN`/`ValueNN` pairs from the store, unused slots `-`.
Full column table: [`references/components-db.md`](references/components-db.md).

## Verify

```bash
python skills/kicad-db-llm/scripts/kicad_db.py verify
python skills/kicad-db-llm/scripts/kicad_db.py repair --dry-run
```

`verify` reports rows whose symbol or footprint does not resolve, whose symbol file
declares a different name than the row references, whose reference resolves to a file
for **another** part number, or whose footprint points at a missing STEP file. It also
lists duplicate MPNs. A reference that resolves but whose name cannot be tied to the
row's part number is a **warning** when the tree holds no alternative — a shared family
file may be deliberate. Every unresolved reference is followed by the file the tree
does have for that part number, which is what `repair` then writes. On the database
that shipped with this workspace it found 20 pre-existing broken references (renamed
symbols, MPNs with a `/` in them) — that is the kind of error the check exists for.

`repair` fixes exactly the two reference columns and nothing else. It never invents a
name: a part with no candidate file, or with several, is left as it is and reported.

## Limits

- **Not a parts tool.** Part numbers come from `lcsc-parts`; this skill never
  invents one, and `--offline` + `--detail-json` lets it run purely on data already
  fetched.
- **Cannot prove what the vendor did not write.** If a downloaded symbol names its
  pins by number only, a polarised standard symbol is refused (use `--mode all` with
  a human decision, or keep the downloaded symbol).
- **Symbol fit is checked, not simulated.** Pin/pad numbers and pin *roles* are
  compared; whether the body is pretty, or the land pattern good, is not judged.
- **`repair` matches names, it does not read schematics.** It trusts the row's MPN to
  say which part is wanted and the folder to say what that part's files are called; a
  row whose MPN itself is wrong cannot be fixed by it.
- **One nickname convention per tree.** Defaults are `Standard`, `Symbol`,
  `Footprint` for `Symbol/Standard/Standard.kicad_sym`, `Symbol/Symbol/`,
  `Footprint/Footprint.pretty/`. A tree that registers every `.kicad_sym` as its own
  library sets `"parts": {"nickname": "{name}"}` and rows read `IC_X:IC_X`.
- **`.kicad_dbl` is not written.** Registering the database, the nickname table and
  the ODBC driver stay a human step.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `no kicad_lib folder found` | leave `libs_root` out (auto-detected), set it to the relative folder (`"kicad_lib"`), or pass `--libs-root <path>` |
| `'libs_root' must be a project-relative path` | the config file holds an absolute path — replace it with `"kicad_lib"`; absolute belongs on the command line only |
| `the lcsc-parts skill is not at …` | `--detail-json parts.json`, or set `lcsc_parts` in the config |
| `BLOCKED … does not exist` | the files are still in the bundle: `stage <part> --bundle DIR`, then re-apply |
| `verify`: `the tree has <FULL_NAME> for this part` | the row names a shortened part number — `repair --dry-run`, read it, then `repair` |
| `verify`: `resolves, but that name does not carry this row's part number` | the row points at another part's file — `repair` rewrites it; if it reports several candidates, choose with `--symbol`/`--footprint` on `add` |
| `repair`: `no file in the folder carries <MPN>` | download and stage the part first; the row keeps its old reference meanwhile |
| `declares symbol 'X', not 'Y'` | the file and the symbol inside disagree; staging renames both, a hand-edited file needs its `(symbol "…")` fixed |
| `pins [1,2] do not match the footprint pads [1,2,3]` | wrong part variant or wrong override |
| `standard symbol … rejected: pin roles disagree` | the part's pinout differs from the standard symbol — keep the downloaded one |
| Storefront lookups fail with `UnicodeEncodeError` | the child needs `PYTHONIOENCODING=utf-8`; the skill sets it, a manual `lcsc.py` call needs it too |
| `verify` reports duplicates | merge them by hand; this skill only ever writes one row per MPN |

## Do / Don't

- **Do** run `plan` (or `--dry-run`) and read every `BLOCKED`/`WARNING` before `apply`.
- **Do** keep `Standard.kicad_sym` and `Standard.pretty` read-only — a standard
  symbol edit changes every design that uses it.
- **Do** read the `evidence:` lines when a part class looks wrong; the fix is a BOM
  `type`/`symbol`/`footprint` override, not an edit to the library.
- **Do** run `verify` after a batch and `repair` when it names a file; it catches
  pre-existing damage too.
- **Do** let the DB follow the staged files. If a row and a file disagree, the file
  name is the truth (it carries the full part number); `repair` is how the row catches
  up.
- **Don't** invent a symbol/footprint name, or shorten an existing one, to make a row
  insert — a row that KiCad cannot resolve is worse than a missing row, and a row that
  resolves to the wrong part is worse than both.
- **Don't** rename a staged file to match a stale row — the footprint's model path and
  other rows reference that name.
- **Don't** hand-edit the 80-column schema or the `.kicad_dbl`.
