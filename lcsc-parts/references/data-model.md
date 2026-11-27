# Data model — what the script returns and where it comes from

Reference for `scripts/lcsc.py search | detail | bom --json`. Agents can rely on
these keys; they are produced by one function (`product_payload`) for every
command, so a field never changes meaning between them.

## Part object

| Field | Type | Meaning | Notes |
|---|---|---|---|
| `lcsc` | string | LCSC part number, `C25804` | the identity you put in a BOM |
| `mpn` | string | manufacturer part number | may equal `lcsc` on cheap passives |
| `manufacturer` | string | brand as the store names it | `en_US`: `UNI-ROYAL`; `zh_CN`: `UNI-ROYAL(厚声)` |
| `description` | string | one-line description | best human summary |
| `package` | string | package / footprint name | `0603`, `LQFP-48(7x7)` |
| `category` | string | store category | first segment of the `ID` column |
| `status` | string | `Active`, `Obsolete`, `Pre-order`, `No stock` | only design in `Active`; `""` means the source has no lifecycle signal — run `detail` |
| `stock` | int or `null` | units in stock at lookup time | `null` (printed `-`) means *not reported by this source*, never zero; `zh_CN` search rows are `null` until `detail` reads the item page |
| `value` | string | value for schematic use | `10K` for a `10kΩ` resistor, else the MPN |
| `currency` | string | `¥` or `US$`, or `""` when the store has no prices | `""` on `zh_CN` (szlcsc publishes no anonymous prices) |
| `price_tiers` | array | `[{qty, price}]`, ascending | empty when `currency` is `""`; first entry's `qty` is the MOQ |
| `price_text` | string | the ladder as stored, `US$1.0968@1/…` | empty when the store has no prices |
| `datasheet` | string | PDF URL, or `""` | may be absent on obscure parts |
| `product_url` | string | storefront product page | `lcsc.com/product-detail/…` or `item.szlcsc.com/{id}.html` |
| `distributor` | string | `LCSC` or `LCSC International` | tells you which site answered |
| `parameters` | array | `[{name, value}]` | headline specs first, then store order |
| `parameters_reported` | int | how many the store reported | `detail` uses the full set |
| `detail` | string | `search`, `enriched`, `failed` | `enriched` means the detail source was read |

## Search result

| Field | Meaning |
|---|---|
| `query`, `lang`, `site` | what was asked, and where it was asked |
| `page`, `pages`, `total`, `page_size` | paging context (`total` is capped at 5000 on lcsc.com) |
| `category` | the category actually used |
| `categories` | `[{id, name, count}]` — pass `id` back as `--category` |
| `scene` | `en_US` classification: `FULL_MATCH`, `PARTIAL_MATCH`, `NO_RESULT`, `PART_NUMBER`, `REDIRECT_PRODUCT_DETAIL` |
| `note` | store hint, e.g. that the result set was capped |
| `parts` | array of part objects |

## BOM result

| Field | Meaning |
|---|---|
| `lang`, `currency` | storefront used; `currency` is `""` when the store has no prices |
| `lines[]` | `ref`, `qty`, `request`, `part` (or `null`), `unit_price`, `extended_price`, `warnings[]` |
| `total` | sum of extended prices for resolved lines; `-` when nothing is priced |
| `notes[]` | snapshot caveat, phrased for a priced or an unpriced storefront |

`part` is `null` when nothing relevant was found — never treat that as a zero-cost
line.

`unit_price`/`extended_price`/`total` are only meaningful when `currency` is set.
The human-readable table omits the `Unit`/`Ext.` columns and the total line
entirely for an unpriced storefront (`zh_CN`), rather than printing dashes.

The `min order N > needed M` warning depends on price tiers, so it appears only
where prices exist; unpriced lines report stock and status instead.

## Where the data comes from

All endpoints are anonymous public services; no login or key is involved.
szlcsc.com's own search API answers anonymous callers with its sign-in centre
(verified 2026-11-27), so `zh_CN` search reads the public EasyEDA parts catalog
instead — the same anonymous source LCSC3D's part browser uses — and only the
item page carries stock, stop-sale flags and the full Chinese parameter set.

| | `zh_CN` — szlcsc.com | `en_US` — lcsc.com |
|---|---|---|
| Search | `GET pro.lceda.cn/api/szlcsc/eda/product/list?wd=…` (one bounded page, no paging parameters) | `POST wmsc.lcsc.com/ftps/wm/search/v3/global` (classify) → `POST /ftps/wm/product/query/list` (keyword-scoped; `catalogIdList` is currently ignored) |
| Detail | `GET item.szlcsc.com/{numericId}.html` → `props.pageProps.webData` | `GET wmsc.lcsc.com/ftps/wm/product/detail?productCode=C…` |
| Identity for catalog-missing parts | `GET wmsc.lcsc.com/ftps/wm/product/detail?productCode=C…` — its `productId` equals the szlcsc item id | — |
| Datasheet | `pdf_property` group → `atta.szlcsc.com` (item page); the catalog row carries the stable `/datasheet/{model}/{id}.html` viewer link | `pdfUrl` |
| Prices | **not offered** — the output omits price fields rather than guessing | USD ladder on every row |

Request budget: `en_US` search = 2 requests/page, detail = 1; `zh_CN` search =
1 request (single page), detail = 2 (catalog row + item page, or the
international identity + item page for catalog-missing parts). A `zh_CN` BOM
reads the winner's item page once per keyword line. The client paces itself
(1 s default) and retries 429/5xx with backoff.

The full verified protocol, including the traps this script works around
(the two sign-in-wall encodings, the catalog's single page, the flipped
international list body, case-sensitive part codes, the 5000 cap, fuzzy
matches), is in the project's `KicadLibGui-LCSC/docs/PROTOCOL.md`.

## Self-contained client

`scripts/lcsc.py` imports everything from `scripts/lcsc_client/`, a vendored copy
of the KiCad LibGen LCSC storefront client (MIT, commit recorded in
`lcsc_client/README.md`). The skill needs no other project on disk — only Python
3.10+ and `requests` — so it behaves the same wherever the folder is copied.

Skill-level behaviour (candidate ranking, the confidence gate, the BOM format)
lives in `scripts/lcsc.py`; the storefront protocol lives in `lcsc_client/` and is
refreshed deliberately with `scripts/refresh_client.py` rather than edited by hand.
If the storefronts change, refresh the vendored copy and run `selftest` plus one
live search per language.
