"""Find product: "have I got this one already?" Searches the product catalog by name, brand or barcode number and
shows each match by its main photo, so a product is recognized at a glance before it is photographed again."""

from __future__ import annotations

from taskdeck.core import Field, Pipeline, Result, Stage, StepError, step

from . import api

MAX_SHOWN = 12  # thumbnails fetched for the result; more matches are counted, not shown
THUMB_WIDTH = 400


def _label(p: dict) -> str:
    return " ".join(x for x in (p.get("brand"), p.get("name"), p.get("size")) if x) or "unnamed"


@step(Stage.EXECUTE, name="search the catalog")
def search(ctx):
    q = (ctx.get("query") or "").strip()
    ctx["products"] = api.call(ctx.settings, "GET", "/api/products", params={"q": q or None}).get("products") or []


@step(Stage.EXECUTE, name="get main photos")
def main_photos(ctx):
    """Each shown product's main photo, small. One that won't come is left out; the product is still listed."""
    ctx["thumbs"] = []
    for p in ctx["products"][:MAX_SHOWN]:
        ctx.check_cancelled()
        if not p.get("image_url"):
            continue
        try:
            ctx["thumbs"].append(api.SERVICE.fetch(ctx.settings, p["image_url"],
                                                   params={"w": THUMB_WIDTH, "t": p.get("image_turn") or 0}))
        except StepError:
            continue


@step(Stage.PRESENT)
def show_matches(ctx):
    q, found = (ctx.get("query") or "").strip(), ctx["products"]
    if not found:
        ctx.result = Result(title=f"No product matches “{q}”" if q else "The catalog is empty",
                            text="Not in the catalog yet: add it with Product photo.",
                            rows=[("Products page", api.page_url(ctx.settings, "/products"))])
        return
    rows = []
    for p in found[:MAX_SHOWN]:
        extra = [x for x in (p.get("upc") and f"UPC {p['upc']}", p.get("purchases") and f"bought {p['purchases']}×",
                             p.get("status") == "review" and "to check") if x]
        rows.append((f"#{p.get('id')} {_label(p)}", " · ".join([*extra, api.page_url(ctx.settings, p.get("url") or "")])))
    more = len(found) - MAX_SHOWN
    title = (f"{len(found)} product{'s' * (len(found) != 1)}" + (f" match “{q}”" if q else " in the catalog"))
    ctx.result = Result(title=title, rows=rows, images=ctx["thumbs"],
                        text=f"{more} more: narrow the search, or see the products page." if more > 0 else None)


class FindProduct(api.PhotoOcrJob):
    id = "photo_ocr_find_product"
    title = "Find product"
    description = "Is it in the catalog already? Search products by name, brand or barcode number and see their photos."
    icon = "IMAGE_SEARCH"
    tags = ("product", "catalog", "search", "find", "barcode", "upc", "gallery", "duplicate")
    fields = (Field.text("query", "Name, brand or barcode number",
                         help="Words that are in its name or brand (all of them), or the number under its barcode. "
                              "Empty: the whole catalog."),)
    run_label = "Find"

    def build_pipeline(self):
        return Pipeline([api.service_configured, search, main_photos, show_matches])


PLUGIN = FindProduct()
