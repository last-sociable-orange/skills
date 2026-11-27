"""The Chinese storefront: ``szlcsc.com`` — through its public parts catalog.

Since 2026-11 the storefront's search API (``POST so.szlcsc.com/query/product``)
answers anonymous callers with the JLC sign-in centre instead of JSON, and the
item pages stopped carrying a CNY price ladder, so this backend searches the
public EasyEDA parts catalog at ``pro.lceda.cn`` — anonymous, keyword-capable
and carrying the datasheet viewer URL whose numeric id opens the item page.
The full parameter set and a fresher datasheet still come from the
server-rendered item page on ``item.szlcsc.com``; stock and stop-sale flags
come with it, CNY prices no longer exist without a signed-in session.
See ``docs/PROTOCOL.md`` §2 for the verified request and response shapes.
"""

# Vendored from KiCad LibGen LCSC (KicadLibGui-LCSC 1.0.0) at commit 4afcfc9.
# Do not edit: refresh with scripts/refresh_client.py.
from __future__ import annotations

import json
import logging
import re
from html.parser import HTMLParser
from typing import Any

from .errors import DetailError, ParseError, SearchError
from .models import ProductInfo

from .base import Backend, SearchPage
from .parsers import apply_domestic_detail, eda_catalog_product, eda_categories, eda_row_category
from .text import part_number, product_id

logger = logging.getLogger(__name__)

#: The anonymous EasyEDA parts catalog: one GET per keyword, one bounded page.
CATALOG_URL = "https://pro.lceda.cn/api/szlcsc/eda/product/list"
CATALOG_ORIGIN = "https://pro.lceda.cn"
CATALOG_HEADERS = {
    "Origin": CATALOG_ORIGIN,
    "Referer": CATALOG_ORIGIN + "/",
}
#: The catalog answers one bounded page (96 rows for a broad keyword, verified
#: 2026-11-27) and silently ignores paging parameters, so paging stops here.
MAX_ROWS = 100
ITEM_URL = "https://item.szlcsc.com/{product_id}.html"
#: Anonymous international detail; its ``productId`` is the same numeric id the
#: szlcsc item page uses, so it resolves parts the catalog does not list.
INTL_DETAIL_URL = "https://wmsc.lcsc.com/ftps/wm/product/detail"
INTL_HOME = "https://www.lcsc.com"
INTL_DETAIL_HEADERS = {
    "Origin": INTL_HOME,
    "Referer": INTL_HOME + "/",
    "Accept-Language": "en-US,en;q=0.9",
}
MAX_KEYWORD = 160

#: What the caller should know about where these rows come from.
SEARCH_NOTE = (
    "Rows come from the public parts catalog; detail adds stock, status and the "
    "full Chinese parameter set from the item page."
)


