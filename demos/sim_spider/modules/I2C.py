"""Smallest I2C bus driver for the sim spider demo.

A bus row opens once and exposes its HAL handle to consumer tables through the
``$i2c-sim`` reference. ``call`` returns ``{"I2C": fd}``; the metadata collector
merges that key into the Servo row, so the servo driver never opens the bus.
"""
class Driver:
    def __init__(self, context):
        self.context = context
        self.fd = None

    def build(self, data):
        path = data.get("path")
        if not isinstance(path, str) or not path:
            return {"result": "ERR", "message": "I2C row needs a path"}
        handle = self.context.call("i2c_open", path)
        if not isinstance(handle, int) or handle < 0:
            return {"result": "ERR", "message": f"i2c_open failed for {path}"}
        self.fd = handle
        return {"result": "OK"}

    def call(self, data):
        if self.fd is None:
            return {"result": "ERR", "message": "I2C bus is not open"}
        return {"result": "OK", "I2C": self.fd}

    def destroy(self, data):
        if self.fd is not None:
            try:
                self.context.call("close_handle", self.fd)
            finally:
                self.fd = None
        return {"result": "OK"}