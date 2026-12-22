"""PC transport lifecycle tests. No TCP sockets, SSH sessions, uvicorn or PG services."""
import asyncio
from contextlib import contextmanager, nullcontext, redirect_stdout
from io import BytesIO, StringIO
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, call, patch

import v6_pc_direct as link
import v6_pc_start as development
import v6_pc_test as hosted


class Child:
    def __init__(self, pid, *, line=b"55220\n"):
        self.pid=pid
        self.code=None
        self.stdin=Mock()
        self.stdin.close.side_effect=self.close
        self.stdout=BytesIO(line)
        self.terminate=Mock(side_effect=self.close)
        self.kill=Mock(side_effect=AssertionError("unexpected kill"))
        self.wait=Mock(side_effect=self.done)

    def poll(self):
        return self.code

    def close(self):
        if self.code is None:
            self.code=0

    def done(self,timeout=None):
        if self.code is None:
            raise AssertionError("unexpected live wait")
        return self.code


class TransportSafety(unittest.TestCase):
    def test_finite_budget_and_only_transport_failure(self):
        budget=link.Reconnect()
        with patch.object(link.time,"monotonic",return_value=10) as clock:
            for delay in budget.delays:
                budget.connected()
                self.assertEqual(budget.delay(link.SSHExit(255)),delay)
            with self.assertRaises(link.SSHExit):
                budget.delay(link.SSHExit(255))
            budget.connected()
            clock.return_value+=61
            self.assertEqual(budget.delay(link.SSHExit(255)),1)
        for code in (0,1,-1,130,143,-15,0xC000013A):
            with self.assertRaises(link.SSHExit):
                budget.delay(link.SSHExit(code))
        with self.assertRaises(link.SSHExit):
            link.Reconnect(review=True).delay(link.SSHExit(255))

    def test_loopback_pid_and_port_identity_before_accepting_listener(self):
        def entry(pid=71,ip=0x0100007f,port=18766):
            return struct.pack('<6I',2,ip,socket.htons(port),0,0,pid)
        def owns(*rows):
            return link._owns_listener(struct.pack('<I',len(rows))+b''.join(rows),71,18766)
        self.assertTrue(owns(entry()))
        self.assertFalse(owns(entry(port=18765)))
        self.assertFalse(owns())
        for row in (entry(72),entry(ip=0)):
            with self.assertRaisesRegex(RuntimeError,'local_port_in_use'):
                owns(entry(),row)
        with self.assertRaisesRegex(RuntimeError,'invalid_tcp_table'):
            link._owns_listener(struct.pack('<I',2)+entry(),71,18766)

    def test_exclusive_loopback_socket(self):
        fake=MagicMock(AF_INET=2,SOCK_STREAM=1,SOL_SOCKET=0xffff,SO_EXCLUSIVEADDRUSE=-5)
        with patch.object(link,'socket',fake),patch.object(link,'os',SimpleNamespace(name='nt')):
            with link.local_socket(18765) as sock:
                sock.setsockopt.assert_called_once_with(0xffff,-5,1)
                sock.bind.assert_called_once_with(('127.0.0.1',18765))

    def test_slow_start_keeps_same_ssh_and_never_retries_on_failed_probe(self):
        child=Child(72)
        with patch.object(link,'local_socket',return_value=nullcontext()), \
             patch.object(link,'_forward_ready',side_effect=[TimeoutError()]+[False]*199+[True]), \
             patch.object(link.subprocess,'Popen',return_value=child) as spawn, \
             patch.object(link.time,'sleep') as sleep:
            with link.forward_link(['ssh','-T'],'test.invalid',18766,'127.0.0.1:43219') as actual:
                self.assertIs(actual,child)
                child.terminate.assert_not_called()
                self.assertEqual(sleep.call_count,200)
                self.assertEqual(spawn.call_args.args[0],['ssh','-T','-N','-L','127.0.0.1:18766:127.0.0.1:43219','test.invalid'])
                spawn.assert_called_once()
            child.terminate.assert_called_once()
            child.wait.assert_called_once()
        blocker=Child(80)
        with patch.object(link,'local_socket',side_effect=OSError("occupied")), \
             patch.object(link.subprocess,'Popen',return_value=blocker) as spawn,self.assertRaises(OSError):
            with link.forward_link([],'test.invalid',18766,'127.0.0.1:49999'):
                self.fail("conflicting port accepted")
        spawn.assert_not_called()

    def test_observation_timeout_is_not_death(self):
        child=Child(52)
        child.wait.side_effect=[subprocess.TimeoutExpired('ssh',.5)]*5+[255]
        self.assertEqual(hosted._wait_child(child),255)
        self.assertEqual(child.wait.call_count,6)
        child.terminate.assert_not_called()
        child.kill.assert_not_called()

    def test_direct_watched_link_checks_host_and_pins_a_fresh_forward(self):
        config=MagicMock()
        config.read_text.return_value='{"endpoint":"server.invalid","user":"demo"}'
        directory=MagicMock()
        directory.__truediv__.return_value=config
        local=MagicMock()
        local.getsockname.return_value=('127.0.0.1',42111)
        child=Child(17)
        with patch.object(link,'private_dir',return_value=directory), \
             patch.object(link,'_base',return_value=['pinned']), \
             patch.object(link,'local_socket',return_value=nullcontext(local)), \
             patch.object(link,'forward_link',return_value=nullcontext(child)) as forward, \
             patch.object(link.subprocess,'check_output',return_value=b'local 9 192.0.2.1 22') as remote:
            with link.tunnel(watch=True) as value:
                self.assertEqual(value,(42111,child))
            forward.assert_called_once_with(['pinned'],'demo@server.invalid',42111,'192.0.2.1:5432')
            self.assertIsNone(remote.call_args.kwargs['timeout'])
            remote.return_value=b'local 9 127.0.0.1 22'
            with self.assertRaisesRegex(RuntimeError,'database_endpoint_unknown'),link.tunnel(watch=True):
                self.fail()
            remote.side_effect=subprocess.CalledProcessError(255,'ssh')
            with self.assertRaises(link.SSHExit),link.tunnel(watch=True):
                self.fail()
            forward.assert_called_once()

    def test_validation_required_on_every_connection_and_environment_restored(self):
        import v6_store, v6_context
        db=MagicMock()
        db.execute.return_value.fetchone.return_value=(True,)
        child=Child(52)
        with patch.dict(os.environ,{"RUIYI_V6_DSN":"original"}), \
             patch.object(link,'tunnel',side_effect=lambda **opts:nullcontext((49070,child))), \
             patch.object(v6_store,'connect',side_effect=lambda:nullcontext(db)), \
             patch.object(v6_context,'current') as check:
            with link.direct(password='synthetic',watch=True) as actual:
                self.assertIs(actual,child)
                dsn=os.environ['RUIYI_V6_DSN']
                self.assertIn('host=127.0.0.1',dsn)
                self.assertIn('port=49070',dsn)
                self.assertIn('require_auth=scram-sha-256',dsn)
                self.assertIn("current_user='ruiyi_pc_app'",db.execute.call_args.args[0])
                self.assertIn("inet_server_port()=5432",db.execute.call_args.args[0])
                self.assertEqual(os.environ[link.ENV],link.DEPLOYMENT)
            self.assertEqual(os.environ['RUIYI_V6_DSN'],'original')
            db.execute.return_value.fetchone.return_value=(False,)
            with self.assertRaisesRegex(RuntimeError,'not_designated_database'),link.direct(password='synthetic',watch=True):
                self.fail()
            check.assert_called_once_with(db)
            self.assertEqual(os.environ['RUIYI_V6_DSN'],'original')


