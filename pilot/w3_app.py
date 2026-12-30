"""Install only on the independent PG pilot. No schema or account writes on boot."""
import w3_auth
import m1_api
import w3_evidence
import w3_monitor
import w3_reviews
import w3_settings
import w3_web
import w6_rbac


def mount(app):
    # The launchers set independent scope before assembly. Refuse startup without
    # the common authentication middleware, even for locally mounted routers.
    from pilot_auth import authentication
    if not any(m.kwargs.get("dispatch") is authentication for m in app.user_middleware):
        raise RuntimeError("missing W3 authentication gateway")
    app.state.w3_enabled = True
    for module in (w3_web,w3_auth,w3_reviews,w3_evidence,w3_monitor,w3_settings,w6_rbac,m1_api):
        app.include_router(module.router)
