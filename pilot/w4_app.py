"""Mounted before the V6 routers under the same signed W3 session."""
import v6_campaigns
import w4_ads
import w4_keywords
import w4_products
import w4_thumbs


def mount(app):
    for module in (w4_products,w4_ads,w4_keywords,w4_thumbs):
        app.include_router(module.router)
    app.add_api_route("/_original/campaigns",v6_campaigns.campaigns,methods=["GET"],include_in_schema=False)
