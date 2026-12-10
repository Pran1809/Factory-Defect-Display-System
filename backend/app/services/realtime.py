"""Pushes 'refresh' signals to connected TV displays over WebSocket."""
import asyncio
import json
import logging

from fastapi import WebSocket

log = logging.getLogger("realtime")


class DisplayHub:
    def __init__(self):
        self.clients: set[WebSocket] = set()
        self.loop: asyncio.AbstractEventLoop | None = None

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self.clients.add(ws)
        log.info("display connected (%d online)", len(self.clients))

    def disconnect(self, ws: WebSocket):
        self.clients.discard(ws)
        log.info("display disconnected (%d online)", len(self.clients))

    async def broadcast(self, message: dict):
        data = json.dumps(message)
        for ws in list(self.clients):
            try:
                await ws.send_text(data)
            except Exception:
                self.disconnect(ws)

    def notify_changed(self, reason: str = "changed"):
        """Safe to call from sync request handlers running in the threadpool."""
        if self.loop and self.clients:
            asyncio.run_coroutine_threadsafe(self.broadcast({"type": "refresh", "reason": reason}), self.loop)


hub = DisplayHub()
