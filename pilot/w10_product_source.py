"""Only the approved same-day, 28-ASIN Lingxing product request. No transport retries."""
import os

from lingxing_openapi_probe import (API_ORIGIN, PRODUCT_PERFORMANCE_PATH, PRODUCT_PERFORMANCE_RATE_LIMIT,
                                     RATE_LIMIT, GrantRejected, ProbeError, RateLimitError, TransientRequestError)
from v6_focus_openapi import query
from v6_metrics import InvalidEvidence
import v6_primary
from v6_release import require


def read(scope,day,guard):
    """Guard before the relay, again at the business write-to-wire boundary, and after receipt."""
    require(os.environ.get("RUIYI_FOCUS_OPENAPI")=="relay","missing_explicit_connector")
    params=query(scope[1],day)
    sent=False

    def permit():
        nonlocal sent
        require(not sent,"duplicate_intraday_call")
        guard()
        sent=True

    guard()
    try:
        with v6_primary.connect(scope[1],permit=permit) as api:
            # This instance and token are private to the current connection. A throttled token
            # exchange consumes the attempt just like a throttled report. No provider fallback.
            api.request=lambda send,*,success_code,declined,rate_limit_codes=(RATE_LIMIT,): api._request_once(
                send,success_code,declined,rate_limit_codes)
            token=api.authenticate()
            response=None

            def send():
                nonlocal response
                api.sleep(1.25)
                response=api.transport.post(API_ORIGIN+PRODUCT_PERFORMANCE_PATH,
                    json=params,params=api.signed_query(token,params),
                    headers={"Authorization":"Bearer "+token},follow_redirects=False)
                return response

            api._request_once(send,0,"intraday_read_declined",(RATE_LIMIT,PRODUCT_PERFORMANCE_RATE_LIMIT))
            require(sent and response is not None and response.status_code==200,"invalid_focus_response")
            return response.content,guard()
    except RateLimitError:
        raise InvalidEvidence("openapi_rate_limited") from None
    except GrantRejected:
        raise InvalidEvidence("openapi_grant_rejected") from None
    except (TimeoutError,TransientRequestError):
        raise InvalidEvidence("primary_temporarily_unavailable") from None
    except ProbeError:
        raise InvalidEvidence("openapi_rejected") from None
