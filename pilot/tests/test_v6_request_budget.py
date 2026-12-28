import asyncio
import unittest

from v6_app import RequestBudget


class ReadSlots(unittest.IsolatedAsyncioTestCase):
    async def test_no_leak_and_timeout_is_explicit(self):
        pause = asyncio.Event()
        entered = asyncio.Event()
        messages = []

        async def app(scope, receive, send):
            entered.set()
            await pause.wait()
            raise RuntimeError("downstream")

        async def send(msg):
            messages.append(msg)

        gate = RequestBudget(app, slots=1, timeout=.05)
        task = asyncio.create_task(gate({"type":"http"},None,send))
        await asyncio.wait_for(entered.wait(),2)
        await gate({"type":"http"},None,send)
        self.assertEqual(messages[0]["status"],503)
        pause.set()
        with self.assertRaises(RuntimeError):
            await task
        with self.assertRaises(RuntimeError):
            await gate({"type":"http"},None,send)

    async def test_lifespan_and_reads(self):
        active = peak = 0
        async def app(scope, receive, send):
            nonlocal peak, active
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(.005)
            active -= 1

        gate = RequestBudget(app, slots=3)
        await gate({"type":"lifespan"},None,None)
        await asyncio.gather(*(gate({"type":"http"},None,None) for _ in range(20)))
        self.assertEqual(peak,3)
