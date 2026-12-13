"""Simulated camera driver: ``sim://<device>`` renders from the shared world.

``capture_image``/MT reads call ``read`` -> ``call`` -> HAL ``camera_capture``;
the HAL renders a PNG from ``SimWorld`` with no hardware or Qt.
"""
class Driver:
    def __init__(self, context):
        self.context = context
        self.handle = None
        self.defaults = {}

    def _close(self):
        if self.handle is None:
            return 0
        handle, self.handle = self.handle, None
        return self.context.call("close_handle", handle)

    def _options(self, data):
        if not isinstance(data, dict):
            return None, "Invalid Arguments Type: table"
        options = dict(self.defaults)
        options.update((key, value) for key, value in data.items() if value is not None)
        return options, None

    def _open(self, options):
        args = (options.get("path", options.get("device", 0)),
                int(options.get("width", 640)), int(options.get("height", 480)))
        open_on_build = options.get("open_on_build", 0)
        if open_on_build not in (0, 1, "0", "1"):
            return {"result": "ERR", "message": "open_on_build must be 0 or 1"}
        if open_on_build in (1, "1"):
            args += (True,)
        handle = self.context.call("camera_open", *args)
        if isinstance(handle, bool) or not isinstance(handle, int) or handle < 0:
            message = self.context.call("last_error")
            return {"result": "ERR", "message": message or "Failed to open camera"}
        self.handle = handle
        return None

    def build(self, data):
        self._close()
        options, message = self._options(data)
        if options is None:
            return {"result": "ERR", "message": message}
        failure = self._open(options)
        if failure is not None:
            return failure
        self.defaults = options
        return {"result": "OK"}

    def call(self, data):
        options, message = self._options(data)
        if options is None:
            return {"result": "ERR", "message": message}
        if self.handle is None:
            failure = self._open(options)
            if failure is not None:
                return failure
        # Only an explicit MT frame=1 call opts into sharing. read() and
        # ordinary captures retain the historical b64/base64 image receipt.
        operation = "camera_frame" if data.get("mode") == "call" and data.get("frame") == 1 else "camera_capture"
        result = self.context.call(operation, self.handle, options)
        if isinstance(result, dict) and result.get("result") in ("OK", "ERR"):
            return result
        message = self.context.call("last_error")
        return {"result": "ERR", "message": message or "Failed to capture image"}

    def read(self, data):
        return self.call(data)

    def destroy(self, data):
        self.defaults = {}
        self._close()
        return {"result": "OK"}