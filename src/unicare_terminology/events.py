"""Broker-neutral publication event delivery."""
from __future__ import annotations
import os
import httpx
from typing import Protocol
class EventPublisher(Protocol):
    def publish(self,event:dict)->None: ...
class WebhookPublisher:
    def __init__(self,url:str|None=None,timeout:float=5): self.url=url or os.getenv('TERMINOLOGY_EVENT_WEBHOOK'); self.timeout=timeout
    def publish(self,event:dict)->None:
        if not self.url: return
        with httpx.Client(timeout=self.timeout) as c: c.post(self.url,json=event).raise_for_status()
class NullPublisher:
    def publish(self,event:dict)->None: return None
