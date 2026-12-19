"""비밀값 가리기. 모델에게 가는 글(`Toolbox`)과 외부로 나가는 기록(`tracing.py`)이 함께 쓴다.

알고 있는 비밀값과 글자가 똑같을 때만 가린다. 띄어 쓰거나 바꿔 적은 값은 잡지 못한다.
8단계 Redactor가 이 자리를 이어받는다.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

MASK = "[가림]"


def mask_secrets(data: Any, secrets: Collection[str]) -> Any:
    """data 안의 모든 문자열에서 secrets를 `[가림]`으로 바꾼 새 값을 돌려준다 (dict와 list 안쪽까지)."""
    if isinstance(data, str):
        for secret in secrets:
            if secret:
                data = data.replace(secret, MASK)
        return data
    if isinstance(data, dict):
        return {mask_secrets(k, secrets): mask_secrets(v, secrets) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [mask_secrets(item, secrets) for item in data]
    return data