class Hosted(unittest.TestCase):
    def setUp(self):
        self.controls=[]
        self.forwards=[]
        self.timeline=[]
        self.secret=b'fake-credential-for-unit-test'
        self.fixture=MagicMock()
        self.fixture.__truediv__.return_value.read_text.return_value='{"endpoint":"example.invalid","user":"fixture"}'
        self.enterContext(patch('v6_pc_lifetime.bind_child_lifetime'))
        self.enterContext(patch.object(hosted,'private_dir',return_value=self.fixture))
        self.enterContext(patch.object(hosted,'_base',return_value=['pinned']))
        self.enterContext(patch.object(hosted,'windows_blob',return_value=self.secret))
        self.enterContext(patch.object(hosted,'local_socket',side_effect=lambda port:nullcontext()))
        self.enterContext(patch.object(hosted,'forward_link',side_effect=self.forward))
        self.spawn=self.enterContext(patch.object(hosted.subprocess,'Popen',side_effect=self.control))
        self.sleep=self.enterContext(patch.object(hosted.time,'sleep',side_effect=self.step))
        self.output=self.enterContext(redirect_stdout(StringIO()))
        self.events=[]

    def control(self,*args,**kwargs):
        child=Child(100+len(self.controls),line=f"{56000+len(self.controls)}\n".encode())
        self.controls.append(child)
        self.timeline.append(('control',child.pid))
        return child

    @contextmanager
    def forward(self,base,host,port,destination,*,control):
        self.assertIsNone(control.poll())
        self.assertEqual(destination,f'127.0.0.1:{56000+len(self.controls)-1}')
        f=Child(400+len(self.forwards))
        self.forwards.append(f)
        self.timeline.append(('start',f.pid))
        try:
            yield f
        finally:
            f.close()
            self.timeline.append(('end',f.pid))

    def step(self,delay):
        if delay!=.5:
            self.timeline.append(('delay',delay))
            return
        if not self.events:
            self.fail("unexpected additional session")
        target,code=self.events.pop(0)
        if target=='interrupt':
            raise KeyboardInterrupt
        (self.controls if target=='control' else self.forwards)[-1].code=code

    def test_forward_failure_only_keeps_control_pipe_and_credential_private(self):
        self.events=[('forward',255),('forward',0)]
        hosted.client()
        self.assertEqual(len(self.controls),1)
        self.assertEqual(self.timeline,[('control',100),('start',400),('end',400),('delay',1),('start',401),('end',401)])
        self.assertNotIn(self.secret.decode(),str(self.spawn.call_args))
        self.assertNotIn(self.secret.decode(),self.output.getvalue())
        self.controls[0].stdin.write.assert_called_once_with(self.secret+b'\n')
        self.controls[0].stdin.close.assert_called_once()
        self.assertTrue(self.controls[0].stdout.closed)

    def test_control_failure_closes_forward_then_builds_fresh_session(self):
        self.events=[('control',255),('control',0)]
        hosted.client()
        self.assertEqual(self.timeline,[('control',100),('start',400),('end',400),('delay',1),
                                        ('control',101),('start',401),('end',401)])
        self.assertTrue(all(c.stdout.closed for c in self.controls))

    def test_stop_and_review_are_terminal(self):
        self.events=[('control',255)]
        with self.assertRaises(link.SSHExit):
            hosted.client(review=True)
        self.assertIn("localhost:18767",self.output.getvalue())
        self.assertEqual(self.sleep.call_args_list,[call(.5)])
        self.events=[('forward',1)]
        with self.assertRaises(link.SSHExit):
            hosted.client()
        self.events=[('interrupt',None)]
        with self.assertRaises(KeyboardInterrupt):
            hosted.client()
        self.assertEqual(len(self.controls),3)
        self.assertTrue(all(c.stdout.closed for c in self.controls))

    def test_slow_control_line_does_not_trigger_a_duplicate(self):
        child=Child(12)
        event=MagicMock()
        event.wait.side_effect=[False]*200+[True]
        def run(*,target,daemon):
            return SimpleNamespace(start=target)
        with patch.object(hosted,'threading',SimpleNamespace(Event=lambda:event,Thread=run)):
            self.assertEqual(hosted._remote_port(child),55220)
        child.terminate.assert_not_called()
        self.assertEqual(event.wait.call_count,201)

    def test_wrong_handshake_rejected_and_streams_closed(self):
        child=Child(19,line=b'invalid\n')
        self.spawn.side_effect=None
        self.spawn.return_value=child
        with self.assertRaisesRegex(RuntimeError,'invalid_server_response'):
            hosted.client()
        child.stdin.close.assert_called_once()
        self.assertTrue(child.stdout.closed)
        self.assertEqual(self.forwards,[])


