"""The link's transport in production: Domovoi's Friend Houses plugin
mail (``sdk.friend_houses``, SDK 1.19)."""

from __future__ import annotations

from typing import Any


class FriendHousesTransport:
    def __init__(self, fh: Any) -> None:
        self.fh = fh

    async def friends(self) -> list[dict]:
        out = []
        for f in await self.fh.friends():
            name = getattr(f.name, "text", f.name)      # a FriendText: shown as text only
            out.append({"house_id": f.house_id, "name": str(name)[:40],
                        "online": bool(f.online), "has_plugin": bool(f.has_plugin)})
        return out

    async def send(self, house_id: str, payload: bytes, *, ttl_s: int, replace_key: str | None = None) -> str:
        return await self.fh.send_mail(house_id, payload, ttl_s=ttl_s, replace_key=replace_key)

    async def send_image(self, house_id: str, image: Any, *, tag: str, ttl_s: int) -> str:
        return await self.fh.send_image(house_id, image, tag=tag, ttl_s=ttl_s)
