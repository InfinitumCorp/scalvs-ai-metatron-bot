import unittest
from typing import Dict, List, Any

class OntologyRegistry:
    def __init__(self):
        self.objects = {}
        self.links = []
        self.metrics = {}

    def register_object(self, object_type: str, pk: str, properties: Dict[str, Any]):
        self.objects[pk] = {"type": object_type, "properties": properties}

    def register_link(self, source: str, target: str, link_type: str):
        self.links.append({"source": source, "target": target, "type": link_type})

class TestOntologyRegistry(unittest.TestCase):
    def test_registry(self):
        registry = OntologyRegistry()
        registry.register_object("User", "u1", {"name": "Alice"})
        registry.register_object("BotSession", "s1", {"start": "2026-12-20"})
        registry.register_link("s1", "u1", "belongs_to")
        
        self.assertEqual(len(registry.objects), 2)
        self.assertEqual(registry.objects["u1"]["type"], "User")
        self.assertEqual(len(registry.links), 1)

if __name__ == "__main__":
    unittest.main()