class Development(unittest.IsolatedAsyncioTestCase):
    async def test_tunnel_loss_revalidates_before_serving_after_cleanup(self):
        timeline=[]
        app=SimpleNamespace(state=SimpleNamespace())
        loop=asyncio.get_running_loop()
        child=Child(123)
        @contextmanager
        def open_link(*,watch):
            self.assertTrue(watch)
            child.code=None
            timeline.append("open")
            try:
                yield child
            finally:
                timeline.append("leave")
        def validate(prior):
            self.assertIs(prior,None if timeline.count('open')==1 else app)
            timeline.append("validate")
            return app
        class Server:
            should_exit=force_exit=False
            async def serve(self,*,sockets):
                assert asyncio.get_running_loop() is loop
                timeline.append("serve")
                self.transport_exit=255 if timeline.count("serve")==1 else 0
                child.code=self.transport_exit
        async def pause(delay):
            timeline.append(delay)
        with patch.object(development,'local_socket',side_effect=lambda p:nullcontext(object())), \
             patch.object(development,'direct',side_effect=open_link), \
             patch.object(development,'_application',side_effect=validate), \
             patch.object(development,'_listener',side_effect=lambda a,b:Server()), \
             patch.object(development.asyncio,'sleep',side_effect=pause),redirect_stdout(StringIO()):
            await development._run()
        self.assertEqual(timeline,['open','validate','serve','leave',1,'open','validate','serve','leave'])

    async def test_stopped_server_or_interruption_does_not_reopen(self):
        proc=Child(42)
        with patch.object(development,'local_socket',side_effect=lambda p:nullcontext(object())), \
             patch.object(development,'direct',side_effect=lambda **kwargs:nullcontext(proc)) as opened, \
             patch.object(development,'_application',return_value=object()), \
             patch.object(development,'_listener') as listen, \
             patch.object(development.asyncio,'sleep',new_callable=AsyncMock) as pause,redirect_stdout(StringIO()):
            listen.return_value=SimpleNamespace(should_exit=True,force_exit=False,transport_exit=255,serve=AsyncMock())
            await development._run()
            listen.return_value.serve.side_effect=KeyboardInterrupt
            with self.assertRaises(KeyboardInterrupt):
                await development._run()
            self.assertEqual(opened.call_count,2)
            pause.assert_not_awaited()

    async def test_on_tick_uses_terminal_handle_not_health_probe(self):
        class Server:
            def __init__(self,config):
                self.should_exit=False
                self.config=config
            async def on_tick(self,n):
                return self.should_exit
        fake=SimpleNamespace(Server=Server,Config=lambda a,**kw:kw)
        child=Child(93)
        with patch.dict(sys.modules,{'uvicorn':fake}):
            server=development._listener(object(),child)
        self.assertEqual(server.config['host'],'127.0.0.1')
        self.assertEqual(server.config['port'],18765)
        self.assertFalse(server.config['proxy_headers'])
        for n in range(10):
            self.assertFalse(await server.on_tick(n))
        child.code=255
        self.assertTrue(await server.on_tick(11))
        self.assertEqual(server.transport_exit,255)
        child.terminate.assert_not_called()

    async def test_signer_cleans_on_interrupt_and_restores_prior_environment(self):
        name='RUIYI_PILOT_AUTH_KEY_FILE'
        with patch.dict(sys.modules),patch.dict(os.environ,{name:'prior'}),tempfile.TemporaryDirectory() as home:
            sys.modules.pop('app',None)
            with patch.object(development,'private_dir',return_value=Path(home)):
                with self.assertRaises(KeyboardInterrupt),development._signer():
                    self.assertTrue(Path(os.environ[name]).is_file())
                    raise KeyboardInterrupt
            self.assertEqual(os.environ[name],'prior')
            self.assertEqual(list(Path(home).iterdir()),[])
