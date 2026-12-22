"""Two-way talk. Protect sends the voice as AAC frames in UDP packets. This makes 16 kHz sound of it, for the speaker of the camera."""
import asyncio, base64, logging
from asyncio.subprocess import DEVNULL, PIPE

log = logging.getLogger("talk")
PART = 1280                                                   # bytes: 40 ms at 16 kHz mono, 16 bit
IDLE = 2                                                      # seconds with no packet: the user stopped


class Talk(asyncio.DatagramProtocol):
    def __init__(self, cam):
        self.cam, self.queue, self.task, self.transport = cam, asyncio.Queue(300), None, None

    async def start(self):
        self.transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(lambda: self, local_addr=("127.0.0.1", 0))
        return self.transport.get_extra_info("sockname")[1]

    def datagram_received(self, data, addr):
        if self.cam.can_talk and data[:1] == b"\xff" and not self.queue.full():
            self.queue.put_nowait(data)
            if not self.task or self.task.done():
                self.task = asyncio.create_task(self._run())

    async def _run(self):
        log.info("%s: talk from Protect", self.cam.c["name"])
        self.cam.wake(30)
        p = await asyncio.create_subprocess_exec("ffmpeg", "-v", "error", "-fflags", "nobuffer", "-flags", "low_delay", "-probesize", "32", "-analyzeduration", "0",
                                                 "-f", "aac", "-i", "pipe:0", "-ar", "16000", "-ac", "1", "-f", "s16le", "-flush_packets", "1", "pipe:1",
                                                 stdin=PIPE, stdout=PIPE, stderr=DEVNULL)

        async def out():
            while True:
                try:
                    part = await p.stdout.readexactly(PART)
                except asyncio.IncompleteReadError as e:
                    part = e.partial + bytes(PART - len(e.partial)) if e.partial else b""
                if not part:
                    return
                self.cam.speak(base64.b64encode(part).decode())
        reader = asyncio.create_task(out())
        try:
            while True:
                try:
                    data = await asyncio.wait_for(self.queue.get(), IDLE)
                except asyncio.TimeoutError:
                    break
                p.stdin.write(data)
                await p.stdin.drain()
                self.cam.wake(30)
            p.stdin.close()
            await asyncio.wait_for(reader, 5)
        except (OSError, asyncio.TimeoutError):
            log.warning("%s: the talk sound stopped", self.cam.c["name"])
        finally:
            reader.cancel()
            if p.returncode is None:
                p.kill()
            await p.wait()
            self.cam.speak("")

    def close(self):
        if self.task:
            self.task.cancel()
        if self.transport:
            self.transport.close()
