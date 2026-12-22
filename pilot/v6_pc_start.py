"""PC-only entry point for the designated test database, with no legacy fallback."""
from contextlib import contextmanager
import asyncio
import os
from pathlib import Path
import secrets
import sys
import tempfile

from v6_pc_direct import Reconnect, SSHExit, check_alive, direct, local_socket, private_dir


@contextmanager
def _signer():
    # A process-specific key keeps local sessions separate from server sessions.
    # The database credential is never a command-line argument or a script literal.
    name = 'RUIYI_PILOT_AUTH_KEY_FILE'
    old = os.environ.get(name)
    if 'app' in sys.modules:
        raise RuntimeError('backend_already_loaded')
    with tempfile.TemporaryDirectory(dir=private_dir()) as home:
        key = Path(home) / 'local-signing'
        with key.open('xb') as output:
            output.write(secrets.token_hex(32).encode('ascii'))
        os.environ[name] = str(key)
        try:
            yield
        finally:
            if old is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old


def _application(previous=None):
    import v6_focus
    v6_focus.require_private_roster()
    v6_focus.enable(independent=True)
    import v6_auth
    import v6_context
    from v6_store import connect
    v6_auth.check_schema()
    with connect() as db:
        scope = v6_context.current(db)
        if scope['stage'] != 'preview' or db.info.dbname != 'ruiyi':
            raise RuntimeError('invalid_test_database')
    if previous is None:
        from app import app as previous
    previous.state.pc_session_scope = 'development'
    return previous


@contextmanager
def workbench():
    """Keep the original single-session context manager for one-shot callers."""
    with _signer(), direct():
        yield _application()


def _listener(application, proc):
    import uvicorn

    class LocalServer(uvicorn.Server):
        transport_exit = None

        async def on_tick(self,counter):
            if await super().on_tick(counter):
                return True
            self.transport_exit=proc.poll()
            return self.transport_exit is not None

    return LocalServer(uvicorn.Config(application,host='127.0.0.1',port=18765,
                       proxy_headers=False,workers=1,access_log=False,log_level='warning'))


async def _run():
    # One event loop and signing key per launcher. Each replacement gets its
    # own private tunnel and must pass all deployment and account checks again.
    import v6_auth
    reconnect=Reconnect()
    application=None
    while True:
        try:
            with local_socket(18765) as listener, direct(watch=True) as proc:
                check_alive(proc)
                try:
                    application=_application(application)
                except v6_auth.Unavailable:
                    # A schema or authorization problem alone cannot cause a retry.
                    if proc.poll()==255:
                        raise SSHExit(255) from None
                    raise
                check_alive(proc)
                server=_listener(application,proc)
                reconnect.connected()
                print('Ruiyi PC  http://127.0.0.1:18765/workbench  |  PostgreSQL ruiyi', flush=True)
                await server.serve(sockets=[listener])
                if server.should_exit or server.force_exit or server.transport_exit in (None,0):
                    return
                raise SSHExit(server.transport_exit)
        except SSHExit as failure:
            if failure.code==0:
                return
            await asyncio.sleep(reconnect.delay(failure))


def main():
    os.environ['RUIYI_V6_PC_FAST']='1'
    from v6_pc_lifetime import bind_child_lifetime
    bind_child_lifetime()
    with _signer():
        asyncio.run(_run())


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print('PostgreSQL workspace unavailable.', type(exc).__name__, getattr(exc, 'sqlstate', None))
        raise SystemExit(1)
