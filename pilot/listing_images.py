"""Read pilot product thumbnails retained from the original LingXing Listing receipt."""
import json
from pathlib import Path
from urllib.parse import urlsplit

from reconcile_30d import Scope, ScopeError
from warehouse import LISTING_ENV


CATALOG_NAME = "listing-images.json"
AMAZON_IMAGE_HOSTS = {"m.media-amazon.com", "images-na.ssl-images-amazon.com"}


def amazon_thumbnail(value):
    if not isinstance(value, str) or not value or len(value) > 2048 or any(char.isspace() for char in value):
        return None
    try:
        url = urlsplit(value)
        if (url.scheme == "https" and url.netloc in AMAZON_IMAGE_HOSTS and url.path.startswith("/images/")
                and not url.query and not url.fragment):
            return value
    except ValueError:
        pass
    return None


def extract_listing_images(scope_document, capture):
    scope = Scope.from_json(scope_document)
    if (capture.get("store_id"), capture.get("sid"), capture.get("route")) != (
        scope.store, scope_document.get("lingxing_sid"), "/erp/sc/data/mws/listing"
    ):
        raise ScopeError("首图证据与试点店铺或 Listing 路由不一致")
    candidates = {}
    for page in capture["pages"]:
        for listing in page["data"]:
            asin = listing.get("asin")
            thumbnail = amazon_thumbnail(listing.get("small_image_url"))
            if asin in scope.parent_by_child and thumbnail is not None:
                candidates.setdefault(asin, set()).add(thumbnail)
    return {"store_id": scope.store, "images": {asin: next(iter(urls)) for asin, urls in candidates.items() if len(urls) == 1}}


def listing_images(env, store_id):
    listing = env.get(LISTING_ENV)
    if not listing:
        return {}
    try:
        with Path(listing).with_name(CATALOG_NAME).open("rb") as stream:
            raw = stream.read(128 * 1024 + 1)
        if len(raw) > 128 * 1024:
            return {}
        catalog = json.loads(raw)
        if not isinstance(catalog, dict) or catalog.get("store_id") != store_id or not isinstance(catalog.get("images"), dict):
            return {}
        return {asin: url for asin, candidate in catalog["images"].items() if (url := amazon_thumbnail(candidate)) is not None}
    except (OSError, ValueError):
        return {}
