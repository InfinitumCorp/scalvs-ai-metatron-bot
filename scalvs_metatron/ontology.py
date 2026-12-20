
import json
import time
import uuid
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, field, asdict

@dataclass
class OntologyObject:
    id: str
    type: str
    properties: Dict[str, Any]
    schema_version: int = 1
    created_at: float = field(default_factory=time.time)

class OntologyRegistry:
    def __init__(self):
        self.objects: Dict[str, OntologyObject] = {}
        self.links: List[Dict[str, str]] = []

    def register_object(self, obj_type: str, properties: Dict[str, Any]) -> str:
        obj_id = str(uuid.uuid4())
        obj = OntologyObject(id=obj_id, type=obj_type, properties=properties)
        self.objects[obj_id] = obj
        return obj_id

    def register_link(self, source_id: str, target_id: str, link_type: str):
        if source_id not in self.objects or target_id not in self.objects:
            raise ValueError("Invalid object reference")
        self.links.append({
            "source": source_id,
            "target": target_id,
            "type": link_type
        })

    def to_json(self) -> str:
        data = {
            "objects": [asdict(obj) for obj in self.objects.values()],
            "links": self.links
        }
        return json.dumps(data, indent=2)
