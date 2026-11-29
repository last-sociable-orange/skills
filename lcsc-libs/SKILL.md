---
name: lcsc-libs
description: "Download an LCSC/SZLCSC part's datasheet, KiCad symbol, KiCad footprint and STEP 3D model from its part number (C…), converted to native KiCad 10 files. Use when a task needs a KiCad library for a real part: 'get the KiCad symbol/footprint for C25804', 'add this part to KiCad', 'download the 3D model and datasheet for <LCSC part>', or after choosing parts for a board and needing library files. Standard library only — no KiCad installation, no requests, no external tools. Do NOT use it to search for parts (use lcsc-parts) or to design circuits."
allowed-tools: Bash(python:*), Bash(python3:*)
---

# LCSC libs — datasheet, symbol, footprint, STEP

One command turns an LCSC part number into usable KiCad 10 material. The data comes
from the part's EasyEDA record (the same library LCSC publishes), converted locally.

**Never invent a part number.** Every `C…` you pass must come from a real lookup —
the `lcsc-parts` skill or the user. This skill only converts what the storefront
actually published.

## What you get

| Artefact | File | Source |
|---|---|---|
| Symbol | `symbols/<part>_<mpn>.kicad_sym` | EasyEDA symbol document |
| Footprint | `footprints/<part>_<mpn>.pretty/<part>_<mpn>.kicad_mod` | EasyEDA package document |
| 3D model | `Step/<part>_<mpn>.step` | `modules.easyeda.com` (ISO-10303-21) |
| Datasheet | `datasheets/<mpn>.pdf` | LCSC product-detail JSON `pdfUrl` |
| Manifest | `manifest.json` | what was fetched, hashes, warnings |

Everything is **KiCad 10 native**: `(version 20251024)` for symbols, `(version 20260206)`
for footprints, read from the installed KiCad 10.0.8 libraries.

## Setup check (once per session)

```bash
python scripts/lcsc_libs.py check       # interpreter, cache dir, fixtures
python scripts/lcsc_libs.py selftest    # offline: 32 geometry/writer checks, no network
```

`selftest` is the fast sanity gate: it asserts R0603 pad geometry (0.8065 × 0.8640 mm
at ±0.7534 mm) and LQFP-48 pitch (0.5 mm) straight from the recorded fixtures, that the
LED/inductor drawing ops reach the output, so a broken conversion is caught without
touching the network.

## Fetch a part

```bash
python scripts/lcsc_libs.py fetch C25804 --out <project>/WIP          # everything
python scripts/lcsc_libs.py fetch C8734 --parts symbol,footprint      # subset
python scripts/lcsc_libs.py fetch C25804 C8734 C2040 --out <project>/WIP --json
```

`--out` is required in practice: nothing is written outside it. Typical choice is a
scratch folder such as `<project>/WIP`.

| Option | Meaning |
|---|---|
| `--parts symbol,footprint,model,datasheet` | subset of artefacts (default: all) |
| `--json` | machine-readable report instead of the table |
| `--offline` | rebuild from the cache; no network requests |
| `--model-prefix` | path written into the footprint's `(model …)` block |
| `--cache-dir`, `--cache-ttl` | response cache (default TTL 7 days, `0` disables) |
| `--interval` | seconds between requests (default 0.35; see *Batches* below) |

**Batches.** There is no interval that makes a large batch safe: `easyeda.com` answers
HTTP 403 once enough requests have piled up in a short window, and the penalty outlives
the batch (a 20-part burst at 0.35 s tripped it, and an immediate retry at 4 s was
refused in full). What works: batch 20–30 parts, `--interval 3.5`, and on a run of 403s
pause ~2 minutes and retry the failed subset. Every payload is cached, including the
product record, so a part that was fetched once is never requested again — that is what
makes the retry cheap.

The default model prefix is `${KIPRJMOD}/../kicad_lib/Step`, and the STEP file is
written to the output folder's own `Step/` directory. The manifest records both where
the STEP landed and the path the footprint references — copy the file into
`<project>/../kicad_lib/Step/` (or pass `--model-prefix`) if you want KiCad to resolve
it exactly as written.

## Using the result in KiCad

1. **Symbol library**: *Preferences → Manage Symbol Libraries → Add*, pick the
   `.kicad_sym`. The symbol appears under that library's nickname.
2. **Footprint library**: *Preferences → Manage Footprint Libraries → Add*, pick the
   `.pretty` folder.
3. **3D model**: already referenced by the footprint; keep the STEP where
   `--model-prefix` says.
4. The symbol carries `LCSC`, `Manufacturer` and `Datasheet` fields, so a schematic is
   traceable back to the storefront part number.

## Read the warnings — they are the honest part of the output

A fetch can succeed partially. These warnings have specific meanings:

