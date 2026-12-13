"""Mybot UDP driver. SQL declares a local endpoint and a default send peer.

MT actions: open=1, close=1, send_hex="...", recv_hex=1. At most one
operation per call; timeout (ms) and max_bytes can also be set for that call.
read/sample reports metadata only. Port 0 on bind lets the OS select a port.
"""
from pymybot.hal import HALManager


def _error(message):
    return {"result": "ERR", "message": message}


class Driver:
    def __init__(self, context):
        self.context = context
        self.handle = None
        self.local = None
        self.peer = None
        self.endpoint = None

    def _close(self):
        if self.handle is None:
            return 0
        result = self.context.call("close_handle", self.handle)
        self.handle = self.endpoint = None
        return result

    def build(self, data):
        try:
            local, bind_port = HALManager._udp_address(data.get("bind_host", "127.0.0.1"),
                                                       data.get("bind_port", 0), local=True)
            peer_host = data.get("peer_host")
            peer_port = HALManager._integer(data.get("peer_port", 0), 0, 65535)
            peer = None
            if peer_host not in (None, "") or peer_port != 0:
                address, port = HALManager._udp_address(peer_host, peer_port)
                if address.version != local.version:
                    raise ValueError("UDP local and remote address families must match")
                peer = str(address), port
        except (TypeError, ValueError) as exc:
            return _error(str(exc))
        if self._close() != 0:
            return _error(self.context.call("last_error") or "Failed to close UDP endpoint")
        self.local = str(local), bind_port
        self.peer = peer
        return self.read(data)

    def read(self, data):
        self.context.check()
        return {"result": "OK", "opened": self.handle is not None,
                "local_host": self.endpoint[0] if self.endpoint else None,
                "local_port": self.endpoint[1] if self.endpoint else None}

    def call(self, data):
        try:
            timeout = HALManager._integer(data.get("timeout", 1000), 1, HALManager.UDP_MAX_MS)
            limit = HALManager._integer(data.get("max_bytes", 1200), 0, HALManager.UDP_MAX_BYTES)
            operations = []
            for key in ("open", "close", "recv_hex"):
                if key in data:
                    value = data[key]
                    if type(value) not in (int, float) or value not in (0, 1):
                        raise ValueError(f"{key} must be a numeric flag (0 or 1)")
                    if value == 1:
                        operations.append(key)
            payload = None
            if "send_hex" in data:
                value = data["send_hex"]
                if not isinstance(value, str) or len(value) > 3 * HALManager.UDP_MAX_BYTES:
                    raise ValueError("send_hex requires bounded hexadecimal text")
                payload = bytes.fromhex(value)
                if len(payload) > HALManager.UDP_MAX_BYTES:
                    raise ValueError("UDP payload exceeds send limit")
                operations.append("send_hex")
            if len(operations) > 1:
                raise ValueError("At most one UDP operation is allowed per call")
        except (TypeError, ValueError) as exc:
            return _error(str(exc))
        if not operations:
            return self.read(data)
        if self.local is None:
            return _error("UDP endpoint not configured (build first)")
        match operations[0]:
            case "open":
                if self.handle is None:
                    handle = self.context.call("udp_open", *self.local)
                    if handle < 0:
                        return _error(self.context.call("last_error") or "Failed to bind UDP endpoint")
                    self.handle = handle
                    endpoint = self.context.call("udp_endpoint", handle)
                    if endpoint["result"] != "OK":
                        self._close()
                        return endpoint
                    self.endpoint = endpoint["host"], endpoint["port"]
                return self.read(data)
            case "close":
                if self._close() != 0:
                    return _error(self.context.call("last_error") or "Failed to close UDP endpoint")
                return self.read(data)
            case "send_hex":
                if self.handle is None or self.peer is None:
                    return _error("UDP endpoint must be open with a configured peer")
                return self.context.call("udp_sendto", self.handle, *self.peer, payload, timeout)
            case "recv_hex":
                if self.handle is None:
                    return _error("UDP endpoint is not open")
                result = self.context.call("udp_recvfrom", self.handle, limit, timeout)
                if result.get("result") == "OK":
                    result["recv_hex"] = bytes(result.pop("data")).hex(" ").upper()
                return result
            case _:
                return _error("Unsupported UDP operation")

    def destroy(self, data):
        if self._close() != 0:
            return _error(self.context.call("last_error") or "Failed to close UDP endpoint")
        return {"result": "OK"}
