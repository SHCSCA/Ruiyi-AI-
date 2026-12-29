"""One OpenAPI connection per product run. Explicit, server-only transport."""
from contextlib import contextmanager, ExitStack
from contextvars import ContextVar
from pathlib import Path
import ipaddress
import json
import os
import re
import stat
import time

from lingxing_openapi_probe import (API_ORIGIN, PRODUCT_PERFORMANCE_PATH,
    PRODUCT_PERFORMANCE_RATE_LIMIT, RATE_LIMIT, GrantRejected, ProbeError, RateLimitError, TransientRequestError)
from v6_focus import CHILDREN
from v6_focus_openapi import manual_query, period_query, query
from v6_metrics import InvalidEvidence
from v6_release import require
from v6_transport import api_session

_MODE="RUIYI_FOCUS_OPENAPI"
_PROVIDER=ContextVar("focus_product_api",default=None)


def _relay():
    """Load the existing host pin and credentials only from systemd's private mount."""
    from v6_lingxing_read import systemd_file
    try:
        root=Path(os.environ["CREDENTIALS_DIRECTORY"])
        base=root.lstat()
        require(os.name=="posix" and root.is_absolute() and root.resolve()==root
                and stat.S_ISDIR(base.st_mode) and base.st_uid in (0,os.geteuid())
                and not base.st_mode & 0o022,"invalid_relay_config")
        fd=os.open(root/"lx-relay",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as f:
            require(systemd_file(os.fstat(fd),os.geteuid()),"invalid_relay_config")
            settings=json.load(f)
        require(isinstance(settings,dict) and set(settings)=={"host","port","user","password","known_hosts"}
                and all(isinstance(v,str) and v.strip() for v in settings.values())
                and settings["port"]=="22" and settings["known_hosts"].split()[0]==settings["host"]
                and settings["known_hosts"].split()[1]=="ssh-ed25519","invalid_relay_config")
        return settings
    except (OSError,ValueError,TypeError,IndexError,KeyError):
        raise InvalidEvidence("invalid_relay_config") from None


def connection_options():
    mode=os.environ.get(_MODE)
    require(mode in ("relay","direct"),"missing_explicit_connector")
    settings=_relay() if mode=="relay" else None
    host=settings["host"] if settings else os.environ["RUIYI_LX_EGRESS"]
    return dict(connector=mode,egress=str(ipaddress.IPv4Address(host)),relay=settings)


def connect(sid,permit=None):
    settings=connection_options()
    return api_session(settings["connector"],settings["egress"],sid,relay=settings["relay"],permit=permit)


class Primary:
    def __init__(self,stack):
        self.stack=stack
        self.client=self.sid=self.token=None
        self.transient=False
        self.single_attempt=False

    def read(self,sid,day,children,guard):
        require(children==sorted(CHILDREN),"invalid_focus_request")
        return self._read(sid,day,guard,manual=None)

    def read_manual(self,sid,day,guard,*,parent,child):
        return self._read(sid,day,guard,manual=dict(parent=parent,child=child))

    def read_period(self,sid,first,last,guard):
        return self._read(sid,first,guard,manual=None,last=last)

    def _read(self,sid,day,guard,*,manual,last=None):
        require(type(sid) is int and sid>0 and (self.sid is None or self.sid==sid),"invalid_focus_request")
        params=query(sid,day) if manual is None else manual_query(sid,day,**manual)
        if last is not None:
            require(manual is None,"invalid_focus_request")
            params=period_query(sid,day,last)
        guard()
        if self.transient:
            raise InvalidEvidence("primary_temporarily_unavailable")
        try:
            if self.client is None:
                self.sid=sid
                self.client=self.stack.enter_context(connect(sid,permit=guard))
                if self.single_attempt:
                    client=self.client
                    client.request=lambda send,*,success_code,declined,rate_limit_codes=(RATE_LIMIT,): \
                        client._request_once(send,success_code,declined,rate_limit_codes)
                guard()
                self.token=self.client.authenticate()
            api=self.client
            response=None
            def send():
                nonlocal response
                api.sleep(1.25)
                guard()
                response=api.transport.post(API_ORIGIN+PRODUCT_PERFORMANCE_PATH,
                    json=params,params=api.signed_query(self.token,params),
                    headers={"Authorization":"Bearer "+self.token})
                return response
            api.request(send,success_code=0,declined="商品表现读取未获确认",
                        rate_limit_codes=(RATE_LIMIT,PRODUCT_PERFORMANCE_RATE_LIMIT))
            require(response is not None and response.status_code==200,"invalid_focus_response")
            return params,response.content
        except (TransientRequestError,TimeoutError):
            self.transient=True
            raise InvalidEvidence("primary_temporarily_unavailable") from None
        except RateLimitError:
            raise InvalidEvidence("openapi_rate_limited") from None
        except GrantRejected:
            raise InvalidEvidence("openapi_grant_rejected") from None
        except ProbeError:
            raise InvalidEvidence("openapi_rejected") from None
        except InvalidEvidence as exc:
            if str(exc)!="relay_not_available":raise
            self.transient=True
            raise InvalidEvidence("primary_temporarily_unavailable") from None


def current_primary():
    return _PROVIDER.get()


@contextmanager
def session():
    """Old manual runs keep their explicit legacy transport; enabled hosts never silently downgrade."""
    mode=os.environ.get(_MODE)
    if mode is None:
        yield
        return
    require(mode in ("relay","direct"),"missing_explicit_connector")
    with ExitStack() as stack:
        pin=_PROVIDER.set(Primary(stack))
        try:
            yield
        finally:
            _PROVIDER.reset(pin)
