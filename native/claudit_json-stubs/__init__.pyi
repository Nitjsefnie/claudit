import json
from typing import Any, Final

OPT_NON_STR_KEYS: Final[int]
OPT_SORT_KEYS: Final[int]

class JSONDecodeError(json.JSONDecodeError): ...

JSONEncodeError = TypeError

Shape = bool | dict[str | None, Shape] | list[Shape]

def loads(obj: bytes | bytearray | memoryview | str, /) -> Any: ...
def dumps(obj: Any, /, *, option: int | None = None) -> bytes: ...

class Decoder:
    def __init__(self, shape: Shape) -> None: ...
    def loads(self, obj: bytes | bytearray | memoryview | str, /) -> Any: ...
