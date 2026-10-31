"""WebSocket connection management and dashboard broadcasts."""

from fastapi import WebSocket


class Hub:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()
        self.hospital_clients: dict[str, set[WebSocket]] = {}

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self.clients.discard(ws)
        for hospital_name, clients in list(self.hospital_clients.items()):
            clients.discard(ws)
            if not clients:
                self.hospital_clients.pop(hospital_name, None)

    async def connect_hospital(self, ws: WebSocket, hospital_name: str) -> None:
        await ws.accept()
        self.hospital_clients.setdefault(hospital_name, set()).add(ws)

    async def send_hospital(self, hospital_name: str, message: dict) -> None:
        clients = self.hospital_clients.get(hospital_name, set())
        dead = []
        for ws in list(clients):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            clients.discard(ws)
        if not clients:
            self.hospital_clients.pop(hospital_name, None)

    async def broadcast(self, message: dict) -> None:
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)


hub = Hub()
