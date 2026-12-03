"""File-backed versioned FHIR terminology resource catalog."""
from __future__ import annotations
import json, os
from datetime import datetime, timezone
from pathlib import Path

class Catalog:
    def __init__(self, path: str|Path|None=None, publisher=None):
        self.publisher=publisher
        self.path=Path(path or os.getenv('TERMINOLOGY_CATALOG_PATH','data/catalog.json'))
        self.path.parent.mkdir(parents=True,exist_ok=True)
        self.data=json.loads(self.path.read_text()) if self.path.is_file() else {'resources':[],'releases':[],'changes':[]}
    def save(self): self.path.write_text(json.dumps(self.data,ensure_ascii=False,indent=2))
    def list(self, resource_type=None, status=None):
        return [r for r in self.data['resources'] if (not resource_type or r['resourceType']==resource_type) and (not status or r.get('status')==status)]
    def put(self, resource:dict):
        if 'resourceType' not in resource or not resource.get('url') or not resource.get('version'):
            raise ValueError('resourceType, url and version are required')
        resource.setdefault('status','draft'); resource.setdefault('date',datetime.now(timezone.utc).isoformat())
        self.data['resources']=[r for r in self.data['resources'] if not (r['resourceType']==resource['resourceType'] and r['url']==resource['url'] and r.get('version')==resource['version'])]
        self.data['resources'].append(resource); self._change('resource.registered', resource); self.save(); return resource
    def publish(self, resource_type,url,version,actor='system'):
        found=None
        for r in self.data['resources']:
            if r['resourceType']==resource_type and r['url']==url:
                r['status']='active' if r.get('version')==version else ('deprecated' if r.get('status')=='active' else r.get('status','draft'))
                if r.get('version')==version: found=r
        if found is None: raise KeyError('resource version not found')
        self.data['releases'].append({'resourceType':resource_type,'url':url,'version':version,'actor':actor,'publishedAt':datetime.now(timezone.utc).isoformat()}); self._change('resource.published', found, actor=actor); self.save(); return found
    def _change(self, event_type, resource, actor='system'):
        event={'eventType':event_type,'resourceType':resource['resourceType'],'url':resource.get('url'),'version':resource.get('version'),'status':resource.get('status'),'actor':actor,'occurredAt':datetime.now(timezone.utc).isoformat()}; self.data.setdefault('changes', []).append(event); self.publisher and self.publisher.publish(event)
    def changes(self, since=None, resource_type=None, version=None):
        rows=self.data.get('changes', [])
        return [x for x in rows if (not since or x['occurredAt'] > since) and (not resource_type or x['resourceType']==resource_type) and (not version or x.get('version')==version)]
    def release_bundle(self, version=None):
        rs=[r for r in self.data['resources'] if r.get('status')=='active' and (not version or r.get('version')==version)]
        return {'resourceType':'Bundle','type':'collection','timestamp':datetime.now(timezone.utc).isoformat(),'total':len(rs),'entry':[{'resource':r} for r in rs]}

from .events import WebhookPublisher
from .nats_publisher import NATSPublisher
_backend=os.getenv('TERMINOLOGY_EVENT_BACKEND','none').lower()
_publisher = NATSPublisher() if _backend == 'nats' else (WebhookPublisher() if _backend == 'webhook' else None)
catalog=Catalog(publisher=_publisher)