class _NextDataParser(HTMLParser):
    """Collect the character data of ``<script id="__NEXT_DATA__">``."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.inside = False
        self.chunks: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("id") == "__NEXT_DATA__":
            self.inside = True

    def handle_data(self, data):
        if self.inside:
            self.chunks.append(data)

    def handle_endtag(self, tag):
        if tag == "script":
            self.inside = False


def item_webdata(html: bytes) -> dict[str, Any]:
    """Extract ``props.pageProps.webData`` from a server-rendered item page."""
    parser = _NextDataParser()
    try:
        parser.feed(html.decode("utf-8", errors="replace"))
    except Exception as exc:  # pragma: no cover - html.parser is very forgiving
        raise DetailError(details=str(exc)) from exc
    if not parser.chunks:
        raise DetailError("LCSC did not return the product page in the expected form.")
    try:
        payload = json.loads("".join(parser.chunks))
    except ValueError as exc:
        raise DetailError(details=f"invalid embedded JSON: {exc}") from exc
    webdata = ((payload.get("props") or {}).get("pageProps") or {}).get("webData")
    if not isinstance(webdata, dict):
        raise DetailError("LCSC returned a product page without product data.")
    return webdata


class DomesticBackend(Backend):
    language = "zh_CN"
    site = "szlcsc.com"
    currency = "¥"

    # -- search ----------------------------------------------------------

    def search(self, query: str, page: int = 1, *, category_id: str = "") -> SearchPage:
        keyword = (query or "").strip()[:MAX_KEYWORD]
        if not keyword and not category_id:
            raise SearchError("Enter a part number or keyword to search for.")
        page = max(1, int(page))
        logger.debug("szlcsc catalog search keyword=%r page=%s", keyword, page)
        payload = self.session.get_json(CATALOG_URL, params={"wd": keyword},
                                        headers=CATALOG_HEADERS)
        if payload.get("code") != 0 or payload.get("success") is False:
            message = str(payload.get("msg") or payload.get("message") or "").strip()
            raise SearchError(
                message or "The LCSC catalog failed. Retry in a moment.",
                details=f"code={payload.get('code')}",
            )
        rows = payload.get("result")
        if not isinstance(rows, list):
            raise ParseError("LCSC returned catalog data this program does not understand.")
        rows = rows[:MAX_ROWS]
        categories = eda_categories(rows)
        if category_id:
            rows = [row for row in rows if eda_row_category(row) == category_id]

        items: list[ProductInfo] = []
        seen: set[str] = set()
        for row in rows:
            product = eda_catalog_product(row)
            if product is None:
                continue
            key = product.base.distributor_product_number
            if key in seen:
                continue
            seen.add(key)
            items.append(product)
        total = len(items)
        if page > 1:
            # The catalog has no second page; say so instead of repeating rows.
            return SearchPage(items=[], total=total, page=page, page_size=total,
                              pages=1, categories=categories, category_id=category_id,
                              note="The catalog answers one page only; refine the "
                                   "keyword or pick a category to narrow it.")
        return SearchPage(
            items=items,
            total=total,
            page=page,
            page_size=total,
            pages=1,
            categories=categories,
            category_id=category_id,
            note=SEARCH_NOTE if items else "",
            exact=bool(part_number(keyword) and total == 1),
        )

    # -- detail ----------------------------------------------------------

    def supports_detail(self) -> bool:
        return True

    def detail(self, product: ProductInfo, *, fetch: bool = True) -> ProductInfo:
        """Enrich *product* with the item page's parameters and datasheet."""
        candidate = product.copy()
        if not fetch:
            return candidate
        identity = product_id(product.source_product_id)
        if not identity:
            identity = _identity_from_url(product.base.product_url)
        if not identity:
            identity = self._identity_from_international(
                product.base.distributor_product_number)
        if not identity:
            raise DetailError(
                "LCSC has no product page for this part.",
                details="no numeric product id",
            )
        try:
            body = self.session.get_bytes(ITEM_URL.format(product_id=identity),
                                          cache_ttl=self.cache_ttl)
        except SearchError as exc:
            raise DetailError(str(exc), details=exc.details) from exc
        webdata = item_webdata(body)
        enriched = apply_domestic_detail(candidate, webdata)
        logger.debug("szlcsc detail enriched %s", enriched.base.distributor_product_number)
        return enriched

    def _identity_from_international(self, part: str) -> str:
        """A numeric id for a part the catalog did not list.

        The international detail endpoint is anonymous and answers with the
        same numeric ``productId`` the szlcsc item page is served under; an
        empty result means the part is not resolvable anonymously.
        """
        part = part_number(part)
        if not part:
            return ""
        try:
            payload = self.session.get_json(INTL_DETAIL_URL,
                                            params={"productCode": part},
                                            headers=INTL_DETAIL_HEADERS)
        except SearchError as exc:
            logger.debug("international identity lookup failed for %s: %s", part, exc)
            return ""
        if payload.get("code") != 200:
            return ""
        row = payload.get("result")
        row = row if isinstance(row, dict) else {}
        if part_number(row.get("productCode")) != part:
            return ""
        return product_id(row.get("productId"))


def _identity_from_url(url: str) -> str:
    match = re.fullmatch(r"https://item\.szlcsc\.com/([0-9]{1,18})\.html", url or "")
    return match.group(1) if match else ""
