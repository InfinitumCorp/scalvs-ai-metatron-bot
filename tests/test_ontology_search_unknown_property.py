import unittest

from scalvs_metatron.ontology_domain import create_metatron_registry
from scalvs_metatron.ontology_metrics import search_objects
from scalvs_metatron.ontology_schema import OntologySchemaError


class SearchUnknownPropertyTests(unittest.TestCase):
    def test_unknown_property_rejected_for_every_type(self):
        registry = create_metatron_registry()
        for name in ("BotSession", "User", "Message", "Intent", "ToolCall", "KnowledgeItem"):
            with self.assertRaises(OntologySchemaError, msg=name):
                search_objects(registry, name, where={"__no_such_property__": 1})


if __name__ == "__main__":
    unittest.main()
