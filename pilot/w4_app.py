"""Mounted before the V6 routers under the same signed W3 session."""
import os
from w5_cache import gateway
import w4_ads
import w4_keywords
import w4_products
import w4_thumbs
import w8_keywords
import w8_batch
import w10_refresh
import m3_terms_review


def mount(app):
    os.environ["RUIYI_W5_ACTIVE"]="1"
    for module in (w4_products,w4_ads,w4_keywords,w4_thumbs,w8_keywords,w8_batch,w10_refresh,m3_terms_review):
        for route in module.router.routes:
            endpoint=route.endpoint
            if "GET" in route.methods and module is not w4_thumbs:
                endpoint=gateway(endpoint)
                if module is m3_terms_review:
                    endpoint=m3_terms_review.admitted(endpoint)
            app.add_api_route(route.path,endpoint,methods=list(route.methods),include_in_schema=False)