| Warning | Meaning |
|---|---|
| `no symbol published for this part` | EasyEDA has no symbol for this part (seen on 7 of 18 sampled parts). Footprint and STEP may still exist. |
| `no 3D model published for this part` | No STEP; the footprint is written without a `(model …)` block |
| `datasheet: no datasheet link published` | The storefront lists no PDF |
| `skipped unsupported symbol op '…'` | A symbol drawing op outside the mapped set was dropped — report it rather than pretending the symbol is complete |
| `PT record has no usable path` | A path record carried no drawable coordinates |
| `skipped unsupported footprint op '…'` | An op outside the mapped set was dropped — report it rather than pretending the footprint is complete |
| `an ellipse was approximated by a circle` | Kirsch/oval drawing detail lost |
| `the footprint has no silkscreen drawing` | Source has no silk; not an error |
| `pad … has an implausible … margin …, dropped` | The record carried a margin beyond ±2 mm — garbage like C25804's −100 mm "paste margin", not a real expansion |
| `pad … slot … is shorter than its … drill, emitted round` | The slot record contradicts itself; the hole stays manufacturable |
| `pad … copper does not contain its centre, anchored at the nearest interior point` | A custom (polygon) pad whose vendor centre sits outside its own copper |
| `pad … copper rotation does not align with its slot` | Copper and hole disagree in the record; the slot wins (LCSC3D's rule) |
| `… polygon contour is invalid, emitted as recorded` | Self-intersecting or degenerate contour; check the part visually |

**Do not silently paper over a warning.** If a user needs a symbol and the part has
none, say so and offer the alternatives (another C-number for the same MPN often has
one).

## Verified vs assumed — tell the user which is which

Verified by measurement (safe to state):

- **KiCad 10.0.8 itself accepts every generated file**: `kicad-cli sym upgrade` /
  `fp upgrade` parse them (reporting "not updated", i.e. already current format) and
  `sym export svg` / `fp export svg` render them, for all eight fixture libraries;
- **pins are attached**: every pin's far end lands on the body edge (0.000 mm) for all
  five package fixtures, pins sit on the 1.27 mm grid, none are stacked, and an LQFP-48
  splits 24 left / 24 right;
- **every drawing op in a symbol is drawn**: `PL`, `PG`, `PT` and `A` all reach the
  output — the six `PT` triangles of C965839 (dual LED) and the four `A` arcs of C163691
  (inductor) land where the source puts them, and across the 18 recorded parts no
  drawing record is dropped. Paths are split into contours, `Z` and filled shapes are
  closed, and curves are flattened rather than reduced to their end points;
- **the conversion logic follows LCSC3D**, audited rule by rule in
  [`references/lcsc3d-parity.md`](references/lcsc3d-parity.md): pin dot as connection
  point, angle from connection towards the body (KiCad's `Device:D`: left 0, right 180),
  stroke width/style from the record, ellipse tessellation, pin labels clamped to
  1.27 mm with hidden labels sized 0, path/polygon closure, and EasyEDA's layer
  numbering (5/6 paste, 7/8 mask, 99 → `Dwgs.User`);
- **symbols are centred on the origin** in both axes — *an improvement over LCSC3D*,
  which keeps EasyEDA's head origin and can leave a part off-centre. The centring shift
  is snapped to 1.27 mm so pins stay on grid; all five fixtures measure (±0.000,
  ±0.000) mm;
- unit factor 0.254 mm per canvas unit, confirmed against KiCad's own R0603 pads;
- pad sizes/positions/rotation and 0.5 mm LQFP-48 pitch;
- **footprints keep EasyEDA's Y-down orientation** — `to_mm` only removes the origin,
  never negates Y (KiCad footprints are Y-down like EasyEDA; negating Y mirrors the
  package and swaps pin numbers onto the wrong pads, e.g. C2827693);
- **footprint drawing ops are converted**: `RECT` → outline/`fp_poly`, `ARC` → outline
  (pin-1 marker), `CIRCLE` → `fp_circle` (canvas units), `TEXT` → `fp_text user`, and a
  plated hole's radius is doubled into KiCad's `(drill …)` diameter;
- **pads follow LCSC3D** (`eda_geometry` ported rule for rule): a slotted hole becomes
  `(drill oval …)` at the slot angle, paste/solder-mask margins (fields 17/18) are
  written when sane, a `POLYGON` contour that is really a rectangle or capsule becomes
  that native pad (an octagon becomes custom copper — KiCad 10 rejects the native
  octagon token), and truly custom copper keeps its outline with an anchor circle
  wholly inside it; `HOLE` records become unplated mounting pads, `VIA` records
  unnumbered plated pads, and a multilayer (layer 11) plated pad is a normal
  through-hole, not a warning;
- **the 3D model is placed from its record**: `c_origin` — rewritten from the model's
  own SVG outline when the two disagree, exactly LCSC3D's rule — plus `c_rotation`
  and `z` reach the `(offset …)`/`(rotate …)` block. KiCad's 3D frame is Y-up while
  the footprint grows Y down, so the offset flips Y and every angle is written
  negated; both conventions were measured against `kicad-cli pcb export step`
  (probe boards in `.tmp/3dframe/`) and match LCSC3D's exporter. C25804's model,
  authored lying along Y, lands rotated `(0 0 -90)` on its X-oriented pads;
- STEP files really are `ISO-10303-21`, PDFs really are `%PDF`;
- footprints use `(fill yes|no)` only — the form KiCad's own 50k-footprint library uses.

Assumed (worth a visual check in KiCad, and say so if asked):

- EasyEDA layer ids **99/100/101** are mapped to `F.Fab` — they carry manufacturing and
  assembly drawing, and this keeps them off the silkscreen. KiCad loads and plots them
  happily; whether the *content* belongs on Fab is a judgement call;
- **CIRCLE** radius/width are canvas units like every other measure (× 0.254 mm), and
  layer-101 marks are filled when the stroke is at least the diameter;
- the 3D model's own raw origin is assumed aligned. LCSC3D corrects it by scanning the
  model's companion OBJ (a second download this skill does not make); a model whose
  raw STEP origin is misaligned still sits wrong, and that is the first thing to
  check visually. Slotted pads whose copper rotates against their hole are emitted at
  the slot angle with a warning, where LCSC3D folds the difference into the outline;
- EasyEDA pin electrical code **1** is mapped to `input` (matching LCSC3D); code `4`
  maps to `power_in` (the token KiCad accepts).

Multi-unit symbols: LCSC's EasyEDA data is **flat**. Zero `subparts` in 18 sampled
multi-section parts (LM324, TL074, LM358, 74HC00, MMDT3904, LM339), so a quad op-amp
arrives as one 14-pin symbol, exactly as published. The converter would handle
`subparts` if a part carried them, but it does not invent A/B/C/D units.

## Limits

- Standard library only; needs **Python 3.10+** (no `requests`, no KiCad).
- One part per `.kicad_sym` (by design, so parts can be added/removed independently).
- `easyeda.com` throttles: repeated product calls return an HTML 403. The client paces
  requests and caches every payload — product record included — so a part already fetched
  is never requested twice; a throttled HTML page is never cached, so a retry stays a
  real retry. There is no magic interval for a large batch: see *Batches* above.
- The cache needs a writable directory. When `--cache-dir` (or `%LOCALAPPDATA%`, the
  default) cannot be written — the usual case inside a sandbox — entries go to
  `./.lcsc-libs-cache` and one line on stderr says so. Pass `--cache-dir` to choose
  where they land.
- Large STEP files (up to ~10 MB) are streamed to disk with a size cap.
- To re-verify a generated library against KiCad itself (recommended after changing the
  converter), run from a normal shell — `kicad-cli` cannot open its registry key when
  started from a Python subprocess:

```bash
mkdir -p /tmp/out
kicad-cli sym upgrade --output /tmp/out symbols/C8734_STM32F103C8T6.kicad_sym
kicad-cli fp  upgrade --output /tmp/out footprints/C8734_STM32F103C8T6.pretty
```

"… was not updated" with exit 0 means KiCad accepted the file and found it already
current.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `easyeda.com has no component record for C…` | part number wrong, or the part has no EDA data at all |
| `easyeda.com answered HTTP 403` / `returned something other than JSON` | throttled: that is a cooldown, not a per-request gap. Pause ~2 minutes, retry the part; everything already fetched comes from the cache and costs nothing |
| `not in the cache; --offline makes no network requests` | expected under `--offline` for a part never fetched: run it once *without* `--offline`, then offline rebuilds work |
| `no symbol published for this part` | try another C-number for the same MPN |
| Symbol is missing lines | the fetch warnings name any dropped op (`skipped unsupported symbol op …`); `PL`/`PG`/`PT`/`A` are all converted, so a skip there is a converter gap worth reporting |
| Footprint pads look offset | check `selftest` still passes; if it does, report the part number — that is data, not conversion |
| `(model …)` path does not resolve in KiCad | copy the STEP to `<project>/../kicad_lib/Step/` or re-run with `--model-prefix` |
| 3D model sits wrong in the viewer | its raw STEP origin is misaligned (see *Assumed*); correct the `(offset …)` values by hand and report the part |
| Cache seems stale | `python scripts/lcsc_libs.py clear-cache --yes` |
| `… is not writable; caching responses in …` on stderr | the configured cache directory refused a write and the cache moved to `./.lcsc-libs-cache`; harmless, or pass `--cache-dir` to pick the location |

## Do / Don't

- **Do** run `selftest` first; it proves the converters still match known geometry.
- **Do** report every warning and which artefacts are missing.
- **Do** keep the manifest with the files — it records sources and hashes.
- **Do** say "assumed" when repeating the layer/subpart caveats above.
- **Don't** claim a library is KiCad-verified unless `kicad-cli` or KiCad itself accepted it.
- **Don't** invent part numbers, pin numbers, pad dimensions or datasheet links.
- **Don't** edit the generated `.kicad_sym`/`.kicad_mod` to "fix" geometry — report it.
